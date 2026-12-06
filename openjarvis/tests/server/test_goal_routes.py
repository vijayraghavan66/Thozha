from __future__ import annotations

import hashlib
import json
import time
import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openjarvis.goals.models import (
    GoalActionKind,
    GoalCreate,
    GoalDisposition,
    GoalStepPlan,
    GoalStepResult,
    GoalStepContext,
    utc_now,
)
from openjarvis.goals.store import GoalStore
from openjarvis.server.app import create_app
from openjarvis.server import goal_routes
from openjarvis.server.goal_routes import _default_goal_executor, _missing_supervisor_tool_evidence
from openjarvis.tasks.supervisor import SupervisorStore, operation_digest


def _digest(owner_actor: str, goal_id: str) -> str:
    return hashlib.sha256(f"fixture-provider-action-v1:{owner_actor}:{goal_id}".encode()).hexdigest()


def _run_key(goal_id: str, checkpoint_version: int, step_index: int) -> str:
    return hashlib.sha256(
        f"goal:{goal_id}:checkpoint:{checkpoint_version}:step:{step_index}".encode()
    ).hexdigest()


def test_public_search_goal_requires_exact_input_submit_and_result_observation(tmp_path):
    store = SupervisorStore(str(tmp_path / "search-evidence.db"))
    objective = (
        "Search Google for macOS Accessibility API. Open Chrome and use computer use "
        "to inspect the screen and leave real search results visible."
    )
    task_ref = store.create_link_task(
        objective,
        capability_scope=["assistant"],
        idempotency_key="public-search-evidence-0001",
        owner_actor="device:" + "a" * 32,
    )
    store.start_link_task(
        task_ref["task_id"],
        objective_digest=task_ref["objective_digest"],
        objective_text_digest=task_ref["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task_ref["idempotency_key"],
    )
    task_id = task_ref["task_id"]
    task = store.get_task(task_id)
    missing = _missing_supervisor_tool_evidence(store, task_id, task)
    assert "verified isolated Chrome public search and result observation" in missing

    browser_session = "browser_test"
    query_hash = hashlib.sha256("macOS Accessibility API".encode()).hexdigest()
    store.record_event(task_id, "mac.desktop.browser_completed", {
        "operation": "open_browser_workspace", "app": "agent-browser",
        "success": True, "browser_session_id": browser_session,
    })
    store.record_event(task_id, "mac.desktop.dispatch_completed", {
        "operation": "desktop_action", "app": "agent-browser", "action": "type_text",
        "success": True, "query_verified": True, "query_exact": True,
        "public_search_phase": "query_input", "public_search_query_sha256": query_hash,
    })
    store.record_event(task_id, "mac.desktop.dispatch_completed", {
        "operation": "desktop_action", "app": "agent-browser", "action": "press_key",
        "success": True, "query_verified": True, "query_exact": True,
        "public_search_phase": "query_submit", "public_search_query_sha256": query_hash,
    })
    store.record_event(task_id, "mac.desktop.visual_observed", {
        "operation": "computer_use_observe", "app": "agent-browser",
        "success": True, "page_url": "https://www.google.com/search",
        "accessibility_link_count": 8,
    })
    assert "verified isolated Chrome public search and result observation" not in _missing_supervisor_tool_evidence(
        store, task_id, store.get_task(task_id)
    )
    store.close()


def test_devtools_goal_requires_fixture_shortcut_and_console_line_evidence(tmp_path):
    store = SupervisorStore(str(tmp_path / "devtools-evidence.db"))
    objective = (
        "Create a disposable local webpage with a deliberate JavaScript error. "
        "Open Chrome DevTools and investigate the console error with computer use."
    )
    task_ref = store.create_link_task(
        objective,
        capability_scope=["assistant"],
        idempotency_key="devtools-evidence-0001",
        owner_actor="device:" + "a" * 32,
    )
    store.start_link_task(
        task_ref["task_id"],
        objective_digest=task_ref["objective_digest"],
        objective_text_digest=task_ref["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task_ref["idempotency_key"],
    )
    task_id = task_ref["task_id"]
    task = store.get_task(task_id)
    assert "Chrome DevTools JavaScript error, source-line, and failed loopback request diagnosis" in _missing_supervisor_tool_evidence(store, task_id, task)
    store.record_event(task_id, "mac.desktop.computer_use_fixture_created", {
        "operation": "computer_use_create_fixture", "app": "agent-browser",
        "success": True, "fixture_id": "fixture_1234",
    })
    store.record_event(task_id, "mac.desktop.dispatch_completed", {
        "operation": "desktop_action", "app": "agent-browser", "action": "launch",
        "success": True, "verified": True,
    })
    store.record_event(task_id, "mac.desktop.dispatch_completed", {
        "operation": "desktop_action", "app": "agent-browser", "action": "press_key",
        "key": "cmd+alt+i", "success": True, "verified": True,
    })
    store.record_event(task_id, "mac.desktop.visual_observed", {
        "operation": "computer_use_observe", "app": "agent-browser",
        "success": True, "page_url": "file:///tmp/task/BrowserFixtures/fixture_1234/index.html",
        "console_reference_error_observed": True, "console_source_line_observed": True,
        "console_network_failure_observed": True, "fixture_loopback_request_observed": True,
    })
    assert "Chrome DevTools JavaScript error, source-line, and failed loopback request diagnosis" not in _missing_supervisor_tool_evidence(
        store, task_id, store.get_task(task_id)
    )
    store.close()


def _fixture_app(tmp_path, monkeypatch, *, booking_incomplete: bool = False):
    import openjarvis.tasks.supervisor as supervisor_module

    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    monkeypatch.setattr(supervisor_module, "_STORE_INSTANCE", store)
    monkeypatch.setenv("OPENJARVIS_API_KEY", "goal-test-master-key")
    owner_id = "a" * 32
    other_id = "b" * 32
    owner = f"device:{owner_id}"
    owner_token = "fixture-device-token-owner"
    other_token = "fixture-device-token-other"
    now = utc_now()
    with store._tx() as db:
        for device_id, token in ((owner_id, owner_token), (other_id, other_token)):
            db.execute(
                "INSERT INTO paired_devices(id,public_key_b64,token_hash,created_at,expires_at,device_name) VALUES(?,?,?,?,?,?)",
                (device_id, "fixture-public-key", hashlib.sha256(token.encode()).hexdigest(),
                 now.isoformat(), (now + timedelta(days=30)).isoformat(), "goal test device"),
            )
    ledger: list[dict] = []
    approvals_by_goal: dict[str, tuple[str, str, str]] = {}
    executor_results: list[tuple[str, str]] = []
    executor_errors: list[tuple[str, str]] = []
    app = None

    async def planner(view):
        # Deliberately fixed, non-purchasing fixture. This callback is injected
        # by a test; there is no public HTTP field that selects fixture mode.
        assert not hasattr(view, "owner_actor")
        owner_actor = owner
        return GoalStepPlan(
            step_key="fixture.record_once",
            action_kind=GoalActionKind.SUPERVISOR_ACTION,
            description="Record one isolated fixture action after approval",
            max_live_step_seconds=20,
            action_digest=_digest(owner_actor, view.goal_id),
        )

    async def executor(context):
        owner_actor = context.owner_actor
        provider_digest = _digest(owner_actor, context.goal.goal_id)
        target = f"fixture:{context.goal.goal_id}"
        arguments = {
            "goal_action": {
                "goal_id": context.goal.goal_id,
                "owner_actor": owner_actor,
                "run_key": context.idempotency_key,
                "action_digest": provider_digest,
                "provider_id": "fixture",
                "provider_name": "Isolated fixture",
                "operation": "fixture_goal_action",
                "action_kind": "supervisor_action",
                "action_summary": "Append one safe fixture record.",
            },
            "fixture_value": "single-approved-record",
        }
        operation = "consumer.movie_book" if booking_incomplete else "fixture_goal_action"
        arguments["goal_action"]["operation"] = operation
        arguments["goal_action"]["action_kind"] = "book" if booking_incomplete else "supervisor_action"
        if booking_incomplete:
            arguments["booking_details"] = {
                "title": "Fixture movie", "venue": "Fixture cinema", "date": "2026-12-18",
                "showtime": "09:30", "currency": "INR", "source": "fixture",
                "seats": [], "ticket_count": 2, "charges": [], "total_minor": None,
                "quote_complete": False,
            }
        if context.approved_action is None:
            task_id = store.create_task(
                "Fixture approval task",
                metadata={"source": "agent_chat", "owner_actor": owner_actor, "goal_id": context.goal.goal_id},
            )
            approval_id, digest = store.create_approval(
                task_id, operation, target, arguments,
                "Approve one isolated fixture ledger record.", ttl_seconds=120,
            )
            approvals_by_goal[context.goal.goal_id] = (approval_id, task_id, digest)
            item = store.approval(approval_id)
            return GoalStepResult(
                GoalDisposition.WAITING_APPROVAL,
                "Waiting for your approval to append one fixture record.",
                approval_id=approval_id,
                supervisor_task_id=task_id,
                supervisor_args_digest=digest,
                approval_expires_at=item["expires_at"],
            )

        approval_id = context.approved_action.approval_id
        persisted = store.approval(approval_id)
        if (
            persisted is None or persisted["status"] != "CONSUMED"
            or persisted["args_digest"] != context.approved_action.supervisor_args_digest
            or not context.mark_supervisor_action_dispatched(approval_id)
        ):
            return GoalStepResult(
                GoalDisposition.NEEDS_REVIEW,
                "The exact fixture approval could not be verified before dispatch.",
                error_code="FIXTURE_APPROVAL_MISMATCH",
            )
        ledger.append({"goal_id": context.goal.goal_id, "task_id": persisted["task_id"], "value": "single-approved-record"})
        store.transition(persisted["task_id"], "VERIFYING", expected="RUNNING", step="fixture_action_completed")
        store.transition(persisted["task_id"], "COMPLETED", expected="VERIFYING", evidence={"fixture_action": True})
        return GoalStepResult(
            GoalDisposition.COMPLETED,
            "The approved fixture record was written exactly once.",
            checkpoint={"fixture_result": "single-approved-record", "final_result": "single-approved-record"},
            progress=100,
            evidence={"source": "fixture", "action_id": context.goal.goal_id},
            supervisor_action_result="completed",
        )

    async def observed_executor(context):
        try:
            result = await executor(context)
            executor_results.append((context.goal.goal_id, result.disposition.value))
            return result
        except Exception as exc:
            executor_errors.append((type(exc).__name__, str(exc)))
            raise

    app = create_app(
        MagicMock(), "fixture-model",
        goal_planner=planner,
        goal_executor=observed_executor,
    )
    app.state.fixture_executor_results = executor_results
    app.state.fixture_executor_errors = executor_errors
    return app, store, owner_token, other_token, owner_id, ledger, approvals_by_goal


def _submit(
    client: TestClient, token: str, key: str,
    objective: str = "Record one fixture action", deadline_at: str | None = None,
):
    return client.post(
        "/v1/jarvis/goals",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "idempotency_key": key,
            "title": "Fixture goal",
            "objective": objective,
            "deadline_at": deadline_at or (utc_now() + timedelta(minutes=5)).isoformat(),
        },
    )


def _wait_for(client: TestClient, token: str, goal_id: str, predicate, timeout: float = 6.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/v1/jarvis/goals/{goal_id}", headers={"Authorization": f"Bearer {token}"})
        if response.status_code == 200:
            last = response.json()["goal"]
            if predicate(last):
                return last
        time.sleep(0.025)
    raise AssertionError(f"goal did not reach expected state; last={last}")


def test_authenticated_submit_approval_tap_resolve_once_and_reject(tmp_path, monkeypatch):
    app, store, token, other_token, device_id, ledger, approvals = _fixture_app(tmp_path, monkeypatch)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23451)) as client:
            denied = client.get("/v1/jarvis/goals")
            assert denied.status_code == 401
            master = client.get("/v1/jarvis/goals", headers={"Authorization": "Bearer goal-test-master-key"})
            assert master.status_code == 403

            stable_deadline = (utc_now() + timedelta(minutes=5)).isoformat()
            submitted = _submit(client, token, "fixture-goal-submit-0001", deadline_at=stable_deadline)
            assert submitted.status_code == 200, submitted.text
            goal_id = submitted.json()["goal"]["goal_id"]
            duplicate = _submit(client, token, "fixture-goal-submit-0001", deadline_at=stable_deadline)
            assert duplicate.status_code == 200
            assert duplicate.json()["created"] is False
            assert duplicate.json()["goal"]["goal_id"] == goal_id

            wrong_owner = client.get(f"/v1/jarvis/goals/{goal_id}", headers={"Authorization": f"Bearer {other_token}"})
            assert wrong_owner.status_code == 404
            wrong_owner_events = client.get(
                f"/v1/jarvis/goals/{goal_id}/events?after_seq=0&limit=100",
                headers={"Authorization": f"Bearer {other_token}"},
            )
            assert wrong_owner_events.status_code == 404
            try:
                waiting = _wait_for(client, token, goal_id, lambda goal: goal["status"] == "waiting_approval")
            except AssertionError as exc:
                raise AssertionError(
                    f"{exc}; executor_results={app.state.fixture_executor_results}; "
                    f"executor_errors={app.state.fixture_executor_errors}"
                ) from exc
            approval_id, task_id, supervisor_digest = approvals[goal_id]
            assert waiting["task_id"] == task_id
            pending = client.get("/v1/jarvis/approvals/pending", headers={"Authorization": f"Bearer {token}"})
            assert pending.status_code == 200
            card = next(row for row in pending.json()["approvals"] if row["id"] == approval_id)
            assert card["goal_action"]["goal_id"] == goal_id
            assert card["goal_action"]["action_digest"] == _digest(f"device:{device_id}", goal_id)
            assert card["goal_action"]["action_digest"] != card["operation_digest"]

            wrong_owner_decision = client.post(
                f"/v1/jarvis/approvals/{approval_id}/decision",
                headers={"Authorization": f"Bearer {other_token}"},
                json={
                    "decision": "approve", "task_id": task_id,
                    "expected_operation_digest": supervisor_digest,
                    "idempotency_key": "fixture-wrong-owner-decision",
                    "requester_device_id": "b" * 32,
                },
            )
            assert wrong_owner_decision.status_code == 404

            decision_body = {
                "decision": "approve", "task_id": task_id,
                "expected_operation_digest": supervisor_digest,
                "idempotency_key": "fixture-approval-decision-0001",
                "requester_device_id": device_id,
            }
            approved = client.post(
                f"/v1/jarvis/approvals/{approval_id}/decision",
                headers={"Authorization": f"Bearer {token}"}, json=decision_body,
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["status"] == "APPROVED"
            assert ledger == []  # approval tap records consent; it does not dispatch here

            resolve_body = {"event_id": "fixture-resolve-approved-0001"}
            resolved = client.post(
                f"/v1/jarvis/goals/{goal_id}/approvals/{approval_id}/resolve",
                headers={"Authorization": f"Bearer {token}"}, json=resolve_body,
            )
            assert resolved.status_code == 200, resolved.text
            completed = _wait_for(client, token, goal_id, lambda goal: goal["status"] == "completed")
            assert completed["result_text"] == "single-approved-record"
            assert len(ledger) == 1

            replay = client.post(
                f"/v1/jarvis/goals/{goal_id}/approvals/{approval_id}/resolve",
                headers={"Authorization": f"Bearer {token}"}, json=resolve_body,
            )
            assert replay.status_code == 200
            assert replay.json()["changed"] is False
            assert len(ledger) == 1
            replay_with_new_nonce = client.post(
                f"/v1/jarvis/goals/{goal_id}/approvals/{approval_id}/resolve",
                headers={"Authorization": f"Bearer {token}"},
                json={"event_id": "fixture-resolve-replay-new-nonce"},
            )
            assert replay_with_new_nonce.status_code == 200
            assert replay_with_new_nonce.json()["changed"] is False

            rejected = _submit(client, token, "fixture-goal-submit-0002", "Record a second fixture action")
            assert rejected.status_code == 200
            rejected_goal_id = rejected.json()["goal"]["goal_id"]
            _wait_for(client, token, rejected_goal_id, lambda goal: goal["status"] == "waiting_approval")
            rejected_approval, rejected_task, rejected_digest = approvals[rejected_goal_id]
            reject_body = {
                "decision": "reject", "task_id": rejected_task,
                "expected_operation_digest": rejected_digest,
                "idempotency_key": "fixture-approval-decision-0002",
                "requester_device_id": device_id,
            }
            reject = client.post(
                f"/v1/jarvis/approvals/{rejected_approval}/decision",
                headers={"Authorization": f"Bearer {token}"}, json=reject_body,
            )
            assert reject.status_code == 200 and reject.json()["status"] == "REJECTED"
            rejected_resolution = client.post(
                f"/v1/jarvis/goals/{rejected_goal_id}/approvals/{rejected_approval}/resolve",
                headers={"Authorization": f"Bearer {token}"}, json={"event_id": "fixture-resolve-reject-0002"},
            )
            assert rejected_resolution.status_code == 200, rejected_resolution.text
            final_rejected = _wait_for(client, token, rejected_goal_id, lambda goal: goal["status"] == "needs_user")
            assert len(ledger) == 1
            assert final_rejected["last_error_code"] == "APPROVAL_REJECTED"
            events = client.get(
                f"/v1/jarvis/goals/{goal_id}/events?after_seq=0&limit=100",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert events.status_code == 200
            assert any(event["type"] == "goal.approval_resolved" for event in events.json()["events"])
            assert any(event["type"] == "goal.completed" for event in events.json()["events"])
    finally:
        store.close()


def test_goal_submission_rejects_unknown_and_chunked_oversized_body(tmp_path, monkeypatch):
    app, store, token, _, _, _, _ = _fixture_app(tmp_path, monkeypatch)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23452)) as client:
            base = {
                "idempotency_key": "fixture-goal-invalid-0001",
                "title": "Fixture",
                "objective": "Read only",
                "deadline_at": (utc_now() + timedelta(minutes=5)).isoformat(),
            }
            unknown = client.post(
                "/v1/jarvis/goals", headers={"Authorization": f"Bearer {token}"},
                json={**base, "checkpoint": {"owner_actor": "spoofed"}},
            )
            assert unknown.status_code == 422

            oversized = json.dumps({**base, "objective": "x" * 40_000}).encode()
            chunks = (oversized[i:i + 1024] for i in range(0, len(oversized), 1024))
            response = client.post(
                "/v1/jarvis/goals",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                content=chunks,
            )
            assert response.status_code == 413
    finally:
        store.close()


def test_incomplete_booking_quote_cannot_be_approved_or_consumed(tmp_path, monkeypatch):
    app, store, token, _, device_id, ledger, approvals = _fixture_app(
        tmp_path, monkeypatch, booking_incomplete=True,
    )
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23453)) as client:
            submitted = _submit(client, token, "fixture-booking-submit-0001")
            assert submitted.status_code == 200
            goal_id = submitted.json()["goal"]["goal_id"]
            _wait_for(client, token, goal_id, lambda goal: goal["status"] == "waiting_approval")
            approval_id, task_id, digest = approvals[goal_id]
            response = client.post(
                f"/v1/jarvis/approvals/{approval_id}/decision",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "decision": "approve", "task_id": task_id,
                    "expected_operation_digest": digest,
                    "idempotency_key": "fixture-booking-decision-0001",
                    "requester_device_id": device_id,
                },
            )
            assert response.status_code == 409
            assert store.approval(approval_id)["status"] == "PENDING"
            assert ledger == []
    finally:
        store.close()


def test_cancel_expires_pending_goal_approval_and_prevents_detached_tap(tmp_path, monkeypatch):
    app, store, token, _, device_id, ledger, approvals = _fixture_app(tmp_path, monkeypatch)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23454)) as client:
            submitted = _submit(client, token, "fixture-goal-cancel-0001")
            assert submitted.status_code == 200
            goal_id = submitted.json()["goal"]["goal_id"]
            _wait_for(client, token, goal_id, lambda goal: goal["status"] == "waiting_approval")
            approval_id, task_id, digest = approvals[goal_id]
            cancelled = client.post(
                f"/v1/jarvis/goals/{goal_id}/cancel",
                headers={"Authorization": f"Bearer {token}"}, json={},
            )
            assert cancelled.status_code == 200
            assert cancelled.json()["goal"]["status"] == "cancelled"
            assert store.approval(approval_id)["status"] == "EXPIRED"
            pending = client.get("/v1/jarvis/approvals/pending", headers={"Authorization": f"Bearer {token}"})
            assert all(item["id"] != approval_id for item in pending.json()["approvals"])
            detached = client.post(
                f"/v1/jarvis/approvals/{approval_id}/decision",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "decision": "approve", "task_id": task_id,
                    "expected_operation_digest": digest,
                    "idempotency_key": "fixture-detached-tap-0001",
                    "requester_device_id": device_id,
                },
            )
            assert detached.status_code == 409
            assert ledger == []
    finally:
        store.close()


def test_startup_reconciles_consumed_supervisor_approval_after_restart(tmp_path, monkeypatch):
    app, store, token, _, device_id, ledger, approvals = _fixture_app(tmp_path, monkeypatch)
    goal_id = None
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23455)) as client:
            submitted = _submit(client, token, "fixture-goal-restart-0001")
            assert submitted.status_code == 200
            goal_id = submitted.json()["goal"]["goal_id"]
            waiting = _wait_for(client, token, goal_id, lambda goal: goal["status"] == "waiting_approval")
            approval_id, task_id, digest = approvals[goal_id]
            decision = client.post(
                f"/v1/jarvis/approvals/{approval_id}/decision",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "decision": "approve", "task_id": task_id,
                    "expected_operation_digest": digest,
                    "idempotency_key": "fixture-restart-decision-0001",
                    "requester_device_id": device_id,
                },
            )
            assert decision.status_code == 200
            assert store.approval(approval_id)["status"] == "APPROVED"
            assert ledger == []

        # The approval remained APPROVED in SupervisorStore, while GoalStore
        # still had a pending binding. Startup recovery consumes only that exact
        # persisted action and the fixture executor runs it once.
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23456)) as restarted:
            completed = _wait_for(restarted, token, goal_id, lambda goal: goal["status"] == "completed")
            assert completed["result_text"] == "single-approved-record"
            assert store.approval(approval_id)["status"] == "CONSUMED"
            assert len(ledger) == 1
    finally:
        store.close()


def test_expired_supervisor_approval_reconciles_without_dispatch(tmp_path, monkeypatch):
    app, store, token, _, _, ledger, approvals = _fixture_app(tmp_path, monkeypatch)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23457)) as client:
            submitted = _submit(client, token, "fixture-goal-expiry-0001")
            assert submitted.status_code == 200
            goal_id = submitted.json()["goal"]["goal_id"]
            _wait_for(client, token, goal_id, lambda goal: goal["status"] == "waiting_approval")
            approval_id, _, _ = approvals[goal_id]
            store.expire_approval(approval_id, reason="fixture expiry")
            response = client.post(
                f"/v1/jarvis/goals/{goal_id}/approvals/{approval_id}/resolve",
                headers={"Authorization": f"Bearer {token}"},
                json={"event_id": "fixture-expired-resolve-0001"},
            )
            assert response.status_code == 200, response.text
            assert store.approval(approval_id)["status"] == "EXPIRED"
            assert ledger == []
            assert response.json()["status"] in {"resolved", "expired"}
    finally:
        store.close()


def test_expired_goal_approval_is_reaped_without_any_client_resolve_poll(tmp_path, monkeypatch):
    app, supervisor, token, _, device_id, ledger, _ = _fixture_app(tmp_path, monkeypatch)
    # Deliberately disable the worker callback: expiry still must be reaped by
    # the application startup/recovery task, not by POST /resolve or a worker.
    app.state.goal_planner = None
    app.state.goal_executor = None
    try:
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 23458)) as client:
            assert app.state.goal_engine is None
            assert client.post(
                "/v1/jarvis/goals",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "idempotency_key": "fixture-no-engine-goal-0001",
                    "title": "Expire approval safely",
                    "objective": "Wait for a non-executed fixture approval.",
                    "deadline_at": (utc_now() + timedelta(minutes=10)).isoformat(),
                },
            ).status_code == 503

            now = utc_now()
            owner = f"device:{device_id}"
            goal, _ = app.state.goal_store.create_goal(
                GoalCreate(
                    owner_actor=owner,
                    idempotency_key="fixture-expiry-store-0001",
                    title="Expire approval safely",
                    objective="Wait for a non-executed fixture approval.",
                    deadline_at=now + timedelta(minutes=10),
                    next_wake_at=now,
                ),
                now=now,
            )
            task_id = supervisor.create_task(
                "Expiry-only fixture task",
                metadata={"source": "agent_chat", "owner_actor": owner, "goal_id": goal.goal_id},
            )
            provider_digest = _digest(owner, goal.goal_id)
            run_key = _run_key(goal.goal_id, goal.checkpoint_version, goal.step_index)
            operation = "fixture_goal_action"
            target = f"fixture:{goal.goal_id}"
            arguments = {
                "goal_action": {
                    "goal_id": goal.goal_id, "owner_actor": owner, "run_key": run_key,
                    "action_digest": provider_digest, "operation": operation,
                    "action_kind": "supervisor_action",
                },
                "fixture_value": "never-dispatched",
            }
            approval_id, supervisor_digest = supervisor.create_approval(
                task_id, operation, target, arguments, "Expire without executing.", ttl_seconds=1,
            )
            plan = GoalStepPlan(
                "fixture.expiring_action", GoalActionKind.SUPERVISOR_ACTION,
                "Wait for an expiring approval", 20, provider_digest,
            )
            lease = app.state.goal_store.claim_due("expiry-test", now=now)[0]
            actual_run_key = app.state.goal_store.prepare_step(lease, plan, now=now)
            assert actual_run_key == run_key
            approval = supervisor.approval(approval_id)
            waiting = app.state.goal_store.finish_step(
                lease, plan, run_key,
                GoalStepResult(
                    GoalDisposition.WAITING_APPROVAL,
                    "Waiting for the fixture approval.",
                    approval_id=approval_id,
                    supervisor_task_id=task_id,
                    supervisor_args_digest=supervisor_digest,
                    approval_expires_at=approval["expires_at"],
                ),
                now=now,
            )
            assert waiting.status.value == "waiting_approval"

            # No GET /resolve, approval decision, or other client poll occurs.
            time.sleep(6)
            recovered = app.state.goal_store.get_goal(goal.goal_id, owner)
            assert recovered.status.value != "waiting_approval"
            assert app.state.goal_store._db.execute(
                "SELECT status FROM goal_approval_bindings WHERE approval_id=?", (approval_id,),
            ).fetchone()["status"] == "expired"
            assert supervisor.approval(approval_id)["status"] == "EXPIRED"
            assert ledger == []
    finally:
        supervisor.close()


def test_default_goal_adapter_queues_link_once_and_projects_actual_result(tmp_path):
    owner = "device:" + "a" * 32
    supervisor = SupervisorStore(str(tmp_path / "supervisor.db"))
    goals = GoalStore(tmp_path / "goals.db")

    class Runner:
        is_running = True

        def __init__(self):
            self.wake_count = 0

        def wake(self):
            self.wake_count += 1

    runner = Runner()
    app = SimpleNamespace(state=SimpleNamespace(supervisor_store=supervisor, link_task_runner=runner))
    executor = _default_goal_executor(app)
    try:
        now = utc_now()
        goal, _ = goals.create_goal(
            GoalCreate(
                owner_actor=owner,
                idempotency_key="default-link-goal-0001",
                title="Check a safe fixture",
                objective="Read the deterministic fixture status and report it.",
                deadline_at=now + timedelta(minutes=10),
                next_wake_at=now,
            ),
            now=now,
        )
        view = goal.to_execution_view()
        context = GoalStepContext(
            goal=view,
            plan=GoalStepPlan("link.submit", GoalActionKind.READ_ONLY, "Queue the supervised task", 10),
            idempotency_key="a" * 64,
            timeout_seconds=10,
            cancel_event=asyncio.Event(),
            owner_actor=owner,
        )
        first = asyncio.run(executor(context))
        assert first.disposition == GoalDisposition.WAITING_UNTIL
        child_id = first.checkpoint["link_task_id"]
        assert runner.wake_count == 1
        assert supervisor.link_task_run(child_id)["owner_actor"] == owner
        assert supervisor.get_task(child_id)["state"] == "CREATED"

        duplicate = asyncio.run(executor(context))
        assert duplicate.checkpoint["link_task_id"] == child_id
        assert runner.wake_count == 1

        run = supervisor.link_task_run(child_id)
        supervisor.start_link_task(
            child_id,
            objective_digest=run["objective_digest"],
            objective_text_digest=run["objective_digest"],
            capability_scope=["assistant"],
            idempotency_key=run["idempotency_key"],
        )
        supervisor.finish_link_task(child_id, result_text="Fixture result: all checks passed.")
        monitor_context = replace(
            context,
            goal=replace(view, checkpoint={"link_task_id": child_id, "link_idempotency_key": run["idempotency_key"]}),
            plan=GoalStepPlan("link.monitor", GoalActionKind.READ_ONLY, "Read the child task result", 10),
        )
        final = asyncio.run(executor(monitor_context))
        assert final.disposition == GoalDisposition.COMPLETED
        assert final.checkpoint["final_result"] == "Fixture result: all checks passed."
        assert final.summary == "Fixture result: all checks passed."
    finally:
        goals.close()
        supervisor.close()


def test_default_goal_adapter_requires_supervisor_finder_evidence_before_completion(
    tmp_path, monkeypatch
):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "finder-fixture"
    folder.mkdir()
    (folder / "README.txt").write_text("disposable", encoding="utf-8")
    owner = "device:" + "e" * 32
    supervisor = SupervisorStore(str(tmp_path / "supervisor.db"))
    goals = GoalStore(tmp_path / "goals.db")

    class Runner:
        is_running = True

        def wake(self):
            pass

    app = SimpleNamespace(
        state=SimpleNamespace(supervisor_store=supervisor, link_task_runner=Runner())
    )
    executor = _default_goal_executor(app)
    objective = (
        f"Open Finder, find README.txt, open the file and reveal it in Finder "
        f"from `{folder}`."
    )
    try:
        now = utc_now()
        goal, _ = goals.create_goal(
            GoalCreate(
                owner_actor=owner,
                idempotency_key="finder-evidence-goal-0001",
                title="Verify Finder artifact",
                objective=objective,
                deadline_at=now + timedelta(minutes=10),
                next_wake_at=now,
            ),
            now=now,
        )
        key = "finder-evidence-link-task-0001"
        child = supervisor.create_link_task(
            objective,
            capability_scope=["assistant"],
            idempotency_key=key,
            owner_actor=owner,
            goal_id=goal.goal_id,
        )
        child_id = child["task_id"]
        supervisor.start_link_task(
            child_id,
            objective_digest=child["objective_digest"],
            objective_text_digest=child["objective_digest"],
            capability_scope=["assistant"],
            idempotency_key=key,
        )
        supervisor.finish_link_task(
            child_id,
            result_text="README.txt was opened and revealed in Finder.",
        )
        context = GoalStepContext(
            goal=replace(
                goal.to_execution_view(),
                checkpoint={"link_task_id": child_id, "link_idempotency_key": key},
            ),
            plan=GoalStepPlan(
                "link.monitor",
                GoalActionKind.READ_ONLY,
                "Verify Finder evidence",
                10,
            ),
            idempotency_key="b" * 64,
            timeout_seconds=10,
            cancel_event=asyncio.Event(),
            owner_actor=owner,
        )

        unverified = asyncio.run(executor(context))

        assert unverified.disposition == GoalDisposition.NEEDS_REVIEW
        assert unverified.error_code == "SUPERVISOR_TOOL_EVIDENCE_MISSING"
        assert "Finder file open" in unverified.summary
        assert "not marked completed" in unverified.summary

        for event_type, payload in (
            ("mac.finder.list_completed", {"operation": "finder_list_directory"}),
            ("mac.finder.list_completed", {"operation": "finder_find_files"}),
            ("mac.finder.open_completed", {"file_name": "README.txt"}),
            (
                "mac.finder.reveal_completed",
                {
                    "file_name": "README.txt",
                    "selection_verified": True,
                    "selected_node_count": 1,
                },
            ),
        ):
            supervisor.record_event(child_id, event_type, payload)

        verified = asyncio.run(executor(context))

        assert verified.disposition == GoalDisposition.COMPLETED
        assert verified.checkpoint["final_result"] == "README.txt was opened and revealed in Finder."
    finally:
        goals.close()
        supervisor.close()


def test_owner_confirmed_resume_wakes_needs_review_goal(tmp_path, monkeypatch):
    from starlette.requests import Request
    from openjarvis.goals.engine import GoalEngine

    owner = "device:" + "c" * 32
    supervisor = SupervisorStore(str(tmp_path / "supervisor.db"))
    goals = GoalStore(tmp_path / "goals.db")
    now = utc_now()
    goal, _created = goals.create_goal(
        GoalCreate(
            owner_actor=owner,
            idempotency_key="resume-needs-review-goal-0001",
            title="Resume verified state",
            objective="Check a disposable fixture after review.",
            deadline_at=now + timedelta(minutes=10),
            next_wake_at=now,
        ),
        now=now,
    )
    with goals._tx() as db:
        db.execute(
            "UPDATE goals SET status=? WHERE goal_id=?",
            ("needs_review", goal.goal_id),
        )

    async def unused_planner(_view):
        raise AssertionError("resume test must not execute the planner")

    async def unused_executor(_context):
        raise AssertionError("resume test must not execute the step")

    engine = GoalEngine(
        goals, planner=unused_planner, executor=unused_executor, worker_id="test"
    )
    app = SimpleNamespace(
        state=SimpleNamespace(
            goal_store=goals,
            goal_engine=engine,
            supervisor_store=supervisor,
        )
    )
    body = json.dumps(
        {"event_id": "resume-needs-review-event-0001", "confirmed_state": True}
    ).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": f"/v1/jarvis/goals/{goal.goal_id}/resume",
            "raw_path": b"",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1234),
            "server": ("127.0.0.1", 18557),
            "app": app,
        },
        receive=receive,
    )
    previous_owner_resolver = goal_routes._device_owner
    monkeypatch.setattr(goal_routes, "_device_owner", lambda _request: owner)

    async def resume_with_live_scheduler():
        stop = asyncio.Event()
        app.state.goal_stop_event = stop
        app.state.goal_scheduler_task = asyncio.create_task(engine.run_forever(stop))
        app.state.goal_approval_reaper_task = asyncio.create_task(stop.wait())
        try:
            # needs_review is not runnable until this owner's explicit resume.
            await asyncio.sleep(0)
            assert goal_routes.goal_runtime_health(app)["state"] == "ready"
            return await goal_routes.resume_goal(goal.goal_id, request)
        finally:
            stop.set()
            engine._wake.set()
            await asyncio.gather(app.state.goal_scheduler_task, app.state.goal_approval_reaper_task)

    try:
        result = asyncio.run(resume_with_live_scheduler())

        assert result["resumed"] is True
        assert result["goal"]["status"] == "active"
        assert goals.get_goal(goal.goal_id, owner).status.value == "active"
    finally:
        monkeypatch.setattr(goal_routes, "_device_owner", previous_owner_resolver)
        goals.close()
        supervisor.close()


def test_goal_submission_refuses_dead_scheduler_and_shutdown_reaps_cancelled_task(tmp_path, monkeypatch):
    app, store, token, _other, _device_id, _ledger, _approvals = _fixture_app(tmp_path, monkeypatch)

    async def cancel_scheduler():
        scheduler = app.state.goal_scheduler_task
        scheduler.cancel()
        await asyncio.gather(scheduler, return_exceptions=True)

    try:
        with TestClient(app) as client:
            before = goal_routes.goal_runtime_health(app)
            assert before["state"] == "ready"
            assert before["scheduler_alive"] is True
            client.portal.call(cancel_scheduler)
            stopped = goal_routes.goal_runtime_health(app)
            assert stopped["state"] == "unavailable"
            assert stopped["reason"] == "goal_scheduler_stopped"
            assert stopped["scheduler_alive"] is False
            refused = _submit(client, token, "dead-scheduler-submit-0001", "Inspect a fixture")
            assert refused.status_code == 503
            assert "goal_scheduler_stopped" in refused.text
            assert app.state.goal_store.list_goals("device:" + "a" * 32) == []
        assert app.state.goal_store is None
        assert app.state.goal_scheduler_task is None
    finally:
        store.close()


@pytest.mark.parametrize("field", ["goal_scheduler_task", "goal_approval_reaper_task"])
def test_goal_health_requires_live_scheduler_and_approval_recovery(tmp_path, monkeypatch, field):
    app, store, _token, _other, _device_id, _ledger, _approvals = _fixture_app(tmp_path, monkeypatch)

    async def stop_component():
        task = getattr(app.state, field)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    try:
        with TestClient(app) as client:
            assert goal_routes.goal_runtime_health(app)["state"] == "ready"
            client.portal.call(stop_component)
            health = goal_routes.goal_runtime_health(app)
            assert health["state"] != "ready"
            assert health["reason"] in {"goal_scheduler_stopped", "goal_approval_reaper_stopped"}
    finally:
        store.close()
