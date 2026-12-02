"""Durable async Link task acceptance, execution, idempotency, and recovery."""
from __future__ import annotations

import threading
import time
import hashlib
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

import openjarvis.tasks.supervisor as supervisor
from openjarvis.agents._stubs import AgentResult
from openjarvis.server.link_task_runner import LinkTaskExecutionRunner
from openjarvis.server.supervisor_routes import router
from openjarvis.tasks.supervisor import SupervisorStore


class FakeCodexEngine:
    engine_id = "codex_sdk"


class GateAgent:
    _model = "gpt-6-luna"

    def __init__(self, *, fail: bool = False):
        self.calls: list[str] = []
        self.contexts: list[list[tuple[str, str]]] = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.fail = fail

    def run(self, text, *, context=None):
        self.calls.append(text)
        self.contexts.append([
            (message.role, message.content)
            for message in (context.conversation.messages if context is not None else [])
        ])
        self.started.set()
        self.release.wait(timeout=4)
        if self.fail:
            raise RuntimeError("fake executor failure")
        return AgentResult(content="real fake answer: " + text)


def _client(
    tmp_path, monkeypatch, agent: GateAgent, *,
    workers: int = 2, min_available_memory_mib: int = 0, execution_timeout: float = 900,
):
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    monkeypatch.setenv("OPENJARVIS_API_KEY", "async-link-test-admin")
    app = FastAPI()
    app.include_router(router)
    app.state.engine = FakeCodexEngine()
    app.state.model = "gpt-6-luna"
    app.state.agent = agent
    runner = LinkTaskExecutionRunner(
        app=app, store=store, concurrency=workers, poll_interval=0.05,
        min_available_memory_mib=min_available_memory_mib,
        execution_timeout=execution_timeout,
    )
    app.state.link_task_runner = runner

    @app.on_event("startup")
    async def start_runner():
        await runner.start()

    @app.on_event("shutdown")
    async def stop_runner():
        await runner.stop()

    test_client = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345))
    return test_client, store, agent, runner


def _body(key: str, objective: str | None = None, conversation_id: str | None = None):
    body = {
        "objective": objective or f"Explain {key}",
        "capability_scope": ["read_only"],
        "idempotency_key": key,
        "requester_device_id": "a" * 32,
    }
    if conversation_id is not None:
        body["conversation_id"] = conversation_id
    return body


def test_async_acceptance_is_fast_concurrent_and_duplicate_safe(tmp_path, monkeypatch):
    agent = GateAgent()
    client, store, _, runner = _client(tmp_path, monkeypatch, agent)
    headers = {"Authorization": "Bearer async-link-test-admin"}
    try:
        with client:
            started = time.monotonic()
            first = client.post("/v1/jarvis/link/tasks?mode=async", headers=headers,
                                json=_body("async-concurrent-request-0001"))
            assert first.status_code == 202
            expected_trace = hashlib.sha256(b"async-concurrent-request-0001").hexdigest()[:12]
            assert first.headers["X-Jarvis-Trace-ID"] == expected_trace
            assert float(first.headers["X-Jarvis-Backend-Duration-Ms"]) >= 0
            assert first.headers["X-Jarvis-Server-Wall-Ms"].isdigit()
            first_task = first.json()["task_id"]
            assert time.monotonic() - started < 0.5
            assert agent.started.wait(timeout=2)
            progress = client.get(
                "/v1/jarvis/link/tasks/async-concurrent-request-0001",
                headers=headers,
            ).json()
            assert progress["state"] == "RUNNING"
            assert progress["summary"] == "The assistant is working on the task."

            second = client.post("/v1/jarvis/link/tasks?mode=async", headers=headers,
                                 json=_body("async-concurrent-request-0002"))
            assert second.status_code == 202
            second_task = second.json()["task_id"]
            assert second_task != first_task

            duplicate = client.post("/v1/jarvis/link/tasks?mode=async", headers=headers,
                                    json=_body("async-concurrent-request-0001"))
            assert duplicate.status_code == 202
            assert duplicate.json()["task_id"] == first_task
            assert duplicate.json()["idempotent_replay"] is True
            assert len(agent.calls) <= 2

            agent.release.set()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                states = [store.get_task(task_id)["state"] for task_id in (first_task, second_task)]
                if states == ["COMPLETED", "COMPLETED"]:
                    break
                time.sleep(0.025)
            assert states == ["COMPLETED", "COMPLETED"]
            assert len(agent.calls) == 2
            for key in ("async-concurrent-request-0001", "async-concurrent-request-0002"):
                row = store.link_task_run_by_idempotency_key(key)
                assert row["status"] == "COMPLETED"
                assert row["result_text"].startswith("real fake answer: Explain")
                assert row["objective_text"] is None
                events = client.get(f"/v1/jarvis/link/tasks/{key}/events?after_seq=0",
                                    headers=headers).json()["events"]
                kinds = [event["event_type"] for event in events]
                assert "link_task.queued" in kinds
                assert "link_task.started" in kinds
                assert any(event.get("payload", {}).get("to") == "COMPLETED" for event in events)
                assert all("objective" not in event.get("payload", {}) for event in events)
    finally:
        agent.release.set()
        client.close()
        store.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_async_worker_persists_failure_state(tmp_path, monkeypatch):
    agent = GateAgent(fail=True)
    client, store, _, _runner = _client(tmp_path, monkeypatch, agent, workers=1)
    headers = {"Authorization": "Bearer async-link-test-admin"}
    try:
        with client:
            accepted = client.post("/v1/jarvis/link/tasks?mode=async", headers=headers,
                                   json=_body("async-failure-request-00001"))
            assert accepted.status_code == 202
            task_id = accepted.json()["task_id"]
            assert agent.started.wait(timeout=2)
            agent.release.set()
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                task = store.get_task(task_id)
                if task["state"] == "FAILED":
                    break
                time.sleep(0.025)
            assert task["state"] == "FAILED"
            assert store.link_task_run(task_id)["status"] == "FAILED"
    finally:
        agent.release.set()
        client.close()
        store.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_resource_pressure_leaves_queue_intact_until_memory_recovers(tmp_path, monkeypatch):
    import openjarvis.server.link_task_runner as runner_module

    available_mib = 1500
    monkeypatch.setattr(
        runner_module.psutil, "virtual_memory",
        lambda: SimpleNamespace(available=available_mib * 1024 * 1024),
    )
    agent = GateAgent()
    client, store, _, _ = _client(tmp_path, monkeypatch, agent, min_available_memory_mib=2048)
    headers = {"Authorization": "Bearer async-link-test-admin"}
    try:
        with client:
            result = client.post(
                "/v1/jarvis/link/tasks?mode=async", headers=headers,
                json=_body("memory-pressure-request-0001"),
            )
            assert result.status_code == 202
            task_id = result.json()["task_id"]
            assert not agent.started.wait(timeout=0.25)
            assert store.get_task(task_id)["state"] == "CREATED"
            events = [
                event for event in store.events(task_id)
                if event["event_type"] == "link_task.resource_deferred"
            ]
            assert len(events) == 1
            assert events[0]["payload"] == {
                "reason": "low_available_memory",
                "available_memory_mib": 1500,
                "minimum_memory_mib": 2048,
            }
            available_mib = 2300
            assert agent.started.wait(timeout=2)
            agent.release.set()
    finally:
        agent.release.set()
        client.close()
        store.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_timeout_fences_task_and_keeps_slot_until_worker_returns(tmp_path, monkeypatch):
    import openjarvis.engine.codex_sdk as codex_sdk

    cleanup_started = threading.Event()
    cleanup_tasks = []

    def stop_model_process(task_id):
        cleanup_tasks.append(task_id)
        cleanup_started.set()
        return {"active": True, "confirmed": False}

    monkeypatch.setattr(codex_sdk, "cancel_active_codex_task", stop_model_process)
    agent = GateAgent()
    client, store, _, _ = _client(tmp_path, monkeypatch, agent, workers=1, execution_timeout=0.1)
    headers = {"Authorization": "Bearer async-link-test-admin"}
    try:
        with client:
            first = client.post(
                "/v1/jarvis/link/tasks?mode=async", headers=headers,
                json=_body("timeout-hung-request-0001"),
            )
            assert first.status_code == 202
            first_task = first.json()["task_id"]
            assert agent.started.wait(timeout=2)
            assert cleanup_started.wait(timeout=2)
            assert cleanup_tasks == [first_task]
            assert store.get_task(first_task)["state"] == "FAILED"
            run = store.link_task_run(first_task)
            assert run["status"] == "NEEDS_REVIEW"
            assert run["last_error"] == "worker_timeout"
            assert store.pending_model_process_cleanup_tasks() == [first_task]

            second = client.post(
                "/v1/jarvis/link/tasks?mode=async", headers=headers,
                json=_body("timeout-wait-request-0002"),
            )
            assert second.status_code == 202
            second_task = second.json()["task_id"]
            time.sleep(0.15)
            assert store.get_task(second_task)["state"] == "CREATED"
            assert len(agent.calls) == 1

            agent.release.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if store.get_task(second_task)["state"] == "COMPLETED":
                    break
                time.sleep(0.025)
            assert store.get_task(second_task)["state"] == "COMPLETED"
            assert len(agent.calls) == 2
            assert store.link_task_run(first_task)["status"] == "NEEDS_REVIEW"
            assert store.link_task_run(first_task)["result_text"] is None
    finally:
        agent.release.set()
        client.close()
        store.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_android_follow_up_uses_persistent_owner_bound_context(tmp_path, monkeypatch):
    agent = GateAgent()
    client, store, _, _runner = _client(tmp_path, monkeypatch, agent, workers=1)
    headers = {"Authorization": "Bearer async-link-test-admin"}
    conversation_id = "c" * 32
    first_key = "conversation-turn-000000001"
    second_key = "conversation-turn-000000002"
    try:
        with client:
            first = client.post(
                "/v1/jarvis/link/tasks?mode=async",
                headers=headers,
                json=_body(first_key, "What is Java?", conversation_id),
            )
            assert first.status_code == 202
            first_task_id = first.json()["task_id"]
            assert agent.started.wait(timeout=2)
            agent.release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and store.get_task(first_task_id)["state"] != "COMPLETED":
                time.sleep(0.01)
            assert store.get_task(first_task_id)["state"] == "COMPLETED"
            assert store.link_task_run(first_task_id)["conversation_id"] == conversation_id

            agent.started.clear()
            agent.release.clear()
            follow_up = client.post(
                "/v1/jarvis/link/tasks?mode=async",
                headers=headers,
                json=_body(second_key, "gimme some examples", conversation_id),
            )
            assert follow_up.status_code == 202
            follow_up_task_id = follow_up.json()["task_id"]
            assert agent.started.wait(timeout=2)
            assert agent.calls[-1] == "gimme some examples"
            assert agent.contexts[-1] == [
                ("user", "What is Java?"),
                ("assistant", "real fake answer: What is Java?"),
            ]
            agent.release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and store.get_task(follow_up_task_id)["state"] != "COMPLETED":
                time.sleep(0.01)
            assert store.get_task(follow_up_task_id)["state"] == "COMPLETED"

            duplicate = client.post(
                "/v1/jarvis/link/tasks?mode=async",
                headers=headers,
                json=_body(second_key, "gimme some examples", conversation_id),
            )
            assert duplicate.status_code == 200
            assert duplicate.json()["idempotent_replay"] is True
            assert len(agent.calls) == 2
    finally:
        agent.release.set()
        client.close()
        store.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_invalid_conversation_reference_is_rejected_before_queueing(tmp_path, monkeypatch):
    agent = GateAgent()
    client, store, _, _runner = _client(tmp_path, monkeypatch, agent, workers=1)
    headers = {"Authorization": "Bearer async-link-test-admin"}
    try:
        with client:
            invalid = client.post(
                "/v1/jarvis/link/tasks?mode=async",
                headers=headers,
                json=_body("conversation-invalid-0001", "Question", "NOT-A-DEVICE-ID"),
            )
            assert invalid.status_code == 422
            assert not agent.calls
            assert not store._db.execute("SELECT 1 FROM tasks").fetchone()
    finally:
        agent.release.set()
        client.close()
        store.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_restart_resumes_only_unclaimed_persisted_tasks(tmp_path):
    db_path = str(tmp_path / "recovery.db")
    store = SupervisorStore(db_path)
    queued = store.create_link_task("resume from durable queue", capability_scope=["read_only"],
                                    idempotency_key="async-recovery-queued-0001")
    running = store.create_link_task("do not replay after restart", capability_scope=["read_only"],
                                     idempotency_key="async-recovery-running-0001")
    store.start_link_task(running["task_id"], objective_digest=running["objective_digest"],
                          objective_text_digest=running["objective_digest"],
                          capability_scope=["read_only"], idempotency_key=running["idempotency_key"])
    store.close()

    recovered = SupervisorStore(db_path)
    try:
        queued_rows = recovered.queued_link_tasks()
        assert [row["task_id"] for row in queued_rows] == [queued["task_id"]]
        assert queued_rows[0]["objective_text"] == "resume from durable queue"
        assert recovered.get_task(running["task_id"])["state"] == "PAUSED"
        run = recovered.link_task_run(running["task_id"])
        assert run["objective_text"] is None
        assert run["status"] == "NEEDS_REVIEW"
        assert run["last_error"] == "worker_interrupted"
        assert recovered.pending_model_process_cleanup_tasks() == [running["task_id"]]
    finally:
        recovered.close()


def test_timeout_revokes_uncommitted_approval_but_preserves_committed_wait(tmp_path):
    store = SupervisorStore(str(tmp_path / "approval-timeout.db"))
    try:
        for committed in (False, True):
            task = store.create_link_task(
                "Perform a scoped Mac action", capability_scope=["assistant"],
                idempotency_key=f"timeout-approval-request-{int(committed)}",
            )
            task_id = task["task_id"]
            store.start_link_task(
                task_id, objective_digest=task["objective_digest"],
                objective_text_digest=task["objective_digest"], capability_scope=["assistant"],
                idempotency_key=task["idempotency_key"],
            )
            operation = "mcp:jarvis_mac:open_app"
            arguments = {"name": "TextEdit"}
            approval_id, _ = store.create_approval(
                task_id, operation, "TextEdit", arguments, "Test-only approval workflow",
            )
            if committed:
                store.mark_link_task_waiting_approval(task_id, approval_id)
                assert not store.expire_link_worker_turn(task_id)
                assert store.approval(approval_id)["status"] == "PENDING"
                assert store.link_task_run(task_id)["status"] == "WAITING_APPROVAL"
            else:
                assert store.expire_link_worker_turn(task_id)
                assert not store.expire_link_worker_turn(task_id)
                approval = store.approval(approval_id)
                assert approval["status"] == "EXPIRED"
                assert approval["last_error"] == "worker_timeout"
                assert approval["arguments_json"] == "{}"
                assert not store.consume_approval(
                    approval_id, task_id=task_id, operation=operation, target="TextEdit",
                    arguments=arguments,
                )
    finally:
        store.close()


def test_cancelled_queued_task_is_not_recovered_or_executed(tmp_path):
    db_path = str(tmp_path / "cancel-queued.db")
    store = SupervisorStore(db_path)
    queued = store.create_link_task("cancel before start", capability_scope=["read_only"],
                                    idempotency_key="async-cancel-queued-0001")
    result = store.cancel_link_task(queued["task_id"], actor="api:test")
    assert result["cancelled"] is True
    assert store.queued_link_tasks() == []
    assert store.link_task_run(queued["task_id"])["objective_text"] is None
    store.close()

    recovered = SupervisorStore(db_path)
    try:
        assert recovered.get_task(queued["task_id"])["state"] == "CANCELLED"
        assert recovered.queued_link_tasks() == []
    finally:
        recovered.close()


def test_worker_race_does_not_fail_an_already_claimed_task(tmp_path):
    store = SupervisorStore(str(tmp_path / "claim-race.db"))
    queued = store.create_link_task("run exactly once", capability_scope=["read_only"],
                                    idempotency_key="async-claim-race-0001")
    store.start_link_task(queued["task_id"], objective_digest=queued["objective_digest"],
                          objective_text_digest=queued["objective_digest"],
                          capability_scope=["read_only"], idempotency_key=queued["idempotency_key"])
    assert store.fail_queued_link_task(queued["task_id"], error_code="RuntimeError") is False
    assert store.get_task(queued["task_id"])["state"] == "RUNNING"
    assert store.link_task_run(queued["task_id"])["status"] == "RUNNING"
    store.close()


def test_corrupt_queued_task_is_failed_and_prompt_erased(tmp_path):
    store = SupervisorStore(str(tmp_path / "corrupt-queue.db"))
    queued = store.create_link_task("correct text", capability_scope=["read_only"],
                                    idempotency_key="async-corrupt-queue-0001")
    with store._tx() as db:
        db.execute("UPDATE link_task_runs SET objective_text=? WHERE task_id=?", ("changed text", queued["task_id"]))
    assert store.fail_queued_link_task(queued["task_id"], error_code="ObjectiveDigestMismatch") is True
    assert store.get_task(queued["task_id"])["state"] == "FAILED"
    assert store.link_task_run(queued["task_id"])["objective_text"] is None
    assert store.queued_link_tasks() == []
    store.close()


def test_existing_supervisor_database_migrates_queue_prompt_column(tmp_path):
    import sqlite3

    db_path = tmp_path / "legacy-supervisor.db"
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY,request_digest TEXT,state TEXT,current_step TEXT,capabilities_json TEXT,recovery_json TEXT,verification_json TEXT,created_at TEXT,updated_at TEXT,last_error TEXT)")
    db.execute("CREATE TABLE link_task_runs(task_id TEXT PRIMARY KEY,idempotency_key TEXT UNIQUE,objective_digest TEXT,scope TEXT,scope_digest TEXT,status TEXT,result_digest TEXT,result_summary TEXT,created_at TEXT,started_at TEXT,completed_at TEXT,last_error TEXT)")
    db.commit()
    db.close()
    store = SupervisorStore(str(db_path))
    try:
        columns = {row["name"] for row in store._db.execute("PRAGMA table_info(link_task_runs)")}
        assert "objective_text" in columns
    finally:
        store.close()


def test_queue_request_rejects_missing_worker_without_creating_a_task(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "no-worker.db"))
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    monkeypatch.setenv("OPENJARVIS_API_KEY", "async-link-test-admin")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345)) as client:
        response = client.post("/v1/jarvis/link/tasks?mode=async",
                               headers={"Authorization": "Bearer async-link-test-admin"},
                               json=_body("async-no-worker-request-0001"))
    assert response.status_code == 503
    assert store.recent_tasks() == []
    store.close()
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)
