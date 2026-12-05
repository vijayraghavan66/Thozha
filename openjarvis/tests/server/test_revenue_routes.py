"""Real authenticated ASGI boundaries with disposable business database fixtures."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from openjarvis.revenue.store import RevenueStore
from openjarvis.server import supervisor_routes
from openjarvis.server.revenue_routes import create_revenue_router
from openjarvis.server.thozha_web_auth import WebPrincipal
from openjarvis.tasks.artifact_store import ArtifactStore
from openjarvis.tasks.supervisor import SupervisorStore
from tests.test_revenue_store import OWNER, OTHER, approve, job, key, proposal


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "private"))
    monkeypatch.setenv("OPENJARVIS_API_KEY", "revenue-test-master")
    monkeypatch.delenv("JARVIS_DEV_WORKER_CONFIG", raising=False)
    monkeypatch.delenv("THOZHA_REVENUE_UPWORK_PROFILE", raising=False)
    supervisor = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    artifacts = ArtifactStore(tmp_path / "artifacts", tmp_path / "artifacts.db")
    monkeypatch.setattr(supervisor_routes, "get_supervisor_store", lambda: supervisor)
    now = datetime.now(timezone.utc)
    tokens = {OWNER: "ojd_revenue_fixture_owner", OTHER: "ojd_revenue_fixture_other"}
    with supervisor._tx() as db:
        for owner, token in tokens.items():
            db.execute("INSERT INTO paired_devices(id,public_key_b64,token_hash,created_at,expires_at,device_name) VALUES(?,?,?,?,?,?)",
                       (owner[7:], "test", hashlib.sha256(token.encode()).hexdigest(), now.isoformat(),
                        (now + timedelta(days=1)).isoformat(), "Disposable fixture device"))
    app = FastAPI()
    app.state.supervisor_store = supervisor
    app.state.revenue_artifact_store = artifacts
    app.include_router(supervisor_routes.router)
    app.include_router(create_revenue_router())
    monkeypatch.setenv("THOZHA_WEB_OWNER_ID", "revenue-web-fixture")
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", OWNER[7:])
    principal = WebPrincipal("revenue-web-fixture", "fixture-session", int(now.timestamp()) + 600)
    app.include_router(create_revenue_router(lambda: principal))
    with TestClient(app) as client:
        yield client, RevenueStore(supervisor), tokens, app
    artifacts.close()
    supervisor.close()


def headers(tokens, owner=OWNER):
    return {"Authorization": "Bearer " + tokens[owner]}


def mutation(**body):
    return {"requester_device_id": OWNER[7:], "idempotency_key": key(), **body}


def test_dashboard_is_owner_scoped_uncached_and_honest_about_unavailable_runtime(api):
    client, store, tokens, _ = api
    proposal(store)
    response = client.get("/v1/jarvis/revenue/dashboard", params={"requester_device_id": OWNER[7:]}, headers=headers(tokens))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert len(data["proposals"]) == 1
    assert data["metrics"]["weekly_profit_minor"] == 0
    assert data["health"]["worker"]["status"] == "unavailable"
    assert data["health"]["execution"]["status"] == "unavailable"
    other = client.get("/v1/jarvis/revenue/dashboard", params={"requester_device_id": OTHER[7:]}, headers=headers(tokens, OTHER))
    assert other.json()["proposals"] == []


def test_master_key_or_wrong_device_cannot_impersonate_business_owner(api):
    client, _, tokens, _ = api
    for auth in ({"Authorization": "Bearer revenue-test-master"}, headers(tokens, OTHER), {}):
        response = client.get("/v1/jarvis/revenue/dashboard", params={"requester_device_id": OWNER[7:]}, headers=auth)
        assert response.status_code in {401, 403}


def test_canonical_approval_endpoint_uses_business_binding_without_dispatch(api):
    client, store, tokens, app = api
    prop = proposal(store)
    response = client.post(f"/v1/jarvis/revenue/proposals/{prop['id']}/request-approval", headers=headers(tokens),
        json=mutation(expected_revision=prop["revision"], expected_payload_digest=prop["payload_digest"]))
    assert response.status_code == 200, response.text
    approval = response.json()["approval"]
    fetched = client.get("/v1/jarvis/approvals/" + approval["id"], headers=headers(tokens))
    assert fetched.status_code == 200
    assert fetched.json()["revenue_details"]["review"]["outgoing_message"] == prop["outgoing_message"]
    # An unrelated generic executor must never see a Revenue operation.
    def fail_executor(*_args, **_kwargs):
        raise AssertionError("external tool dispatch is forbidden for a business review")
    app.state.agent = SimpleNamespace(_executor=SimpleNamespace(execute=fail_executor))
    decision = client.post("/v1/jarvis/approvals/" + approval["id"] + "/decision", headers=headers(tokens), json=mutation(
        decision="approve", task_id=approval["task_id"], expected_operation_digest=approval["operation_digest"]))
    assert decision.status_code == 200, decision.text
    assert decision.json()["executed"] is False
    assert decision.json()["execution_state"] == "AUTHORIZED_ONLY"
    assert store.get(OWNER, "proposal", prop["id"])["status"] == "approved"


def test_foreign_approval_not_found_before_digest_mismatch_and_pending_queue_filtered(api):
    client, store, tokens, _ = api
    prop = proposal(store)
    approval = store.request_approval(OWNER, key(), "proposal", prop["id"], 1, prop["payload_digest"])["approval"]
    assert client.get("/v1/jarvis/approvals/" + approval["id"], headers=headers(tokens, OTHER)).status_code == 404
    response = client.post("/v1/jarvis/approvals/" + approval["id"] + "/decision", headers=headers(tokens, OTHER), json={
        "requester_device_id": OTHER[7:], "idempotency_key": key(), "decision": "approve", "task_id": approval["task_id"],
        "expected_operation_digest": "0" * 64})
    assert response.status_code == 404
    pending = client.get("/v1/jarvis/approvals/pending", headers=headers(tokens, OTHER))
    assert approval["id"] not in pending.text


def test_changes_require_exact_revision_and_expire_old_approval(api):
    client, store, tokens, _ = api
    prop, approval = approve(store, proposal(store))
    url = f"/v1/jarvis/revenue/proposals/{prop['id']}/request-changes"
    stale = client.post(url, headers=headers(tokens), json=mutation(expected_revision=2, expected_payload_digest=prop["payload_digest"], reason="Revise scope"))
    assert stale.status_code == 409
    changed = client.post(url, headers=headers(tokens), json=mutation(expected_revision=1, expected_payload_digest=prop["payload_digest"], reason="Revise scope"))
    assert changed.status_code == 200 and changed.json()["status"] == "changes_requested"
    assert store.supervisor.approval(approval["id"])["status"] == "EXPIRED"


def test_revoked_pairing_loses_revenue_access(api):
    client, store, tokens, _ = api
    with store.supervisor._tx() as db:
        db.execute("UPDATE paired_devices SET revoked_at=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), OWNER[7:]))
    assert client.get("/v1/jarvis/revenue/dashboard", params={"requester_device_id": OWNER[7:]}, headers=headers(tokens)).status_code == 401
    assert client.get("/v1/web/revenue/dashboard", params={"requester_device_id": OWNER[7:]}).status_code == 403


def test_web_owner_mapping_rechecked_for_every_request(api, monkeypatch):
    client, store, _, _ = api
    prop = proposal(store)
    url = f"/v1/web/revenue/proposals/{prop['id']}"
    assert client.get(url, params={"requester_device_id": OWNER[7:]}).status_code == 200
    assert client.get(url, params={"requester_device_id": OTHER[7:]}).status_code == 404
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", OTHER[7:])
    assert client.get(url, params={"requester_device_id": OWNER[7:]}).status_code == 404


def test_unavailable_runtime_does_not_create_execution_or_fake_artifact(api):
    client, store, tokens, _ = api
    created = job(store)
    start = client.post(f"/v1/jarvis/revenue/jobs/{created['id']}/start", headers=headers(tokens),
                        json=mutation(workspace_preset_id="unconfigured", expected_proposal_digest=created["proposal_digest"]))
    assert start.status_code == 409 and "no host fallback" in start.text
    delivery = client.post(f"/v1/jarvis/revenue/jobs/{created['id']}/prepare-delivery", headers=headers(tokens),
                           json=mutation(recipient="test-customer.invalid", outgoing_message="Not real evidence"))
    assert delivery.status_code == 409
    assert store.get(OWNER, "job", created["id"])["task_id"] is None
    assert store.list(OWNER, "delivery") == []


def test_cancel_key_conflict_has_no_task_side_effect(api, monkeypatch):
    client, store, tokens, _ = api
    created = job(store)
    request_key = key()
    store.create_customer(OWNER, request_key, {"name": "Idempotency sentinel", "contact": "test.invalid", "record_mode": "test"})
    calls = []
    monkeypatch.setattr(store.supervisor, "cancel_link_task", lambda *_args, **_kwargs: calls.append("called"))
    response = client.post(f"/v1/jarvis/revenue/jobs/{created['id']}/cancel", headers=headers(tokens),
                           json={"requester_device_id": OWNER[7:], "idempotency_key": request_key})
    assert response.status_code == 409 and calls == []
    assert store.get(OWNER, "job", created["id"])["status"] == "accepted"


@pytest.mark.parametrize("body", ["[]", '{"name":"A","name":"B"}', "{"])
def test_ambiguous_or_invalid_json_rejected(api, body):
    client, _, tokens, _ = api
    response = client.post("/v1/jarvis/revenue/customers", headers={**headers(tokens), "Content-Type": "application/json"}, content=body)
    assert response.status_code in {400, 422}


def test_unknown_fields_large_body_and_financial_confirmation_forgery_rejected(api):
    client, store, tokens, _ = api
    response = client.post("/v1/jarvis/revenue/customers", headers=headers(tokens), json=mutation(
        name="Test", contact="test.invalid", record_mode="test", owner_actor=OTHER))
    assert response.status_code == 422 and OTHER not in response.text
    large = client.post("/v1/jarvis/revenue/customers", headers=headers(tokens), json=mutation(name="x" * 66_000))
    assert large.status_code == 413
    assert store.list(OWNER, "customer") == []


def test_upwork_explicit_search_unavailable_without_private_authorization(api):
    client, store, tokens, _ = api
    response = client.post("/v1/jarvis/revenue/providers/upwork/search", headers=headers(tokens),
                           json=mutation(search_expression="python unittest", owner_directed=True))
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "upwork_not_configured"
    assert store.list(OWNER, "opportunity") == []


def test_ledger_exact_detail_is_owner_scoped(api):
    client, store, tokens, _ = api
    created = job(store)
    ledger = store.list(OWNER, "ledger")[0]
    assert ledger["job_id"] == created["id"]
    path = "/v1/jarvis/revenue/ledger/" + ledger["id"]
    assert client.get(path, params={"requester_device_id": OWNER[7:]}, headers=headers(tokens)).status_code == 200
    assert client.get(path, params={"requester_device_id": OTHER[7:]}, headers=headers(tokens, OTHER)).status_code == 404
