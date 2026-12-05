"""Paired-device task/approval ownership, using a real isolated store."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import supervisor_routes
from openjarvis.tasks.supervisor import SupervisorStore


OWNER = "device:" + "a" * 32
OTHER = "device:" + "b" * 32


@pytest.fixture
def owned_client(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor_routes, "get_supervisor_store", lambda: store)
    monkeypatch.setattr(supervisor_routes, "_configured_master_key", lambda: "fixture-admin")
    now = datetime.now(timezone.utc)
    with store._tx() as db:
        for actor, token in ((OWNER, "owner-token"), (OTHER, "other-token")):
            db.execute(
                "INSERT INTO paired_devices(id,public_key_b64,token_hash,created_at,expires_at,device_name) "
                "VALUES(?,?,?,?,?,?)",
                (actor.removeprefix("device:"), "fixture-public-key", hashlib.sha256(token.encode()).hexdigest(),
                 now.isoformat(), (now + timedelta(days=1)).isoformat(), "Fixture device"),
            )
    app = FastAPI()
    app.state.supervisor_store = store
    app.include_router(supervisor_routes.router)
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        yield client, store
    store.close()


def _approval(store, *, owner=OWNER, source="jarvis_link", key="owner-approval-task-0001"):
    if source == "jarvis_link":
        task_id = store.create_link_task(
            "Inspect this isolated approval fixture.", capability_scope=["read_only"],
            idempotency_key=key, owner_actor=owner,
        )["task_id"]
    else:
        task_id = store.create_task("Owned fixture review", metadata={"source": source, "owner_actor": owner})
    approval_id, digest = store.create_approval(
        task_id, "fixture:review", "fixture:private-target", {"text": "private customer proposal"},
        "Review the exact private fixture text.",
    )
    return task_id, approval_id, digest


def _headers(token="owner-token"):
    return {"Authorization": f"Bearer {token}"}


def test_paired_device_pending_approval_list_excludes_foreign_and_unowned_cards(owned_client, monkeypatch):
    client, store = owned_client
    _, foreign, _ = _approval(store, owner=OTHER)
    _, local, _ = _approval(store, source="agent_chat", owner=None)
    _, owned, _ = _approval(store, key="owner-approval-task-0002")
    scheduled = []
    monkeypatch.setattr(store, "schedule_approval_notification", scheduled.append)

    response = client.get("/v1/jarvis/approvals/pending?limit=1", headers=_headers())
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["approvals"]] == [owned]
    assert response.json()["count"] == 1
    assert scheduled == [owned]
    assert foreign not in response.text and local not in response.text


@pytest.mark.parametrize("source", ["jarvis_link", "agent_chat", "revenue"])
def test_foreign_approval_get_and_decision_do_not_disclose_details_or_mutate(owned_client, source):
    client, store = owned_client
    task_id, approval_id, digest = _approval(store, owner=OTHER, source=source)
    response = client.get(f"/v1/jarvis/approvals/{approval_id}", headers=_headers())
    assert response.status_code == 404
    assert response.json() == {"detail": "Approval not found"}
    for supplied_digest in (digest, "incorrect-digest"):
        decision = client.post(
            f"/v1/jarvis/approvals/{approval_id}/decision", headers=_headers(),
            json={"decision": "reject", "task_id": task_id, "expected_operation_digest": supplied_digest,
                  "requester_device_id": OWNER.removeprefix("device:"), "idempotency_key": "foreign-tap"},
        )
        assert decision.status_code == 404
        assert decision.json() == {"detail": "Approval not found"}
    assert store.approval(approval_id)["status"] == "PENDING"
    assert not any(event["event_type"] == "approval.decision" for event in store.events_after(task_id))


def test_unowned_local_approval_is_admin_only(owned_client):
    client, store = owned_client
    task_id, approval_id, digest = _approval(store, owner=None, source="agent_chat")
    assert client.get(f"/v1/jarvis/approvals/{approval_id}", headers=_headers()).status_code == 404
    denied = client.post(f"/v1/jarvis/approvals/{approval_id}/decision", headers=_headers(), json={
        "decision": "reject", "task_id": task_id, "expected_operation_digest": digest,
        "idempotency_key": "unowned-fixture-tap",
    })
    assert denied.status_code == 404
    assert store.approval(approval_id)["status"] == "PENDING"
    admin = client.get(f"/v1/jarvis/approvals/{approval_id}", headers=_headers("fixture-admin"))
    assert admin.status_code == 200


def test_owned_nonexecuting_revenue_task_is_visible_only_to_its_device(owned_client):
    client, store = owned_client
    task_id, approval_id, _ = _approval(store, source="revenue")
    listing = client.get("/v1/jarvis/tasks?state=all", headers=_headers())
    assert [item["id"] for item in listing.json()["tasks"]] == [task_id]
    assert client.get(f"/v1/jarvis/tasks/{task_id}", headers=_headers()).status_code == 200
    assert client.get(f"/v1/jarvis/tasks/{task_id}", headers=_headers("other-token")).status_code == 404
    assert client.get(f"/v1/jarvis/approvals/{approval_id}", headers=_headers()).status_code == 200
    assert json.loads(store.get_task(task_id)["capabilities_json"]) == []


@pytest.mark.parametrize("metadata_change", ["foreign_owner", "missing_owner", "malformed_json"])
def test_link_owner_disagreement_fails_closed_for_task_and_approval(owned_client, metadata_change):
    client, store = owned_client
    task_id, approval_id, digest = _approval(store)
    task = store.get_task(task_id)
    metadata = json.loads(task["recovery_json"])
    metadata["owner_actor"] = OTHER if metadata_change == "foreign_owner" else None
    serialized = json.dumps(metadata) if metadata_change != "malformed_json" else "not-json"
    with store._tx() as db:
        db.execute("UPDATE tasks SET recovery_json=? WHERE id=?", (serialized, task_id))
    for token in ("owner-token", "other-token"):
        assert client.get(f"/v1/jarvis/tasks/{task_id}", headers=_headers(token)).status_code == 404
        assert client.get(f"/v1/jarvis/approvals/{approval_id}", headers=_headers(token)).status_code == 404
        assert client.get("/v1/jarvis/tasks?state=all", headers=_headers(token)).json()["tasks"] == []
        path = "/v1/jarvis/link/tasks/owner-approval-task-0001"
        assert client.get(path, headers=_headers(token)).status_code == 404
        assert client.get(path + "/events", headers=_headers(token)).status_code == 404
        assert client.post(path + "/cancel", headers=_headers(token)).status_code == 404
    assert store.decide_approval(approval_id, decision="reject", expected_digest=digest, task_id=task_id,
                                 actor=OWNER, nonce="mismatched-owner-nonce") is False
    assert store.approval(approval_id)["status"] == "PENDING"
