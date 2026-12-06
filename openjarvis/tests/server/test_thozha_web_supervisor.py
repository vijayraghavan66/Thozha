from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from openjarvis.engine import codex_sdk
from openjarvis.server import supervisor_routes
from openjarvis.server.overlay_ipc import OverlayIPCServer
from openjarvis.server.thozha_web_auth import WebPrincipal
from openjarvis.server.thozha_web_supervisor import (
    _safe_event,
    _require_web_task_owner,
    create_web_supervisor_router,
    is_web_device_active,
    is_web_device_mapped,
    resolve_web_device_ids,
)
from openjarvis.tasks.artifact_store import ArtifactStore
from openjarvis.tasks.supervisor import SupervisorStore
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

WEB_OWNER = "web-owner"
DEVICE_A = "a" * 32
DEVICE_B = "b" * 32


def test_child_lifecycle_event_sse_projection_keeps_only_bounded_public_fields():
    parent_id = "a" * 32
    child_id = "b" * 32
    digest = "c" * 64
    projected = _safe_event(
        {
            "seq": 8,
            "task_seq": 4,
            "event_type": "agent.child_task.updated",
            "created_at": "2026-12-04T00:00:00Z",
            "payload": {
                "child_task_id": child_id,
                "state": "COMPLETED",
                "result_digest": digest,
                "result_summary": "private child output",
                "objective_text": "private child prompt",
            },
        },
        task_id=parent_id,
    )
    assert projected == {
        "task_id": parent_id,
        "seq": 8,
        "task_seq": 4,
        "event_type": "agent.child_task.updated",
        "created_at": "2026-12-04T00:00:00Z",
        "payload": {
            "child_task_id": child_id,
            "state": "COMPLETED",
            "result_digest": digest,
        },
    }
    malformed = _safe_event(
        {
            "seq": 9,
            "event_type": "agent.child_task.updated",
            "payload": {
                "child_task_id": "not-a-task-id",
                "state": "NOT_A_STATE",
                "result_digest": "not-a-digest",
            },
        },
        task_id=parent_id,
    )
    assert malformed["payload"] == {}


@pytest.mark.parametrize("state", ["CREATED", "RUNNING", "VERIFYING", "WAITING_APPROVAL", "PAUSED"])
def test_child_lifecycle_sse_projects_live_states_without_private_content(state):
    projected = _safe_event({"event_type": "agent.child_task.updated", "payload": {
        "child_task_id": "b" * 32, "state": state, "result_digest": "c" * 64,
        "prompt": "private prompt", "arguments": "private tool arguments",
    }}, task_id="a" * 32)
    assert projected["payload"] == {"child_task_id": "b" * 32, "state": state}


def test_supervisor_task_event_is_projected_as_human_readable_mac_progress():
    event = supervisor_routes._safe_supervisor_task_event(
        {
            "seq": 4,
            "event_type": "mac.desktop.safari_search_completed",
            "created_at": "2026-11-30T13:30:00Z",
            "payload": {
                "app": "com.apple.Safari",
                "success": True,
                "result_count": 2,
                "page_title": "public page title",
                "operation_digest": "private-operation-digest",
            },
        }
    )

    assert event["label"] == "Safari search completed; 2 video result(s) verified"
    assert event["message"] == event["label"]
    assert event["payload"]["app"] == "com.apple.Safari"
    assert "page_title" not in event["payload"]
    assert "operation_digest" not in event["payload"]


def test_structured_task_result_is_rendered_without_raw_json():
    summary = supervisor_routes._client_friendly_result_text(
        json.dumps(
            {
                "status": "completed",
                "summary": "Found the compilation error.",
                "tests": {"tests_ran": 4, "failures": 0, "errors": 0},
                "modified_files": ["src/Main.java"],
                "metadata": {"operation_digest": "secret"},
            }
        )
    )

    assert "Status: completed." in summary
    assert "Found the compilation error." in summary
    assert "Tests: 4 run, 0 failures, 0 errors." in summary
    assert "src/Main.java" in summary
    assert "operation_digest" not in summary


class FakeRunner:
    def __init__(self):
        self.wakes = 0
        self.is_running = True

    def wake(self):
        self.wakes += 1


def _add_device(
    store: SupervisorStore,
    device_id: str,
    *,
    revoked: bool = False,
    expired: bool = False,
):
    now = datetime.now(timezone.utc)
    expires_at = (
        now - timedelta(minutes=1) if expired else now + timedelta(days=10)
    ).isoformat()
    revoked_at = now.isoformat() if revoked else None
    store._db.execute(
        "INSERT INTO paired_devices("
        "id,public_key_b64,token_hash,created_at,expires_at,revoked_at,device_name) "
        "VALUES(?,?,?,?,?,?,?)",
        (
            device_id,
            "test-public-key",
            hashlib.sha256(device_id.encode()).hexdigest(),
            now.isoformat(),
            expires_at,
            revoked_at,
            "Fixture device",
        ),
    )
    store._db.commit()


@pytest.fixture
def web_client(tmp_path, monkeypatch):
    db_path = tmp_path / "supervisor.db"
    store = SupervisorStore(str(db_path), run_recovery=False)
    monkeypatch.setattr(supervisor_routes, "get_supervisor_store", lambda: store)
    _add_device(store, DEVICE_A)
    _add_device(store, DEVICE_B)
    principal = WebPrincipal(
        WEB_OWNER, "test-session", int(datetime.now(timezone.utc).timestamp()) + 3600
    )

    class FakeWebSessionStore:
        active = True

        def get(self, session_id):
            if not self.active or session_id != principal.session_id:
                return None
            return SimpleNamespace(
                user_id=WEB_OWNER, expires_at=principal.expires_at
            )

    web_session_store = FakeWebSessionStore()
    runner = FakeRunner()
    app = FastAPI()
    app.state.supervisor_store = store
    app.state.link_task_runner = runner
    app.state.link_task_runner_unavailable_reason = None
    app.state.engine = SimpleNamespace(health=lambda: True)
    app.state.model = "fixture-model"
    app.state.web_automation_scheduler = None
    app.state.thozha_web_auth = SimpleNamespace(
        config=SimpleNamespace(owner_id=WEB_OWNER),
        store=web_session_store,
        clock=time.time,
    )
    app.include_router(
        create_web_supervisor_router(
            lambda: principal,
            supervisor_store_provider=lambda _request: store,
        )
    )
    monkeypatch.setenv("THOZHA_WEB_OWNER_ID", WEB_OWNER)
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", DEVICE_A)
    client = TestClient(app)
    yield client, store, runner
    client.close()
    store.close()


def _task_body(
    objective="Return a short status report.", *, device_id=DEVICE_A, key="r" * 32
):
    return {
        "objective": objective,
        "capability_scope": ["read_only"],
        "idempotency_key": key,
        "requester_device_id": device_id,
    }


def test_local_web_owner_can_run_tasks_and_review_exact_approval_without_phone(
    web_client, monkeypatch
):
    client, store, runner = web_client
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", "")
    monkeypatch.setenv("THOZHA_WEB_LOCAL_OWNER_DEVICE", "1")
    local_device = resolve_web_device_ids({"user_id": WEB_OWNER}, store).pop()

    submitted = client.post(
        "/v1/web/tasks",
        json=_task_body(
            "Run a local-owner-scoped read-only check.",
            device_id=local_device,
            key="desktop-task-request-0001",
        ),
    )
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    assert store.link_task_run(task_id)["owner_actor"] == f"device:{local_device}"
    assert runner.wakes == 1

    task_id, approval_id, digest = _waiting_approval(
        store,
        device_id=local_device,
        idempotency_key="desktop-approval-request-01",
    )
    mismatch = client.post(
        f"/v1/web/approvals/{approval_id}/decision",
        json={
            "decision": "reject",
            "task_id": task_id,
            "expected_operation_digest": "0" * 64,
            "idempotency_key": "desktop-approval-mismatch-01",
            "requester_device_id": local_device,
        },
    )
    assert mismatch.status_code == 409
    assert store.approval(approval_id)["status"] == "PENDING"

    rejected = client.post(
        f"/v1/web/approvals/{approval_id}/decision",
        json={
            "decision": "reject",
            "task_id": task_id,
            "expected_operation_digest": digest,
            "idempotency_key": "desktop-approval-reject-01",
            "requester_device_id": local_device,
        },
    )
    assert rejected.status_code == 200, rejected.text
    assert store.approval(approval_id)["status"] == "REJECTED"
    assert store.get_task(task_id)["state"] == "REJECTED"


def _export(files: dict[str, bytes]) -> dict[str, object]:
    manifest = [
        {
            "path": path,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        for path, data in sorted(files.items())
    ]
    encoded = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return {
        "files": len(files),
        "bytes": sum(len(data) for data in files.values()),
        "manifest_sha256": hashlib.sha256(encoded).hexdigest(),
        "file_manifest": manifest,
        "payloads": files,
    }


def _complete_task(
    store: SupervisorStore,
    *,
    device_id: str = DEVICE_A,
    scope: str = "read_only",
    idempotency_key: str = "complete-task-request-0001",
    objective: str = "Complete a harmless fixture task.",
) -> str:
    run = store.create_link_task(
        objective,
        capability_scope=[scope],
        idempotency_key=idempotency_key,
        owner_actor=f"device:{device_id}",
    )
    store.start_link_task(
        run["task_id"],
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=[scope],
        idempotency_key=idempotency_key,
    )
    store.finish_link_task(run["task_id"], result_text="fixture result")
    store.transition(run["task_id"], "VERIFYING", expected="RUNNING")
    store.transition(run["task_id"], "COMPLETED", expected="VERIFYING")
    return run["task_id"]


def test_web_task_submission_is_owner_bound_idempotent_and_queued(web_client):
    client, store, runner = web_client
    first = client.post("/v1/web/tasks", json=_task_body())
    assert first.status_code == 202, first.text
    task_id = first.json()["task_id"]
    assert first.json()["state"] == "CREATED"
    assert first.json()["conversation_id"] is None
    assert first.json()["idempotent_replay"] is False
    assert runner.wakes == 1
    task = store.get_task(task_id)
    assert json.loads(task["recovery_json"])["owner_actor"] == f"device:{DEVICE_A}"

    replay = client.post("/v1/web/tasks", json=_task_body())
    assert replay.status_code == 202
    assert replay.json()["task_id"] == task_id
    assert replay.json()["idempotent_replay"] is True
    assert runner.wakes == 1

    conflict = client.post(
        "/v1/web/tasks", json=_task_body("Different content, same key.")
    )
    assert conflict.status_code == 409


def test_web_follow_up_persists_owner_bound_conversation_context(web_client, monkeypatch):
    client, store, runner = web_client
    conversation_id = "c" * 32
    invalid = client.post(
        "/v1/web/tasks",
        json={
            **_task_body("Invalid conversation ID", key="web-conversation-invalid-0001"),
            "conversation_id": "not-a-conversation-id",
        },
    )
    assert invalid.status_code == 422
    assert runner.wakes == 0

    first_body = {
        **_task_body("Explain the first topic.", key="web-conversation-first-0001"),
        "conversation_id": conversation_id,
    }
    first = client.post("/v1/web/tasks", json=first_body)
    assert first.status_code == 202, first.text
    first_task_id = first.json()["task_id"]
    assert first.json()["conversation_id"] == conversation_id
    assert json.loads(store.get_task(first_task_id)["recovery_json"])["conversation_id"] == conversation_id

    first_run = store.link_task_run(first_task_id)
    store.start_link_task(
        first_task_id,
        objective_digest=first_run["objective_digest"],
        objective_text_digest=first_run["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=first_run["idempotency_key"],
    )
    store.transition(first_task_id, "VERIFYING", expected="RUNNING")
    store.finish_link_task(
        first_task_id,
        result_text="A persisted answer to the first topic.",
        conversation_user_text=first_body["objective"],
    )
    store.transition(first_task_id, "COMPLETED", expected="VERIFYING")

    follow_up_body = {
        **_task_body("Give a concrete follow-up example.", key="web-conversation-follow-001"),
        "conversation_id": conversation_id,
    }
    follow_up = client.post("/v1/web/tasks", json=follow_up_body)
    assert follow_up.status_code == 202, follow_up.text
    follow_up_task_id = follow_up.json()["task_id"]
    assert follow_up.json()["conversation_id"] == conversation_id
    assert store.link_conversation_context(
        follow_up_task_id, follow_up_body["objective"]
    ) == [
        {"role": "user", "content": "Explain the first topic."},
        {"role": "assistant", "content": "A persisted answer to the first topic."},
        {"role": "user", "content": "Give a concrete follow-up example."},
    ]

    replay = client.post("/v1/web/tasks", json=follow_up_body)
    assert replay.status_code == 202
    assert replay.json()["task_id"] == follow_up_task_id
    assert replay.json()["conversation_id"] == conversation_id
    assert runner.wakes == 2

    assert client.post(
        "/v1/web/tasks", json={**follow_up_body, "conversation_id": "d" * 32}
    ).status_code == 409

    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", f"{DEVICE_A},{DEVICE_B}")
    other_device_body = {
        **_task_body(
            "A separate device follow-up.",
            device_id=DEVICE_B,
            key="web-conversation-other-device-01",
        ),
        "conversation_id": conversation_id,
    }
    other_device = client.post("/v1/web/tasks", json=other_device_body)
    assert other_device.status_code == 202, other_device.text
    assert store.link_conversation_context(
        other_device.json()["task_id"], other_device_body["objective"]
    ) == [{"role": "user", "content": "A separate device follow-up."}]


def test_web_development_task_requires_owner_configured_workspace_preset(
    web_client, monkeypatch, tmp_path
):
    client, store, runner = web_client
    root = tmp_path / "repair-sample"
    (root / "tests").mkdir(parents=True)
    (root / "calculator.py").write_text(
        "def add(a, b): return a - b\n", encoding="utf-8"
    )
    (root / "tests" / "test_calculator.py").write_text("fixture\n", encoding="utf-8")
    (root / "README.md").write_text("Disposable test project\n", encoding="utf-8")
    body = {
        **_task_body(
            "Run tests in the disposable repair sample and repair the failure.",
            key="web-development-preset-0001",
        ),
        "capability_scope": ["development"],
        "workspace_preset_id": "repair-sample",
    }
    assert (
        client.post(
            "/v1/web/tasks", json={**body, "workspace_preset_id": None}
        ).status_code
        == 422
    )
    monkeypatch.setenv(
        "THOZHA_WEB_WORKSPACE_PRESETS_JSON",
        json.dumps(
            {
                "repair-sample": {
                    "name": "Disposable repair sample",
                    "root": str(root),
                    "paths": ["README.md", "calculator.py", "tests/test_calculator.py"],
                }
            }
        ),
    )
    listing = client.get("/v1/web/workspaces")
    assert listing.status_code == 200
    assert listing.json() == {
        "workspaces": [
            {"id": "repair-sample", "name": "Disposable repair sample", "file_count": 3}
        ]
    }
    assert str(root) not in listing.text
    submitted = client.post("/v1/web/tasks", json=body)
    assert submitted.status_code == 202, submitted.text
    task_id = submitted.json()["task_id"]
    binding = WorkspaceRegistry(store)
    snapshot = binding.snapshot_for_task(task_id, f"device:{DEVICE_A}")
    assert set(snapshot[1]) == {
        "README.md",
        "calculator.py",
        "tests/test_calculator.py",
    }
    assert runner.wakes == 1

    monkeypatch.setenv(
        "THOZHA_WEB_WORKSPACE_PRESETS_JSON",
        json.dumps(
            {
                "repair-sample": {
                    "name": "Changed file selection",
                    "root": str(root),
                    "paths": ["README.md", "calculator.py"],
                }
            }
        ),
    )
    changed_scope_replay = client.post("/v1/web/tasks", json=body)
    assert changed_scope_replay.status_code == 422
    assert runner.wakes == 1


def test_readiness_reports_safe_component_states_without_secrets(web_client):
    client, _store, runner = web_client
    ready = client.get("/v1/web/supervisor/readiness")
    assert ready.status_code == 200
    payload = ready.json()
    assert payload["status"] == "ready"
    assert payload["components"]["authentication"]["browser_session"] == "authenticated"
    assert payload["components"]["authentication"]["codex_sdk"] == "not_reported"
    assert payload["components"]["device_mapping"] == {
        "state": "ready",
        "active_device_count": 1,
    }
    assert payload["components"]["engine"]["state"] == "ready"
    assert payload["components"]["supervisor_worker"]["state"] == "ready"
    assert payload["components"]["goal_scheduler"]["state"] == "unavailable"
    assert payload["components"]["goal_scheduler"]["scheduler_alive"] is False
    serialized = json.dumps(payload)
    assert "token_hash" not in serialized
    assert "public_key" not in serialized
    assert WEB_OWNER not in serialized  # owner identity itself is not returned

    runner.is_running = False
    client.app.state.link_task_runner_unavailable_reason = "runner_start_failed"
    degraded = client.get("/v1/web/supervisor/readiness").json()
    assert degraded["status"] == "degraded"
    assert degraded["components"]["supervisor_worker"] == {
        "state": "unavailable",
        "reason": "runner_start_failed",
    }


def test_readiness_does_not_call_credential_presence_authenticated(web_client):
    client, _store, _runner = web_client
    client.app.state.engine = SimpleNamespace(
        health=lambda: True,
        readiness=lambda: {
            "state": "preflight_ready",
            "sdk_package_present": True,
            "cli_binary_present": True,
            "credential_file_present": True,
            "runtime_auth_verified": False,
            "authentication_state": "credential_present_unverified",
        },
    )
    payload = client.get("/v1/web/supervisor/readiness").json()
    assert payload["status"] == "degraded"
    assert (
        payload["components"]["authentication"]["codex_sdk"]
        == "credential_present_unverified"
    )
    assert payload["components"]["engine"] == {
        "state": "unknown",
        "reason": "codex_auth_not_verified_this_process",
        "check": "preflight",
    }

    client.app.state.engine.readiness = lambda: {
        "state": "unavailable",
        "sdk_package_present": True,
        "cli_binary_present": True,
        "credential_file_present": False,
        "runtime_auth_verified": False,
        "authentication_state": "missing",
    }
    missing = client.get("/v1/web/supervisor/readiness").json()
    assert missing["components"]["authentication"]["codex_sdk"] == "missing"
    assert missing["components"]["engine"]["reason"] == "codex_auth_missing"


def test_readiness_inspects_selected_adapter_through_production_wrappers(web_client):
    from openjarvis.core.events import EventBus
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    client, _store, _runner = web_client
    state = {
        "state": "preflight_ready",
        "authentication_state": "credential_present_unverified",
        "sdk_package_present": True, "cli_binary_present": True,
        "credential_file_present": True, "runtime_auth_verified": False,
    }
    adapter = SimpleNamespace(
        engine_id="codex_sdk", list_models=lambda: ["gpt-6-luna"],
        health=lambda: True, readiness=lambda: dict(state),
    )
    wrapped = InstrumentedEngine(GuardrailsEngine(adapter), EventBus())
    client.app.state.engine = MultiEngine([("codex_sdk", wrapped)])
    client.app.state.model = "gpt-6-luna"
    unverified = client.get("/v1/web/supervisor/readiness").json()
    assert unverified["components"]["engine"]["state"] == "unknown"
    assert (
        unverified["components"]["authentication"]["codex_sdk"]
        == "credential_present_unverified"
    )
    state.update(runtime_auth_verified=True, authentication_state="verified_this_process")
    verified = client.get("/v1/web/supervisor/readiness").json()
    assert verified["components"]["engine"] == {"state": "ready", "check": "runtime"}
    client.app.state.model = "missing-model"
    refused = client.get("/v1/web/supervisor/readiness").json()
    assert refused["components"]["engine"]["state"] == "unavailable"


@pytest.mark.parametrize("model", [None, "", "   "])
def test_readiness_refuses_missing_direct_model_even_for_healthy_adapter(
    web_client, model,
):
    client, _store, _runner = web_client
    client.app.state.model = model
    result = client.get("/v1/web/supervisor/readiness").json()
    assert result["components"]["engine"]["state"] == "unavailable"


def test_completed_submission_replay_returns_terminal_result_without_waking_worker(
    web_client,
):
    client, store, runner = web_client
    body = _task_body(key="completed-task-replay-0001")
    accepted = client.post("/v1/web/tasks", json=body)
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    run = store.link_task_run(task_id)
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=body["idempotency_key"],
    )
    store.finish_link_task(task_id, result_text="Real stored fixture result.")
    store.transition(task_id, "VERIFYING", expected="RUNNING")
    store.transition(task_id, "COMPLETED", expected="VERIFYING")

    replay = client.post("/v1/web/tasks", json=body)
    assert replay.status_code == 200
    assert replay.json()["task_id"] == task_id
    assert replay.json()["result_text"] == "Real stored fixture result."
    assert replay.json()["idempotent_replay"] is True
    assert runner.wakes == 1


def test_unmapped_or_inactive_device_fails_closed(web_client, monkeypatch):
    client, store, _ = web_client
    unauthorized = client.post("/v1/web/tasks", json=_task_body(device_id=DEVICE_B))
    assert unauthorized.status_code == 403

    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", "")
    assert client.get("/v1/web/tasks").status_code == 403

    _add_device(store, "c" * 32, revoked=True)
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", "c" * 32)
    assert client.get("/v1/web/tasks").status_code == 403


def test_mapping_helper_separates_mapped_from_active(web_client, monkeypatch):
    _, store, _ = web_client
    revoked_id = "e" * 32
    _add_device(store, revoked_id, revoked=True)
    principal = WebPrincipal(
        WEB_OWNER, "test-session", int(datetime.now(timezone.utc).timestamp()) + 3600
    )
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", revoked_id)
    assert is_web_device_mapped(principal, revoked_id) is True
    assert is_web_device_active(WEB_OWNER, revoked_id, store) is False
    with pytest.raises(HTTPException):
        resolve_web_device_ids(principal, store)


def test_inactive_paired_device_is_not_accepted(web_client, monkeypatch, tmp_path):
    client, store, _ = web_client
    expired_id = "d" * 32
    _add_device(store, expired_id, expired=True)
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", expired_id)
    response = client.post("/v1/web/tasks", json=_task_body(device_id=expired_id))
    assert response.status_code == 403


def test_cross_device_task_reads_are_hidden(web_client, monkeypatch):
    client, store, _ = web_client
    objective = "A device-owned read-only task."
    task = store.create_link_task(
        objective,
        capability_scope=["read_only"],
        idempotency_key="cross-owner-request-0001",
        owner_actor=f"device:{DEVICE_B}",
    )
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", DEVICE_A)
    assert client.get(f"/v1/web/tasks/{task['task_id']}").status_code == 404
    assert client.get(f"/v1/web/tasks/{task['task_id']}/events").status_code == 404


def test_child_task_status_is_owner_scoped_and_never_returns_prompts_or_raw_result(
    web_client,
):
    client, store, _runner = web_client
    owner_actor = f"device:{DEVICE_A}"
    parent = store.create_link_task(
        "Read-only parent with a child.",
        capability_scope=["read_only"],
        idempotency_key="web-child-parent-task-0001",
        owner_actor=owner_actor,
    )
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=parent["idempotency_key"],
    )
    child = store.create_link_task(
        "Sensitive child prompt must remain private.",
        capability_scope=["child_read_only"],
        idempotency_key="web-child-status-task-0001",
        owner_actor=owner_actor,
        parent_task_id=parent["task_id"],
        authorization_digest="a" * 64,
    )
    store.start_link_task(
        child["task_id"],
        objective_digest=child["objective_digest"],
        objective_text_digest=child["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=child["idempotency_key"],
    )
    store.transition(child["task_id"], "VERIFYING")
    store.finish_link_task(
        child["task_id"],
        result_text="token=private-child-token /Users/private/secret.txt",
    )
    store.transition(child["task_id"], "COMPLETED", expected="VERIFYING")

    response = client.get(f"/v1/web/tasks/{parent['task_id']}/children")
    assert response.status_code == 200
    body = response.json()
    assert body["parent_task_id"] == parent["task_id"]
    assert body["aggregate_summary"].startswith(
        "Delegated results: 1 completed, 0 failed, 0 cancelled, 0 rejected."
    )
    child_body = body["children"][0]
    assert child_body["task_id"] == child["task_id"]
    assert child_body["parent_task_id"] == parent["task_id"]
    assert child_body["state"] == "COMPLETED"
    assert child_body["agent_identity"] == "Codex Analysis · task context"
    assert child_body["assigned_task_title"]
    assert child_body["progress_summary"] == "Child result is ready."
    assert child_body["latest_activity"] == "Child task state updated."
    assert child_body["tool_activity_summary"] == (
        "No external tools were used; this child is read-only."
    )
    assert child_body["result_digest"] == store.link_task_run(child["task_id"])["result_digest"]
    summary = child_body["result_summary"] or ""
    assert child_body["assigned_task_title"] in body["aggregate_summary"]
    assert summary in body["aggregate_summary"]
    assert "private-child-token" not in summary
    assert "/Users/private" not in summary
    assert child_body["assigned_task_title"] != "Sensitive child prompt must remain private."
    assert "objective_text" not in child_body
    assert "result_text" not in child_body

    other = store.create_link_task(
        "Other device parent.",
        capability_scope=["read_only"],
        idempotency_key="web-child-parent-task-0002",
        owner_actor=f"device:{DEVICE_B}",
    )
    assert client.get(f"/v1/web/tasks/{other['task_id']}/children").status_code == 404


def test_task_status_events_and_cancel_are_persisted(web_client, monkeypatch, tmp_path):
    import openjarvis.engine.codex_sdk as codex_sdk
    import openjarvis.tasks.dev_capability as dev_capability

    client, store, _ = web_client
    capability_path = tmp_path / "capabilities.db"
    existing_capabilities = dev_capability.CapabilityStore(str(capability_path))
    existing_capabilities.close()
    capability_store_constructions = []
    original_capability_store = dev_capability.CapabilityStore

    def track_capability_store(path):
        capability_store_constructions.append(path)
        return original_capability_store(path)

    monkeypatch.setattr(dev_capability, "capability_db_path", lambda: str(capability_path))
    monkeypatch.setattr(dev_capability, "CapabilityStore", track_capability_store)
    monkeypatch.setattr(
        codex_sdk,
        "cancel_active_codex_task",
        lambda _task_id: {"active": False, "confirmed": True, "mcp_processes_stopped": 0},
    )
    monkeypatch.setattr(
        dev_capability, "capability_db_path", lambda: str(tmp_path / "capabilities.db")
    )
    submitted = client.post("/v1/web/tasks", json=_task_body())
    task_id = submitted.json()["task_id"]
    detail = client.get(f"/v1/web/tasks/{task_id}")
    assert detail.status_code == 200
    assert detail.json()["state"] == "CREATED"

    events = client.get(f"/v1/web/tasks/{task_id}/events?after_seq=0&limit=20")
    assert events.status_code == 200
    assert events.json()["events"]
    assert all(event["task_id"] == task_id for event in events.json()["events"])
    assert all(
        set(event)
        == {"task_id", "seq", "task_seq", "event_type", "created_at", "payload"}
        for event in events.json()["events"]
    )
    assert [event["task_seq"] for event in events.json()["events"]] == sorted(
        event["task_seq"] for event in events.json()["events"]
    )
    assert all(
        "objective" not in event.get("payload", {}) for event in events.json()["events"]
    )

    cancelled = client.post(f"/v1/web/tasks/{task_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json() == {
        "task_id": task_id,
        "state": "CANCELLED",
        "cancelled": True,
        "action_may_have_started": False,
        "development_capabilities_revoked": 0,
        "cleanup_pending": False,
        "model_process_cancel_pending": False,
        "child_process_cleanup_pending": [],
        "guest_workspace_cleanup_pending": [],
        "child_task_ids": [],
        "summary": "Task cancelled. No VM workspace had been staged.",
    }
    assert store.get_task(task_id)["state"] == "CANCELLED"
    assert capability_store_constructions == []


def test_web_task_cancel_stops_guest_workspace_and_reports_cleanup(web_client, monkeypatch, tmp_path):
    import openjarvis.engine.codex_sdk as codex_sdk
    import openjarvis.tasks.dev_capability as dev_capability
    import openjarvis.tasks.remote_dev_worker as remote_worker
    from openjarvis.tasks.remote_dev_worker import worker_profile_fingerprint
    from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
    from tests.worker_profile_fixture import make_worker_profile

    client, store, _runner = web_client
    owner_actor = f"device:{DEVICE_A}"
    run = store.create_link_task(
        "Cancel a disposable VM workspace",
        capability_scope=["development"],
        idempotency_key="web-cancel-guest-workspace-0001",
        owner_actor=owner_actor,
    )
    project = tmp_path / "approved-project"
    project.mkdir()
    (project / "README.md").write_text("disposable task input\n", encoding="utf-8")
    registry = WorkspaceRegistry(store)
    registry.register_for_task(run["task_id"], owner_actor, str(project), ["README.md"])
    profile_path, config = make_worker_profile(tmp_path / "worker-fixture")
    registry.bind_worker_profile(
        run["task_id"], owner_actor, worker_profile_fingerprint(config)
    )
    stopped = []

    class FakeWorker:
        def __init__(self, _config, *, task_id, profile_guard):
            self.task_id = task_id
            self.guard = profile_guard

        def cancel_task(self):
            self.guard(worker_profile_fingerprint(config), True)
            stopped.append(self.task_id)

    monkeypatch.setattr(
        codex_sdk,
        "cancel_active_codex_task",
        lambda _task_id: {"active": True, "confirmed": True, "mcp_processes_stopped": 1},
    )
    monkeypatch.setattr(
        dev_capability,
        "capability_db_path",
        lambda: str(tmp_path / "missing-capabilities.db"),
    )
    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(profile_path))
    monkeypatch.setattr(remote_worker, "RemoteMcpWorkerClient", FakeWorker)

    response = client.post(f"/v1/web/tasks/{run['task_id']}/cancel")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "CANCELLED"
    assert body["cleanup_pending"] is False
    assert body["model_process_cancel_pending"] is False
    assert body["development_capabilities_revoked"] == 0
    assert stopped == [run["task_id"]]
    assert registry.has_task_workspace(run["task_id"], owner_actor) is False


def test_sse_replays_durable_sanitized_task_events(web_client):
    client, store, _ = web_client
    task_id = _complete_task(store)
    response = client.get(f"/v1/web/tasks/{task_id}/events/stream?after_seq=0")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert "id: " in response.text
    assert "event: task.state" in response.text
    assert '"to":"COMPLETED"' in response.text
    assert f'"task_id":"{task_id}"' in response.text
    assert '"task_seq":' in response.text
    assert "objective_text" not in response.text


def test_task_sse_stops_after_web_session_revocation(web_client):
    client, store, _ = web_client
    task_id = store.create_link_task(
        "Observe a cancellable task stream",
        capability_scope=["assistant"],
        idempotency_key="web-session-revoke-stream-0001",
        owner_actor=f"device:{DEVICE_A}",
    )["task_id"]
    session_store = client.app.state.thozha_web_auth.store
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            client.get,
            f"/v1/web/tasks/{task_id}/events/stream?after_seq=0",
        )
        time.sleep(0.15)
        session_store.active = False
        store.record_event(
            task_id,
            "task.progress",
            {"step": "private-after-session-revoke"},
        )
        response = pending.result(timeout=3)
    assert response.status_code == 200
    assert "task.created" in response.text
    assert "private-after-session-revoke" not in response.text


def test_overlay_ipc_authorizes_real_web_owner_device_mapping(web_client):
    async def scenario():
        _client, store, _runner = web_client
        owned = store.create_link_task(
            "Owner-mapped overlay task",
            capability_scope=["assistant"],
            idempotency_key="web-owner-overlay-task-0001",
            owner_actor=f"device:{DEVICE_A}",
        )["task_id"]
        other = store.create_link_task(
            "Different paired device task",
            capability_scope=["assistant"],
            idempotency_key="web-other-overlay-task-0001",
            owner_actor=f"device:{DEVICE_B}",
        )["task_id"]
        principal = SimpleNamespace(user_id=WEB_OWNER)

        def authorize_task(task_id: str) -> bool:
            allowed = resolve_web_device_ids(principal, store)
            _require_web_task_owner(store, task_id, allowed)
            return True

        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=authorize_task,
            poll_interval=0.05,
        )
        await bridge.start()
        try:
            reader, writer = await asyncio.open_unix_connection(str(bridge.socket_path))
            writer.write(
                json.dumps(
                    {
                        "type": "subscribe",
                        "task_id": owned,
                        "after_seq": 0,
                        "after_task_seq": 0,
                    }
                ).encode()
                + b"\n"
            )
            await writer.drain()
            assert (
                json.loads(await asyncio.wait_for(reader.readline(), timeout=2))["type"]
                == "subscribed"
            )
            writer.close()
            await writer.wait_closed()

            denied_reader, denied_writer = await asyncio.open_unix_connection(
                str(bridge.socket_path)
            )
            denied_writer.write(
                json.dumps(
                    {
                        "type": "subscribe",
                        "task_id": other,
                        "after_seq": 0,
                        "after_task_seq": 0,
                    }
                ).encode()
                + b"\n"
            )
            await denied_writer.drain()
            assert json.loads(
                await asyncio.wait_for(denied_reader.readline(), timeout=2)
            ) == {"type": "denied"}
            denied_writer.close()
            await denied_writer.wait_closed()
        finally:
            await bridge.close()
            shutil.rmtree(socket_dir, ignore_errors=True)

    asyncio.run(scenario())


def test_web_artifacts_require_owned_completed_development_task(
    web_client, monkeypatch, tmp_path
):
    client, store, _ = web_client
    task_id = _complete_task(
        store,
        scope="development",
        idempotency_key="development-artifact-task-0001",
    )
    files = {"README.md": b"safe fixture", "src/main.py": b"print('ok')"}
    artifact_store = ArtifactStore(
        tmp_path / "artifact-root", tmp_path / "artifacts.db"
    )
    artifact = artifact_store.create_bundle(
        task_id=task_id, device_id=DEVICE_A, export=_export(files)
    )
    monkeypatch.setattr(
        "openjarvis.server.thozha_web_supervisor._artifact_store",
        lambda: artifact_store,
    )
    try:
        listed = client.get(f"/v1/web/tasks/{task_id}/artifacts")
        assert listed.status_code == 200
        wire = listed.json()["artifacts"][0]
        assert wire["archive_sha256"] == artifact.archive_sha256
        downloaded = client.get(wire["download_path"])
        assert downloaded.status_code == 200
        assert hashlib.sha256(downloaded.content).hexdigest() == artifact.archive_sha256
        with zipfile.ZipFile(BytesIO(downloaded.content)) as archive:
            assert archive.read("src/main.py") == files["src/main.py"]
        monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", DEVICE_B)
        cross_owner = client.get(
            f"/v1/web/tasks/{task_id}/artifacts/{artifact.artifact_id}/download",
        )
        assert cross_owner.status_code == 404
        monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", DEVICE_A)
        (artifact_store.root / task_id / artifact.file_name).write_bytes(b"tampered")
        corrupted = client.get(
            f"/v1/web/tasks/{task_id}/artifacts/{artifact.artifact_id}/download"
        )
        assert corrupted.status_code == 500
        assert corrupted.json()["detail"] == "Stored artifact integrity check failed"
    finally:
        artifact_store.close()


def test_web_downloads_only_supervisor_verified_research_report_artifact(
    web_client, monkeypatch, tmp_path
):
    client, store, _ = web_client
    urls = ["https://github.com/example/a", "https://github.com/example/b"]
    task_id = _complete_task(
        store,
        scope="assistant",
        idempotency_key="research-artifact-task-0001",
        objective=f"Research {urls[0]} and compare {urls[1]}; create a Markdown report.",
    )
    files = {"research-report.md": b"# Verified report\n"}
    artifact_store = ArtifactStore(
        tmp_path / "artifact-root", tmp_path / "artifacts.db"
    )
    artifact = artifact_store.create_bundle(
        task_id=task_id, device_id=DEVICE_A, export=_export(files)
    )
    for url in urls:
        store.record_event(task_id, "research.repository_read", {"url": url})
    store.record_event(
        task_id,
        "research.report_written",
        {"artifact_id": artifact.artifact_id, "filename": "research-report.md"},
    )
    monkeypatch.setattr(
        "openjarvis.server.thozha_web_supervisor._artifact_store",
        lambda: artifact_store,
    )
    try:
        listed = client.get(f"/v1/web/tasks/{task_id}/artifacts")
        assert listed.status_code == 200
        rows = listed.json()["artifacts"]
        assert len(rows) == 1
        assert rows[0]["artifact_id"] == artifact.artifact_id
        downloaded = client.get(rows[0]["download_path"])
        assert downloaded.status_code == 200
        with zipfile.ZipFile(BytesIO(downloaded.content)) as archive:
            assert archive.read("research-report.md") == files["research-report.md"]
        assert hashlib.sha256(downloaded.content).hexdigest() == artifact.archive_sha256
        monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", DEVICE_B)
        assert client.get(rows[0]["download_path"]).status_code == 404
    finally:
        artifact_store.close()


def _waiting_approval(
    store: SupervisorStore,
    *,
    device_id=DEVICE_A,
    idempotency_key="approval-request-0001",
    operation="mcp:jarvis_mac:open_app",
    target="Calculator",
    arguments=None,
):
    objective = "Open Calculator on the Mac."
    run = store.create_link_task(
        objective,
        capability_scope=["assistant"],
        idempotency_key=idempotency_key,
        owner_actor=f"device:{device_id}",
    )
    store.start_link_task(
        run["task_id"],
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=idempotency_key,
    )
    approval_id, digest = store.create_approval(
        run["task_id"],
        operation,
        target,
        arguments or {"name": "Calculator"},
        "Open Calculator after owner approval.",
    )
    store.mark_link_task_waiting_approval(run["task_id"], approval_id)
    return run["task_id"], approval_id, digest


def test_web_link_owner_disagreement_hides_task_approval_and_decision(web_client):
    client, store, _ = web_client
    task_id, approval_id, digest = _waiting_approval(store, device_id=DEVICE_B)
    metadata = json.loads(store.get_task(task_id)["recovery_json"])
    metadata["owner_actor"] = "device:" + DEVICE_A
    with store._tx() as db:
        db.execute("UPDATE tasks SET recovery_json=? WHERE id=?", (json.dumps(metadata), task_id))
    assert client.get(f"/v1/web/tasks/{task_id}").status_code == 404
    assert client.get(f"/v1/web/approvals/{approval_id}").status_code == 404
    assert client.get("/v1/web/approvals/pending").json()["approvals"] == []
    response = client.post(f"/v1/web/approvals/{approval_id}/decision", json={
        "decision": "reject", "task_id": task_id, "expected_operation_digest": digest,
        "idempotency_key": "web-mismatched-owner-tap", "requester_device_id": DEVICE_A,
    })
    assert response.status_code == 404
    assert store.approval(approval_id)["status"] == "PENDING"


def test_web_pending_limit_applies_after_device_ownership(web_client):
    client, store, _ = web_client
    for index in range(5):
        _waiting_approval(store, device_id=DEVICE_B, idempotency_key=f"foreign-web-review-{index:04d}")
    _, owned, _ = _waiting_approval(store, idempotency_key="owned-web-review-0001")
    response = client.get("/v1/web/approvals/pending?limit=1")
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["approvals"]] == [owned]


def test_approval_review_and_reject_use_exact_shared_decision_path(web_client):
    client, store, _ = web_client
    task_id, approval_id, digest = _waiting_approval(store)
    listed = client.get("/v1/web/approvals/pending")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["approvals"]] == [approval_id]
    assert listed.json()["approvals"][0]["requester_device_id"] == DEVICE_A
    card = client.get(f"/v1/web/approvals/{approval_id}")
    assert card.status_code == 200
    assert card.json()["operation_digest"] == digest
    assert card.json()["canonical_arguments"] == {"name": "Calculator"}
    assert card.json()["requester_device_id"] == DEVICE_A

    decision = client.post(
        f"/v1/web/approvals/{approval_id}/decision",
        json={
            "decision": "reject",
            "task_id": task_id,
            "expected_operation_digest": digest,
            "idempotency_key": "web-decision-reject-0001",
            "requester_device_id": DEVICE_A,
        },
    )
    assert decision.status_code == 200
    assert decision.json()["status"] == "REJECTED"
    assert store.approval(approval_id)["status"] == "REJECTED"
    assert store.link_task_run(task_id)["status"] == "REJECTED"
    assert store.get_task(task_id)["state"] == "REJECTED"

    replay = client.post(
        f"/v1/web/approvals/{approval_id}/decision",
        json={
            "decision": "reject",
            "task_id": task_id,
            "expected_operation_digest": digest,
            "idempotency_key": "web-decision-reject-0001",
            "requester_device_id": DEVICE_A,
        },
    )
    assert replay.status_code == 200
    assert replay.json()["status"] == "REJECTED"


def test_rejected_task_is_terminal_in_web_history_even_for_legacy_paused_rows(
    web_client,
):
    client, store, _ = web_client
    task_id, approval_id, digest = _waiting_approval(
        store, idempotency_key="web-decision-reject-history-0001"
    )
    assert store.decide_approval(
        approval_id,
        decision="reject",
        expected_digest=digest,
        task_id=task_id,
        actor=f"device:{DEVICE_A}",
        nonce="web-decision-reject-history-nonce",
    )
    store.reject_link_task_after_approval(task_id, approval_id)
    assert store.get_task(task_id)["state"] == "REJECTED"

    # Old rows could retain PAUSED after the link run had recorded rejection.
    store._db.execute("UPDATE tasks SET state='PAUSED' WHERE id=?", (task_id,))
    store._db.commit()
    completed = client.get("/v1/web/tasks?state=completed").json()["tasks"]
    active = client.get("/v1/web/tasks?state=active").json()["tasks"]

    rejected = next(item for item in completed if item["task_id"] == task_id)
    assert rejected["state"] == "REJECTED"
    assert rejected["error_code"] == "approval_rejected"
    assert all(item["task_id"] != task_id for item in active)


def test_mismatched_or_expired_approval_never_dispatches(web_client):
    client, store, _ = web_client
    task_id, approval_id, digest = _waiting_approval(
        store,
        idempotency_key="approval-request-0002",
        operation="mcp:jarvis_mac:click",
        target="screen-coordinate",
        arguments={"x": 1, "y": 1},
    )
    mismatch = client.post(
        f"/v1/web/approvals/{approval_id}/decision",
        json={
            "decision": "approve",
            "task_id": task_id,
            "expected_operation_digest": "0" * 64,
            "idempotency_key": "web-decision-mismatch-01",
            "requester_device_id": DEVICE_A,
        },
    )
    assert mismatch.status_code == 409
    assert store.approval(approval_id)["status"] == "PENDING"

    store._db.execute(
        "UPDATE operation_approvals SET expires_at=? WHERE id=?",
        ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(), approval_id),
    )
    store._db.commit()
    expired = client.post(
        f"/v1/web/approvals/{approval_id}/decision",
        json={
            "decision": "approve",
            "task_id": task_id,
            "expected_operation_digest": digest,
            "idempotency_key": "web-decision-expired-01",
            "requester_device_id": DEVICE_A,
        },
    )
    assert expired.status_code == 200, expired.text
    assert expired.json()["status"] == "EXPIRED"
    assert expired.json()["executed"] is False
    assert store.link_task_run(task_id)["status"] == "FAILED"


def test_web_approval_cannot_decide_for_another_mapped_device(web_client, monkeypatch):
    client, store, _ = web_client
    task_id, approval_id, digest = _waiting_approval(
        store, device_id=DEVICE_B, idempotency_key="approval-request-0003"
    )
    response = client.post(
        f"/v1/web/approvals/{approval_id}/decision",
        json={
            "decision": "reject",
            "task_id": task_id,
            "expected_operation_digest": digest,
            "idempotency_key": "web-decision-owner-0003",
            "requester_device_id": DEVICE_B,
        },
    )
    assert response.status_code == 403
    assert store.approval(approval_id)["status"] == "PENDING"


def test_approved_call_routes_through_shared_exact_executor(tmp_path, monkeypatch):
    """Exercise actual shared continuation with an inert fake MCP result."""
    store = SupervisorStore(str(tmp_path / "approval.db"), run_recovery=False)
    monkeypatch.setattr(supervisor_routes, "get_supervisor_store", lambda: store)
    _add_device(store, DEVICE_A)
    principal = WebPrincipal(
        WEB_OWNER, "session", int(datetime.now(timezone.utc).timestamp()) + 3600
    )
    runner = FakeRunner()
    app = FastAPI()
    app.state.supervisor_store = store
    app.state.link_task_runner = runner
    app.state.agent = None
    app.state.model = "test-model"
    app.state.thozha_web_auth = SimpleNamespace(
        config=SimpleNamespace(owner_id=WEB_OWNER)
    )
    app.include_router(
        create_web_supervisor_router(
            lambda: principal, supervisor_store_provider=lambda _: store
        )
    )
    monkeypatch.setenv("THOZHA_WEB_OWNER_ID", WEB_OWNER)
    monkeypatch.setenv("THOZHA_WEB_ALLOWED_DEVICE_IDS", DEVICE_A)
    monkeypatch.setattr(
        codex_sdk,
        "_call_local_mcp",
        lambda *args, **kwargs: {
            "isError": False,
            "content": [{"type": "text", "text": "inert test success"}],
        },
    )
    client = TestClient(app)
    try:
        task_id, approval_id, digest = _waiting_approval(
            store,
            idempotency_key="approval-request-0004",
            operation="mcp:jarvis_mac:click",
            target="screen-coordinate",
            arguments={"x": 1, "y": 1},
        )
        approved = client.post(
            f"/v1/web/approvals/{approval_id}/decision",
            json={
                "decision": "approve",
                "task_id": task_id,
                "expected_operation_digest": digest,
                "idempotency_key": "web-decision-approve-0004",
                "requester_device_id": DEVICE_A,
            },
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "CONSUMED"
        assert approved.json()["success"] is True
        assert approved.json()["execution_state"] == "COMPLETED"
        assert store.approval(approval_id)["status"] == "CONSUMED"
        assert store.get_task(task_id)["state"] == "COMPLETED"
        replay = client.post(
            f"/v1/web/approvals/{approval_id}/decision",
            json={
                "decision": "approve",
                "task_id": task_id,
                "expected_operation_digest": digest,
                "idempotency_key": "web-decision-approve-0004",
                "requester_device_id": DEVICE_A,
            },
        )
        assert replay.status_code == 200
        assert replay.json()["status"] == "CONSUMED"
        assert (
            store.approval(approval_id)["decision_nonce"] == "web-decision-approve-0004"
        )
    finally:
        client.close()
        store.close()
