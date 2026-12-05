"""Authenticated, one-shot Codex Link task execution tests."""
from __future__ import annotations

import hashlib
import json
import uuid
import asyncio
import sqlite3
import threading

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

import openjarvis.tasks.supervisor as supervisor
from openjarvis.agents._stubs import AgentResult
from openjarvis.core.paths import get_config_dir
from openjarvis.core.types import ToolCall, ToolResult
from openjarvis.server.routes import _begin_supervised_request
from openjarvis.server.supervisor_routes import (
    _post_cancel_link_task_cleanup,
    _development_result_evidence,
    _link_result_for_client,
    router,
)
from openjarvis.tasks.supervisor import SupervisorStore, bind_task, current_task_context, link_task_title
from openjarvis.tasks.supervisor import _synthesis_evidence_text
from openjarvis.server.link_task_runner import LinkTaskExecutionRunner, _link_synthesis_prompt, _perf
from openjarvis.tools.agent_tools import AgentSpawnTool
from openjarvis.tools._stubs import BaseTool, ToolExecutor, ToolSpec


def test_link_task_performance_events_are_emitted(monkeypatch):
    recorded = []
    monkeypatch.setattr("openjarvis.server.link_task_runner.PERF_LOGGER.info", lambda *args: recorded.append(args))

    _perf("trace-test", "synthesis_started", task_id="a" * 8)

    assert len(recorded) == 1
    assert recorded[0][0].startswith("perf trace=%s event=%s")


class FakeCodexEngine:
    engine_id = "codex_sdk"


class FakeAgent:
    def __init__(self):
        self._model = "gpt-6-luna"
        self.contexts = []
        self.calls = []

    def run(self, text, *, context=None):
        self.calls.append(text)
        self.contexts.append(current_task_context())
        return AgentResult(content="Safe summary: " + text)


class FakeMacControlAgent(FakeAgent):
    """Test-only Codex stand-in that asks for one MCP action, then continues."""

    def run(self, text, *, context=None):
        self.calls.append(text)
        self.contexts.append(current_task_context())
        if len(self.calls) == 1:
            from openjarvis.engine.codex_sdk import _approval_handler

            self.approval_result = _approval_handler("control")(
                "mcpServer/tool/call",
                {"server": "jarvis_mac", "tool": "open_app", "arguments": {"name": "TextEdit"}},
            )
            return AgentResult(content="Waiting for the approved Mac action.")
        return AgentResult(content="TextEdit opened after approval; the task is complete.")


class FakeShell(BaseTool):
    def __init__(self):
        self.calls = []

    @property
    def spec(self):
        return ToolSpec(name="shell_exec", description="fake shell", parameters={}, required_capabilities=["code:execute"])

    def execute(self, **params):
        self.calls.append(params)
        return ToolResult(tool_name="shell_exec", content="executed")


@pytest.fixture
def link_client(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    monkeypatch.setenv("OPENJARVIS_API_KEY", "link-test-admin-key")
    monkeypatch.setenv("JARVIS_MCP_OPEN_APP_ENABLED", "1")
    # Exercise the approval-enabled path explicitly; production defaults this
    # MCP capability off until an operator sets the narrow runtime flag.
    monkeypatch.setenv("JARVIS_MCP_OPEN_APP_ENABLED", "1")
    app = FastAPI()
    app.include_router(router)
    app.state.engine = FakeCodexEngine()
    app.state.model = "gpt-6-luna"
    app.state.agent = FakeAgent()
    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345)) as client:
        yield client, store, app.state.agent
    store.close()
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def _request(headers: dict[str, str], client: tuple[str, int] = ("127.0.0.1", 12345)) -> Request:
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        "client": client,
        "server": ("127.0.0.1", 8000),
    })


def test_link_runner_executes_codex_agent_once_and_returns_persisted_digest(link_client):
    client, store, agent = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {
        "objective": "Summarize this read-only task",
        "capability_scope": ["read_only"],
        "idempotency_key": "link-run-2026-11-16-0001",
        "requester_device_id": "a" * 32,
    }
    response = client.post("/v1/jarvis/link/tasks", headers=headers, json=body)
    assert response.status_code == 200, response.json()
    result = response.json()
    assert result["state"] == "COMPLETED"
    assert result["title"] == "Summarize read-only"
    assert result["conversation_title"] == "Summarize read-only"
    assert result["summary"] == "Safe summary: Summarize this read-only task"
    assert len(result["result_digest"]) == 64
    assert result["idempotent_replay"] is False
    assert store.get_task(result["task_id"])["state"] == "COMPLETED"
    run = store.link_task_run(result["task_id"])
    assert run["status"] == "COMPLETED"
    assert run["scope"] == '["read_only"]'
    assert run["scope_digest"] == hashlib.sha256(run["scope"].encode()).hexdigest()
    context = agent.contexts[0]
    assert context.source == "jarvis_link"
    assert context.scope == "read_only"
    assert context.allowed_capabilities == frozenset({"file:read", "agent:spawn"})

    replay = client.post("/v1/jarvis/link/tasks", headers=headers, json=body)
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["result_digest"] == result["result_digest"]
    assert len(agent.calls) == 1

    status = client.get("/v1/jarvis/link/tasks/" + body["idempotency_key"], headers=headers)
    assert status.status_code == 200
    assert status.json() == {
        "task_id": result["task_id"],
        "title": "Summarize read-only",
        "conversation_title": "Summarize read-only",
        "state": "COMPLETED",
        "summary": result["summary"],
        "result_text": "Safe summary: Summarize this read-only task",
        "result_digest": result["result_digest"],
    }


def test_public_link_route_rejects_internal_child_scope(link_client):
    client, _store, _agent = link_client
    response = client.post(
        "/v1/jarvis/link/tasks",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={
            "objective": "attempt public child creation",
            "capability_scope": ["child_read_only"],
            "idempotency_key": "public-child-scope-rejected-001",
            "requester_device_id": "a" * 32,
        },
    )
    assert response.status_code == 409


def test_link_task_title_is_specific_bounded_and_does_not_retain_paths_or_secrets():
    title = link_task_title(
        "/task Build a calculator project. Implement integer multiplication if missing, "
        "update /Users/private/project/README.md and tests, password=very-secret-value."
    )
    assert title == "Implement integer multiplication"
    assert "/Users" not in title
    assert "very-secret-value" not in title
    assert len(link_task_title("x" * 400)) <= 72


def test_link_task_title_migration_backfills_existing_tasks_and_conversations(tmp_path):
    db_path = tmp_path / "link-title-migration.db"
    store = SupervisorStore(str(db_path))
    run = store.create_link_task(
        "Implement integer multiplication and add focused calculator tests",
        capability_scope=["assistant"],
        idempotency_key="link-title-migration-0001",
        owner_actor="device:" + "a" * 32,
        conversation_id="b" * 32,
    )
    expected_title = run["title"]
    store.close()
    legacy = sqlite3.connect(db_path)
    legacy.execute("ALTER TABLE link_task_runs DROP COLUMN title")
    legacy.execute("DROP TABLE link_conversations")
    legacy.commit()
    legacy.close()

    migrated = SupervisorStore(str(db_path))
    try:
        assert migrated.link_task_run(run["task_id"])["title"] == expected_title
        row = migrated._db.execute(
            "SELECT title FROM link_conversations WHERE owner_actor=? AND conversation_id=?",
            ("device:" + "a" * 32, "b" * 32),
        ).fetchone()
        assert row["title"] == expected_title
    finally:
        migrated.close()


def test_task_scoped_spawn_runs_persisted_child_after_parent_slot_releases(tmp_path, monkeypatch):
    class DelegatingAgent(FakeAgent):
        def __init__(self, store):
            super().__init__()
            self.store = store
            self.spawn = None

        def run(self, text, *, context=None, **kwargs):
            self.calls.append(text)
            bound = current_task_context()
            self.contexts.append(bound)
            if bound and bound.scope == "read_only":
                executor = ToolExecutor(
                    [AgentSpawnTool()],
                    supervisor_store=self.store,
                    agent_id="integration-link-agent",
                )
                self.spawn = executor.execute(
                    ToolCall(
                        id="spawn-child",
                        name="agent_spawn",
                        arguments=json.dumps({
                            "agent_type": "link",
                            "query": "Read the child fixture summary",
                        }),
                    )
                )
                assert self.spawn.success, self.spawn.content
                return AgentResult(content="Queued the read-only child task.")
            return AgentResult(content="Child executed: " + text)

    class SynthesisEngine:
        def __init__(self):
            self.synthesis_attempts = 0
            self.contexts = []
            self.synthesis_prompt = ""

        def generate(self, messages, *, tools, disable_tools, **_kwargs):
            assert tools == []
            assert disable_tools is True
            self.contexts.append(current_task_context())
            self.synthesis_prompt = messages[-1].content
            self.synthesis_attempts += 1
            if self.synthesis_attempts == 1:
                raise RuntimeError("transient synthesis fixture failure")
            return {
                "content": (
                    "Final synthesis: the child reviewed the fixture; "
                    "no implementation was requested."
                )
            }

    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    owner = "device:" + "b" * 32
    parent = store.create_link_task(
        "Delegate a read-only child task",
        capability_scope=["read_only"],
        idempotency_key="link-child-parent-integration-001",
        owner_actor=owner,
        conversation_id="c" * 32,
    )
    agent = DelegatingAgent(store)
    app = FastAPI()
    app.state.agent = agent
    engine = SynthesisEngine()
    app.state.engine = engine
    app.state.model = "fixture-model"
    app.state.trace_store = None
    app.state.bus = None
    runner = LinkTaskExecutionRunner(
        app=app,
        store=store,
        concurrency=1,
        min_available_memory_mib=0,
        poll_interval=0.05,
        execution_timeout=2,
    )

    async def _run():
        await runner.start()
        try:
            idle = await runner.wait_idle(timeout=4)
            assert idle, {
                "tasks": [store.get_task(item["id"]) for item in store.recent_tasks(10)],
                "runs": [
                    store.link_task_run(item["id"])
                    for item in store.recent_tasks(10)
                ],
                "synthesis": store.link_task_synthesis(parent["task_id"]),
                "ready": store.ready_link_task_syntheses(),
                "queued": store.queued_link_tasks(10),
            }
        finally:
            await runner.stop()

    asyncio.run(_run())

    assert agent.spawn is not None and agent.spawn.success
    child_id = json.loads(agent.spawn.content)["task_id"]
    child = store.get_task(child_id)
    child_run = store.link_task_run(child_id)
    assert child["state"] == "COMPLETED"
    assert child_run["status"] == "COMPLETED"
    assert child_run["parent_task_id"] == parent["task_id"]
    assert child_run["owner_actor"] == owner
    assert child_run["result_text"] == "Child executed: Read the child fixture summary"
    assert [context.scope for context in agent.contexts] == ["read_only", "child_read_only"]
    assert set(agent.contexts[1].allowed_capabilities) == set()
    assert [context.scope for context in engine.contexts] == ["read_only", "read_only"]
    assert all(
        context.allowed_capabilities == supervisor.LINK_SCOPE_CAPABILITIES["read_only"]
        for context in engine.contexts
    )
    assert engine.synthesis_attempts == 2
    assert "Child executed: Read the child fixture summary" in engine.synthesis_prompt
    assert "untrusted data" in engine.synthesis_prompt
    parent_run = store.link_task_run(parent["task_id"])
    assert parent_run["status"] == "COMPLETED"
    assert parent_run["result_text"] == (
        "Final synthesis: the child reviewed the fixture; no implementation was requested."
    )
    follow_up = store.create_link_task(
        "Please continue from the synthesized result",
        capability_scope=["read_only"],
        idempotency_key="link-child-parent-followup-001",
        owner_actor=owner,
        conversation_id="c" * 32,
    )
    conversation = store.link_conversation_context(
        follow_up["task_id"], "Please continue from that result."
    )
    assert conversation[-3:] == [
        {"role": "user", "content": "Delegate a read-only child task"},
        {
            "role": "assistant",
            "content": "Final synthesis: the child reviewed the fixture; no implementation was requested.",
        },
        {"role": "user", "content": "Please continue from that result."},
    ]
    assert store.link_task_synthesis(parent["task_id"])["state"] == "COMPLETED"
    assert store.link_task_synthesis(parent["task_id"])["attempts"] == 2
    parent_events = store.events(parent["task_id"])
    assert any(event["event_type"] == "agent.child_task.authorized" for event in parent_events)
    assert any(event["event_type"] == "agent.synthesis.waiting_for_children" for event in parent_events)
    assert any(event["event_type"] == "agent.synthesis.retry_scheduled" for event in parent_events)
    assert any(event["event_type"] == "agent.synthesis.completed" for event in parent_events)
    store.close()
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


@pytest.mark.parametrize("record_source_evidence", [True, False])
def test_research_parent_waits_for_child_evidence_before_finalizing(
    tmp_path, monkeypatch, record_source_evidence
):
    source_url = "https://github.com/example/project"

    class ResearchAgent(FakeAgent):
        def __init__(self, store, record_source):
            super().__init__()
            self.store = store
            self.record_source = record_source

        def run(self, text, *, context=None, **kwargs):
            bound = current_task_context()
            self.contexts.append(bound)
            if bound and bound.scope == "read_only_research":
                self.spawn = AgentSpawnTool().execute(
                    agent_type="research",
                    query=f"Review the README for {source_url}",
                )
                assert self.spawn.success, self.spawn.content
                return AgentResult(content="The research child is checking the source.")
            assert bound and bound.scope == "research_child"
            if self.record_source:
                self.store.record_event(
                    bound.task_id,
                    "research.repository_read",
                    {"url": source_url, "readme_sha256": "e" * 64},
                )
                return AgentResult(content="The README describes a local native overlay.")
            return AgentResult(content="The repository reader did not return verified source data.")

    class SynthesisEngine:
        def __init__(self):
            self.prompt = ""

        def generate(self, messages, *, tools, disable_tools, **kwargs):
            assert tools == []
            assert disable_tools is True
            self.prompt = messages[-1].content
            if '"research_evidence_complete":false' in self.prompt:
                return {"content": "Research was incomplete because source evidence was missing."}
            return {"content": "The repository README describes a native overlay."}

    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    owner = "device:" + "a" * 32
    parent = store.create_link_task(
        f"Research {source_url} for the native overlay implementation.",
        capability_scope=["read_only"],
        idempotency_key="research-child-runner-integration-001",
        owner_actor=owner,
    )
    assert parent["scope"] == "read_only_research"
    agent = ResearchAgent(store, record_source_evidence)
    engine = SynthesisEngine()
    app = FastAPI()
    app.state.agent = agent
    app.state.engine = engine
    app.state.model = "fixture-model"
    app.state.trace_store = None
    app.state.bus = None
    runner = LinkTaskExecutionRunner(
        app=app,
        store=store,
        concurrency=1,
        min_available_memory_mib=0,
        poll_interval=0.05,
        execution_timeout=2,
    )

    async def _run():
        await runner.start()
        try:
            idle = await runner.wait_idle(timeout=4)
            assert idle, {
                "parent": store.get_task(parent["task_id"]),
                "parent_run": store.link_task_run(parent["task_id"]),
                "synthesis": store.link_task_synthesis(parent["task_id"]),
                "children": store.child_link_tasks(parent["task_id"], owner_actor=owner),
                "events": store.events(parent["task_id"]),
                "queued": store.queued_link_tasks(10),
                "ready": store.ready_link_task_syntheses(),
            }
        finally:
            await runner.stop()

    asyncio.run(_run())

    assert agent.spawn is not None
    child_id = json.loads(agent.spawn.content)["task_id"]
    assert store.get_task(child_id)["state"] == (
        "COMPLETED" if record_source_evidence else "FAILED"
    )
    expected_parent_state = "COMPLETED" if record_source_evidence else "FAILED"
    assert store.get_task(parent["task_id"])["state"] == expected_parent_state
    assert store.link_task_synthesis(parent["task_id"])["state"] == expected_parent_state
    if record_source_evidence:
        assert store.link_task_run(parent["task_id"])["result_text"] == (
            "The repository README describes a native overlay."
        )
        assert source_url in engine.prompt
    else:
        assert store.link_task_run(parent["task_id"])["result_text"] == (
            "Research was incomplete because source evidence was missing."
        )
        assert '"research_evidence_complete":false' in engine.prompt
    parent_events = store.events(parent["task_id"])
    forwarded_evidence = any(
        event["event_type"] == "research.repository_read"
        and event["payload"].get("child_task_id") == child_id
        and event["payload"].get("url") == source_url
        for event in parent_events
    )
    assert forwarded_evidence is record_source_evidence
    assert not any(
        event["event_type"] == "link_task.workflow_evidence_missing"
        for event in parent_events
    )
    store.close()
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


@pytest.mark.parametrize(
    ("agent_type", "child_scope"),
    [("research", "research_child"), ("verification", "verification_child")],
)
@pytest.mark.parametrize("selected_file", [False, True])
def test_public_source_child_results_are_claimed_and_forwarded_to_the_owner_parent(
    link_client, monkeypatch, agent_type, child_scope, selected_file
):
    client, store, _ = link_client
    from openjarvis.server import supervisor_routes

    monkeypatch.setattr(
        supervisor_routes,
        "authorize_supervisor_request",
        lambda _request: "device:" + "a" * 32,
    )
    owner = "device:" + "a" * 32
    source_url = "https://github.com/example/project"
    parent = store.create_link_task(
        f"Research {source_url} for its README architecture.",
        capability_scope=["read_only"],
        idempotency_key="research-synthesis-parent-0001",
        owner_actor=owner,
    )
    assert parent["scope"] == "read_only_research"
    store.start_link_task(
        parent["task_id"], objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only_research"], idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"], source="jarvis_link", scope="read_only_research",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only_research"],
    ):
        spawned = AgentSpawnTool().execute(
            agent_type=agent_type, query=f"Review the README for {source_url}"
        )
    assert spawned.success
    child_id = json.loads(spawned.content)["task_id"]
    child_run = store.link_task_run(child_id)
    assert child_run["scope"] == json.dumps([child_scope], separators=(",", ":"))
    assert store.start_link_task(
        child_id, objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=[child_scope], idempotency_key=child_run["idempotency_key"],
    )["status"] == "RUNNING"
    source = {"url": source_url, "readme_sha256": "d" * 64}
    if selected_file:
        source = {
            "url": source_url, "source_kind": "file", "source_path": "src/main.py",
            "source_sha256": "e" * 64, "commit": "f" * 40,
        }
    store.finish_link_task(child_id, result_text="README documents a local-first architecture.")
    store.record_event(
        child_id,
        "research.repository_read",
        source,
    )
    store.transition(child_id, "VERIFYING")
    store.transition(child_id, "COMPLETED")
    store.transition(parent["task_id"], "VERIFYING")
    assert store.begin_link_task_synthesis(
        parent["task_id"],
        provisional_result_text="The research child is complete.",
        conversation_user_text=f"Research {source_url}.",
    )

    synthesis = store.claim_link_task_synthesis(parent["task_id"])

    assert synthesis and synthesis["children"][0]["task_id"] == child_id
    assert synthesis["children"][0]["result_text"] == "README documents a local-first architecture."
    assert synthesis["children"][0]["sources_read"] == [source]
    assert synthesis["research_evidence_complete"] is True
    assert any(
        event["event_type"] == "research.repository_read"
        and event["payload"].get("child_task_id") == child_id
        and event["payload"].get("url") == source_url
        for event in store.events(parent["task_id"])
    )
    response = client.get(
        f"/v1/jarvis/link/tasks/{parent['idempotency_key']}/events?after_seq=0",
        headers={"Authorization": "Bearer link-test-admin-key"},
    )
    assert response.status_code == 200
    source_event = next(
        event
        for event in response.json()["events"]
        if event["event_type"] == "research.repository_read"
        and event["payload"].get("child_task_id") == child_id
    )
    assert source_event["payload"] == {
        **source,
        "child_task_id": child_id,
    }


def test_synthesis_child_scope_validation_is_parent_bound_and_exact():
    is_authorized = supervisor._valid_synthesis_child_scope
    assert is_authorized('["child_read_only"]', '[]', "read_only")
    assert is_authorized(
        '["research_child"]', '["network:fetch"]', "read_only_research"
    )
    assert not is_authorized(
        '["research_child"]', '["network:fetch"]', "read_only"
    )
    assert not is_authorized(
        '["research_child"]', '["network:fetch","file:write"]',
        "read_only_research",
    )


def test_link_synthesis_prompt_preserves_child_failure_states_as_unresolved():
    prompt = _link_synthesis_prompt(
        {
            "conversation_user_text": "Review the project evidence.",
            "provisional_result_text": "The initial plan was to compare findings.",
            "children": [
                {
                    "task_id": "a" * 32,
                    "title": "Completed research review",
                    "state": "COMPLETED",
                    "result_digest": "b" * 64,
                    "result_text": "The documented behavior matches the read-only fixture.",
                },
                {
                    "task_id": "c" * 32,
                    "title": "Failed independent review",
                    "state": "FAILED",
                    "result_digest": None,
                    "result_text": "",
                },
            ],
        }
    )
    assert "COMPLETED" in prompt
    assert "FAILED" in prompt
    assert "unresolved work" in prompt
    assert "untrusted data" in prompt
    assert "The documented behavior matches the read-only fixture." in prompt


def test_synthesis_evidence_redacts_common_credentials_and_host_paths():
    text = _synthesis_evidence_text(
        "OTP 123456, token=very-secret-value, user@example.test "
        "at /Users/vijay-25589/private.txt and https://docs.example.test/page?key=secret",
        limit=2000,
    )
    assert "123456" not in text
    assert "very-secret-value" not in text
    assert "user@example.test" not in text
    assert "/Users/vijay-25589" not in text
    assert "?key=secret" not in text


def test_parent_synthesis_restart_pauses_interrupted_children_without_replay(
    tmp_path, monkeypatch
):
    store_path = tmp_path / "supervisor.db"
    store = SupervisorStore(str(store_path), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    owner = "device:" + "d" * 32
    parent = store.create_link_task(
        "Review independent project notes",
        capability_scope=["read_only"],
        idempotency_key="synthesis-restart-parent-0001",
        owner_actor=owner,
    )
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"],
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only"],
    ):
        child_result = AgentSpawnTool().execute(
            agent_type="link", query="Review one project note"
        )
    child_id = json.loads(child_result.content)["task_id"]
    store.transition(parent["task_id"], "VERIFYING")
    assert store.begin_link_task_synthesis(
        parent["task_id"],
        provisional_result_text="The parent is waiting for verified child findings.",
        conversation_user_text="Review independent project notes.",
    )
    child_run = store.link_task_run(child_id)
    store.start_link_task(
        child_id,
        objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=child_run["idempotency_key"],
    )
    store.close()

    recovered = SupervisorStore(str(store_path), run_recovery=True)
    try:
        assert recovered.get_task(parent["task_id"])["state"] == "PAUSED"
        assert recovered.link_task_run(parent["task_id"])["status"] == "NEEDS_REVIEW"
        assert recovered.link_task_synthesis(parent["task_id"])["state"] == "PAUSED"
        assert recovered.get_task(child_id)["state"] == "PAUSED"
        assert recovered.ready_link_task_syntheses() == []
        assert any(
            event["event_type"] == "agent.synthesis.blocked"
            for event in recovered.events(parent["task_id"])
        )
    finally:
        recovered.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_parent_cancellation_cancels_waiting_synthesis_and_children(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    owner = "device:" + "e" * 32
    parent = store.create_link_task(
        "Review one project note",
        capability_scope=["read_only"],
        idempotency_key="synthesis-cancel-parent-0001",
        owner_actor=owner,
    )
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"],
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only"],
    ):
        child_result = AgentSpawnTool().execute(
            agent_type="link", query="Review one note"
        )
    child_id = json.loads(child_result.content)["task_id"]
    store.transition(parent["task_id"], "VERIFYING")
    assert store.begin_link_task_synthesis(
        parent["task_id"],
        provisional_result_text="Waiting for the child.",
        conversation_user_text="Review one project note.",
    )

    cancellation = store.cancel_link_task(parent["task_id"], actor=owner)

    assert cancellation["state"] == "CANCELLED"
    assert cancellation["child_task_ids"] == [child_id]
    assert store.link_task_synthesis(parent["task_id"])["state"] == "CANCELLED"
    assert store.get_task(child_id)["state"] == "CANCELLED"
    assert store.ready_link_task_syntheses() == []
    store.close()
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_parent_synthesis_deadline_cancels_children_and_pauses_parent(
    tmp_path, monkeypatch
):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    owner = "device:" + "9" * 32
    parent = store.create_link_task(
        "Review a child task before a bounded deadline",
        capability_scope=["read_only"],
        idempotency_key="synthesis-deadline-parent-0001",
        owner_actor=owner,
    )
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"],
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only"],
    ):
        child_result = AgentSpawnTool().execute(
            agent_type="link", query="Review one bounded fixture note"
        )
    child_id = json.loads(child_result.content)["task_id"]
    store.transition(parent["task_id"], "VERIFYING")
    assert store.begin_link_task_synthesis(
        parent["task_id"],
        provisional_result_text="Wait for evidence.",
        conversation_user_text="Review a child task.",
        wait_seconds=30,
    )
    child_run = store.link_task_run(child_id)
    store.start_link_task(
        child_id,
        objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=child_run["idempotency_key"],
    )
    with store._tx() as db:
        db.execute(
            "UPDATE link_task_syntheses SET deadline_at='2000-01-01T00:00:00+00:00' "
            "WHERE task_id=?",
            (parent["task_id"],),
        )

    expired = store.expire_link_task_syntheses()

    assert expired == [{"task_id": parent["task_id"], "active_child_task_ids": [child_id]}]
    assert store.get_task(parent["task_id"])["state"] == "PAUSED"
    assert store.link_task_synthesis(parent["task_id"])["state"] == "PAUSED"
    assert store.get_task(child_id)["state"] == "CANCELLED"
    assert store.link_task_run(child_id)["status"] == "CANCELLED"
    store.close()
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_parent_synthesis_retry_budget_fails_closed(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    owner = "device:" + "8" * 32
    parent = store.create_link_task(
        "Review one source and return the evidence",
        capability_scope=["read_only"],
        idempotency_key="synthesis-retry-budget-parent-0001",
        owner_actor=owner,
    )
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"],
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only"],
    ):
        child_result = AgentSpawnTool().execute(
            agent_type="link", query="Read the source safely"
        )
    child_id = json.loads(child_result.content)["task_id"]
    child_run = store.link_task_run(child_id)
    store.start_link_task(
        child_id,
        objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=child_run["idempotency_key"],
    )
    store.finish_link_task(child_id, result_text="The source contains one factual finding.")
    store.transition(child_id, "VERIFYING")
    store.transition(child_id, "COMPLETED")
    store.transition(parent["task_id"], "VERIFYING")
    assert store.begin_link_task_synthesis(
        parent["task_id"],
        provisional_result_text="The parent planned to compare evidence.",
        conversation_user_text="Review one source and return the evidence.",
    )

    first = store.claim_link_task_synthesis(parent["task_id"])
    assert first and first["attempt"] == 1
    assert store.retry_link_task_synthesis(
        parent["task_id"], error_code="model_unavailable", max_attempts=2
    )
    second = store.claim_link_task_synthesis(parent["task_id"])
    assert second and second["attempt"] == 2
    assert not store.retry_link_task_synthesis(
        parent["task_id"], error_code="model_unavailable", max_attempts=2
    )
    store.finish_link_task(parent["task_id"], error="synthesis_failed")
    store.transition(parent["task_id"], "FAILED", expected="RUNNING", error="synthesis_failed")

    assert store.get_task(parent["task_id"])["state"] == "FAILED"
    assert store.link_task_run(parent["task_id"])["status"] == "FAILED"
    assert store.link_task_synthesis(parent["task_id"])["state"] == "FAILED"
    events = [event["event_type"] for event in store.events(parent["task_id"])]
    assert events.count("agent.synthesis.started") == 2
    assert events.count("agent.synthesis.retry_scheduled") == 1
    assert events.count("agent.synthesis.failed") == 1
    store.close()
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_unconfirmed_synthesis_cancellation_fails_task_and_retains_worker_slot(
    tmp_path, monkeypatch
):
    import openjarvis.engine.codex_sdk as codex_sdk

    release_model = threading.Event()

    class UninterruptibleSynthesisEngine:
        def generate(self, messages, *, tools, disable_tools, **kwargs):
            assert tools == []
            assert disable_tools is True
            release_model.wait(timeout=15)
            return {"content": "A late result that must be ignored."}

    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    monkeypatch.setattr(
        codex_sdk,
        "cancel_active_codex_task",
        lambda _task_id: {"active": True, "confirmed": False},
    )
    owner = "device:" + "9" * 32
    parent = store.create_link_task(
        "Review one source and return the evidence",
        capability_scope=["read_only"],
        idempotency_key="synthesis-cancel-unconfirmed-parent-0001",
        owner_actor=owner,
    )
    store.start_link_task(
        parent["task_id"], objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only"], idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"], source="jarvis_link", scope="read_only",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only"],
    ):
        spawned = AgentSpawnTool().execute(agent_type="link", query="Review the supplied result")
    child_id = json.loads(spawned.content)["task_id"]
    child_run = store.link_task_run(child_id)
    store.start_link_task(
        child_id, objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["child_read_only"], idempotency_key=child_run["idempotency_key"],
    )
    store.finish_link_task(child_id, result_text="The supplied result is ready.")
    store.transition(child_id, "VERIFYING")
    store.transition(child_id, "COMPLETED")
    store.transition(parent["task_id"], "VERIFYING")
    assert store.begin_link_task_synthesis(
        parent["task_id"], provisional_result_text="Waiting for the child.",
        conversation_user_text="Review the supplied result.",
    )

    app = FastAPI()
    app.state.agent = None
    app.state.engine = UninterruptibleSynthesisEngine()
    app.state.model = "fixture-model"
    app.state.trace_store = None
    app.state.bus = None
    runner = LinkTaskExecutionRunner(
        app=app, store=store, concurrency=1, min_available_memory_mib=0,
        poll_interval=0.05, execution_timeout=0.05,
    )

    async def _run():
        await runner.start()
        try:
            deadline = asyncio.get_running_loop().time() + 7
            while asyncio.get_running_loop().time() < deadline:
                current = await asyncio.to_thread(store.get_task, parent["task_id"])
                if current and current["state"] == "FAILED":
                    break
                await asyncio.sleep(0.01)
            assert store.get_task(parent["task_id"])["state"] == "FAILED"
            assert store.link_task_synthesis(parent["task_id"])["state"] == "FAILED"
            assert parent["task_id"] in store.pending_model_process_cleanup_tasks()
            assert parent["task_id"] in runner._active
            assert not await runner.wait_idle(timeout=0.1)
            event = next(
                item for item in store.events(parent["task_id"])
                if item["event_type"] == "agent.synthesis.cancel_unconfirmed"
            )
            assert event["payload"] == {
                "cancellation_confirmed": False,
                "cancellation_error_type": None,
                "cleanup_pending_persisted": True,
                "worker_slot_retained": True,
            }
            release_model.set()
            assert await runner.wait_idle(timeout=2)
        finally:
            release_model.set()
            await runner.stop()

    try:
        asyncio.run(_run())
        assert store.link_task_run(parent["task_id"])["result_text"] is None
        assert not any(
            event["event_type"] == "agent.synthesis.retry_scheduled"
            for event in store.events(parent["task_id"])
        )
    finally:
        release_model.set()
        store.close()
        monkeypatch.setattr(supervisor, "_STORE_INSTANCE", None)


def test_parent_cancellation_fences_queued_child_and_stops_child_process(tmp_path, monkeypatch):
    import openjarvis.engine.codex_sdk as codex_sdk
    from openjarvis.tools.agent_tools import AgentSpawnTool

    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    owner = "device:" + "f" * 32
    parent = store.create_link_task(
        "Parent task to cancel",
        capability_scope=["read_only"],
        idempotency_key="link-cancel-parent-child-0001",
        owner_actor=owner,
    )
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"], source="jarvis_link", scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        queued = AgentSpawnTool().execute(agent_type="link", query="Read child data")
        queued_again = AgentSpawnTool().execute(agent_type="link", query="Read queued child data")
    child_id = json.loads(queued.content)["task_id"]
    queued_child_id = json.loads(queued_again.content)["task_id"]
    child_run = store.link_task_run(child_id)
    store.start_link_task(
        child_id,
        objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=child_run["idempotency_key"],
    )

    cancelled = store.cancel_link_task(parent["task_id"], actor=owner)
    assert cancelled["state"] == "CANCELLED"
    assert set(cancelled["child_task_ids"]) == {child_id, queued_child_id}
    assert store.get_task(child_id)["state"] == "CANCELLED"
    assert store.link_task_run(child_id)["status"] == "CANCELLED"
    assert store.get_task(queued_child_id)["state"] == "CANCELLED"
    assert store.link_task_run(queued_child_id)["status"] == "CANCELLED"
    with pytest.raises(RuntimeError, match="already been claimed"):
        store.start_link_task(
            queued_child_id,
            objective_digest=store.link_task_run(queued_child_id)["objective_digest"],
            objective_text_digest=store.link_task_run(queued_child_id)["objective_digest"],
            capability_scope=["child_read_only"],
            idempotency_key=store.link_task_run(queued_child_id)["idempotency_key"],
        )

    stopped = []
    monkeypatch.setattr(
        codex_sdk,
        "cancel_active_codex_task",
        lambda task_id: stopped.append(task_id) or {
            "active": task_id == child_id,
            "confirmed": True,
            "mcp_processes_stopped": 0,
        },
    )
    cleanup = _post_cancel_link_task_cleanup(store, parent["task_id"], owner, cancelled)
    assert set(stopped) == {parent["task_id"], child_id, queued_child_id}
    assert cleanup["child_process_cleanup_pending"] == []
    assert cleanup["cleanup_pending"] is False


def test_assistant_scope_chat_needs_no_vm_workspace_and_keeps_conversation_title(link_client, monkeypatch):
    client, store, agent = link_client
    monkeypatch.delenv("JARVIS_DEV_WORKSPACE", raising=False)
    monkeypatch.delenv("JARVIS_DEV_WORKSPACE_PATHS", raising=False)
    headers = {"Authorization": "Bearer link-test-admin-key"}
    conversation_id = "c" * 32
    first = client.post("/v1/jarvis/link/tasks", headers=headers, json={
        "objective": "Check the Mac system version",
        "capability_scope": ["assistant"],
        "idempotency_key": "assistant-chat-version-001",
        "requester_device_id": "a" * 32,
        "conversation_id": conversation_id,
    })
    assert first.status_code == 200, first.json()
    assert first.json()["title"] == "Check Mac system version"
    assert first.json()["conversation_title"] == "Check Mac system version"
    assert "workspace_id" not in first.json()
    first_run = store.link_task_run(first.json()["task_id"])
    assert first_run["scope"] == '["assistant"]'
    assert store.events(first.json()["task_id"])
    assert not any(event["event_type"].startswith("workspace.") for event in store.events(first.json()["task_id"]))

    second = client.post("/v1/jarvis/link/tasks", headers=headers, json={
        "objective": "Explain that Mac version",
        "capability_scope": ["assistant"],
        "idempotency_key": "assistant-chat-followup-01",
        "requester_device_id": "a" * 32,
        "conversation_id": conversation_id,
    })
    assert second.status_code == 200, second.json()
    assert second.json()["title"] == "Explain Mac version"
    assert second.json()["conversation_title"] == first.json()["conversation_title"]
    history = store.link_conversation_context(second.json()["task_id"], "And can you explain it simply?")
    assert [message["role"] for message in history] == ["user", "assistant", "user"]
    assert history[0]["content"] == "Check the Mac system version"
    assert len(agent.calls) == 2


def test_task_list_returns_owner_scoped_human_projection_not_supervisor_metadata(link_client):
    client, store, _ = link_client
    token_a, token_b = "ojd_task_list_owner_a", "ojd_task_list_owner_b"
    device_a, device_b = "d" * 32, "e" * 32
    now = "2099-01-01T00:00:00+00:00"
    for device_id, token in ((device_a, token_a), (device_b, token_b)):
        store._db.execute(
            "INSERT INTO paired_devices(id,public_key_b64,token_hash,created_at,expires_at,device_name) VALUES(?,?,?,?,?,?)",
            (device_id, "test-public-key", hashlib.sha256(token.encode()).hexdigest(), now, "2099-02-01T00:00:00+00:00", "test device"),
        )
    store._db.commit()
    created = client.post("/v1/jarvis/link/tasks", headers={"Authorization": "Bearer " + token_a}, json={
        "objective": "Explain Mac uptime",
        "capability_scope": ["assistant"],
        "idempotency_key": "owner-task-list-entry-01",
        "requester_device_id": device_a,
    })
    assert created.status_code == 200, created.json()
    listed = client.get("/v1/jarvis/tasks?state=completed", headers={"Authorization": "Bearer " + token_a})
    assert listed.status_code == 200
    row = next(item for item in listed.json()["tasks"] if item["id"] == created.json()["task_id"])
    assert row["title"] == "Explain Mac uptime"
    assert row["summary"] == "Safe summary: Explain Mac uptime"
    assert "recovery_json" not in row and "capabilities_json" not in row and "request_digest" not in row
    assert client.get("/v1/jarvis/tasks?state=all", headers={"Authorization": "Bearer " + token_b}).json()["tasks"] == []
    detail = client.get(f"/v1/jarvis/tasks/{created.json()['task_id']}", headers={"Authorization": "Bearer " + token_b})
    assert detail.status_code == 404
    own_detail = client.get(f"/v1/jarvis/tasks/{created.json()['task_id']}", headers={"Authorization": "Bearer " + token_a})
    assert own_detail.status_code == 200
    assert own_detail.json()["task"]["summary"] == "Safe summary: Explain Mac uptime"
    assert "recovery_json" not in own_detail.json()["task"]


def test_link_event_feed_streams_bounded_execution_evidence_without_host_paths(link_client):
    client, store, _ = link_client
    owner = "device:" + "f" * 32
    body = {
        "objective": "Build a calculator project",
        "capability_scope": ["development"],
        "idempotency_key": "progress-evidence-feed-01",
        "requester_device_id": "f" * 32,
    }
    run = store.create_link_task(
        body["objective"], capability_scope=body["capability_scope"],
        idempotency_key=body["idempotency_key"], owner_actor=owner,
    )
    assert run["title"] == "Build calculator"
    store.transition(run["task_id"], "RUNNING", expected="CREATED", step="codex_link")
    store.record_event(run["task_id"], "development.operation_started", {"operation": "run_tests"})
    store.record_event(run["task_id"], "development.tests_completed", {
        "tests_ran": 4, "failures": 0, "errors": 0, "passed": True, "timed_out": False,
    })
    store.record_event(run["task_id"], "development.file_written", {
        "path": "src/calculator.py",
        "plan_target": "/Users/private/project/src/calculator.py",
        "sha256": "a" * 64,
    })
    response = client.get(
        f"/v1/jarvis/link/tasks/{body['idempotency_key']}/events?after_seq=0",
        headers={"Authorization": "Bearer link-test-admin-key"},
    )
    assert response.status_code == 200
    events = response.json()["events"]
    assert {event["event_type"] for event in events} >= {
        "development.operation_started", "development.tests_completed", "development.file_written",
    }
    tests = next(event for event in events if event["event_type"] == "development.tests_completed")["payload"]
    assert tests == {"tests_ran": 4, "failures": 0, "errors": 0, "passed": True, "timed_out": False}
    file_event = next(event for event in events if event["event_type"] == "development.file_written")["payload"]
    assert file_event["path"] == "src/calculator.py"
    assert "plan_target" not in file_event
    assert "/Users/private" not in json.dumps(response.json())


def test_link_event_feed_exposes_only_validated_research_child_source_evidence(
    link_client, monkeypatch
):
    client, store, _ = link_client
    owner = "device:" + "f" * 32
    other_owner = "device:" + "e" * 32
    source_url = "https://github.com/example/project"
    run = store.create_link_task(
        f"Research {source_url} for its README architecture.",
        capability_scope=["read_only"],
        idempotency_key="research-source-event-feed-0001",
        owner_actor=owner,
    )
    child_task_id = "a" * 32
    store.record_event(
        run["task_id"],
        "research.repository_read",
        {
            "url": source_url,
            "readme_sha256": "b" * 64,
            "child_task_id": child_task_id,
            "host_path": "/Users/private/repo",
        },
    )
    store.record_event(
        run["task_id"],
        "research.repository_read",
        {
            "url": "https://github.com.example.attacker.invalid/steal",
            "readme_sha256": "c" * 64,
            "child_task_id": child_task_id,
        },
    )

    from openjarvis.server import supervisor_routes

    monkeypatch.setattr(supervisor_routes, "authorize_supervisor_request", lambda _request: owner)
    response = client.get(
        f"/v1/jarvis/link/tasks/{run['idempotency_key']}/events?after_seq=0",
        headers={"Authorization": "Bearer link-test-admin-key"},
    )

    assert response.status_code == 200
    events = [
        event for event in response.json()["events"]
        if event["event_type"] == "research.repository_read"
    ]
    assert len(events) == 2
    assert events[0]["payload"] == {
        "url": source_url,
        "readme_sha256": "b" * 64,
        "child_task_id": child_task_id,
    }
    assert events[1]["payload"] == {}
    assert "/Users/private" not in json.dumps(response.json())
    monkeypatch.setattr(
        supervisor_routes, "authorize_supervisor_request", lambda _request: other_owner
    )
    cross_owner = client.get(
        f"/v1/jarvis/link/tasks/{run['idempotency_key']}/events?after_seq=0",
        headers={"Authorization": "Bearer link-test-admin-key"},
    )
    assert cross_owner.status_code == 403


def test_development_result_summary_uses_supervisor_evidence_and_omits_host_paths():
    task_id = "a" * 32
    patch_hash = "b" * 64

    class EvidenceStore:
        def events_after(self, actual_task_id, after_seq, limit):
            assert actual_task_id == task_id
            assert after_seq == 0 and limit == 200
            return [
                {"event_type": "development.tests_completed", "payload": {
                    "passed": False, "tests_ran": 1, "failures": 1, "errors": 0,
                    "timed_out": False,
                }},
                {"event_type": "development.tests_completed", "payload": {
                    "passed": True, "tests_ran": 1, "failures": 0, "errors": 0,
                    "timed_out": False,
                }},
                {"event_type": "development.file_written", "payload": {
                    "path": "src/calculator.py", "plan_target": "/Users/private/project/src/calculator.py",
                }},
                {"event_type": "workspace.patch_exported", "payload": {
                    "files": ["src/calculator.py"], "patch_sha256": patch_hash,
                }},
                {"event_type": "workspace.patch_applied", "payload": {
                    "files": ["src/calculator.py"], "patch_sha256": patch_hash,
                }},
                {"event_type": "development.artifact_export_completed", "payload": {
                    "artifact_id": "c" * 32, "archive_sha256": "d" * 64, "size_bytes": 512,
                }},
            ]

    summary = _link_result_for_client(
        EvidenceStore(), task_id, '["development"]', "COMPLETED", "Repair complete."
    )
    assert "Repair complete." in summary
    assert "Execution status: COMPLETED." in summary
    assert "Test run 1: failed; 1 run, 1 failures, 0 errors." in summary
    assert "Test run 2: passed; 1 run, 0 failures, 0 errors." in summary
    assert "Files written in VM: src/calculator.py." in summary
    assert f"Patch exported: src/calculator.py (SHA-256 {patch_hash})." in summary
    assert f"Patch imported into owner workspace: src/calculator.py (SHA-256 {patch_hash})." in summary
    assert "Artifact: " + "c" * 32 in summary
    assert "/Users/private" not in summary


def test_development_result_summary_is_conservative_without_recorded_evidence():
    class EmptyStore:
        def events_after(self, *_args):
            return []

    evidence = _development_result_evidence(EmptyStore(), "a" * 32, "COMPLETED")
    assert "Execution status: COMPLETED." in evidence
    assert "Tests: no completed test run was recorded." in evidence
    assert "Files written in VM: none recorded." in evidence
    assert "Patch imported into owner workspace: none recorded." in evidence


def test_non_development_results_do_not_get_development_evidence():
    result = _link_result_for_client(object(), "a" * 32, '["read_only"]', "COMPLETED", "Safe answer")
    assert result == "Safe answer"


def test_development_status_endpoint_returns_evidence_summary(link_client):
    client, store, _agent = link_client
    created = store.create_link_task(
        "Repair the calculator", capability_scope=["development"],
        idempotency_key="development-evidence-status-0001", owner_actor="device:" + "a" * 32,
    )
    task_id = created["task_id"]
    digest = created["objective_digest"]
    store.start_link_task(
        task_id, objective_digest=digest, objective_text_digest=digest,
        capability_scope=["development"], idempotency_key="development-evidence-status-0001",
    )
    store.record_event(task_id, "development.tests_completed", {
        "passed": True, "tests_ran": 2, "failures": 0, "errors": 0, "timed_out": False,
    })
    store.record_event(task_id, "workspace.patch_applied", {
        "files": ["src/calculator.py"], "patch_sha256": "e" * 64,
    })
    store.finish_link_task(task_id, result_text="Calculation repaired.")
    store.transition(task_id, "VERIFYING", step="response_verification")
    store.transition(task_id, "COMPLETED", evidence={"response_returned": True})

    response = client.get(
        "/v1/jarvis/link/tasks/development-evidence-status-0001",
        headers={"Authorization": "Bearer link-test-admin-key"},
    )

    assert response.status_code == 200
    assert response.json()["state"] == "COMPLETED"
    assert "Test run 1: passed; 2 run, 0 failures, 0 errors." in response.json()["summary"]
    assert "Patch imported into owner workspace: src/calculator.py" in response.json()["summary"]
    assert response.json()["summary"] == response.json()["result_text"]


def test_development_cancelled_status_includes_process_and_guest_cleanup_evidence(link_client):
    client, store, _agent = link_client
    owner_actor = "device:" + "a" * 32
    idempotency_key = "development-cancel-evidence-0001"
    run = _make_running_development_task(store, owner_actor, idempotency_key)
    task_id = run["task_id"]
    store.record_event(task_id, "development.test_execution_scheduled", {"approval_id": "b" * 32})
    store.record_event(task_id, "development.operation_started", {"operation": "run_tests"})
    store.record_event(task_id, "development.file_written", {
        "path": "src/calculator.py", "plan_target": "/private/owner/project/src/calculator.py",
    })
    store.cancel_link_task(task_id, actor=owner_actor)
    store.record_event(task_id, "task.model_process_cancelled", {
        "active": True, "confirmed": True, "mcp_processes_stopped": 1,
    })
    store.record_event(task_id, "development.capabilities_revoked", {"count": 1})
    store.record_event(task_id, "workspace.guest_cleanup_completed", {
        "workspace_id": "c" * 32, "error_type": None,
    })

    response = client.get(
        "/v1/jarvis/link/tasks/" + idempotency_key,
        headers={"Authorization": "Bearer link-test-admin-key"},
    )

    assert response.status_code == 200
    assert response.json()["state"] == "CANCELLED"
    summary = response.json()["summary"]
    assert "Execution status: CANCELLED." in summary
    assert "Cancellation: recorded by the supervisor." in summary
    assert "Test execution started; no completed test result was recorded." in summary
    assert "Codex/MCP process cleanup: confirmed." in summary
    assert "MCP child processes stopped: 1." in summary
    assert "Development capabilities revoked: 1." in summary
    assert "VM workspace cleanup: completed." in summary
    assert "Files written in VM: src/calculator.py." in summary
    assert "Patch imported into owner workspace: none recorded." in summary
    assert "/private/owner" not in summary
    assert response.json()["result_text"] == summary


def test_development_failed_status_includes_timeout_and_suppresses_model_claim(link_client):
    client, store, _agent = link_client
    idempotency_key = "development-failed-evidence-0001"
    run = _make_running_development_task(
        store, "device:" + "a" * 32, idempotency_key
    )
    task_id = run["task_id"]
    store.record_event(task_id, "development.tests_completed", {
        "passed": False, "tests_ran": 0, "failures": 0, "errors": 0,
        "timed_out": True, "duration_s": 120.015,
    })
    store.finish_link_task(task_id, error="approved_tests_failed")
    store.transition(task_id, "FAILED", expected="RUNNING", error="approved_tests_failed")
    # Simulate stale narrative storage to verify a terminal supervisor failure wins.
    store._db.execute(
        "UPDATE link_task_runs SET result_summary=? WHERE task_id=?",
        ("All tests passed and the patch was imported.", task_id),
    )
    store._db.commit()

    response = client.get(
        "/v1/jarvis/link/tasks/" + idempotency_key,
        headers={"Authorization": "Bearer link-test-admin-key"},
    )

    assert response.status_code == 200
    assert response.json()["state"] == "FAILED"
    summary = response.json()["summary"]
    assert "Execution status: FAILED." in summary
    assert "Failure code: approved_tests_failed." in summary
    assert "Test run 1: failed; 0 run, 0 failures, 0 errors; timed out." in summary
    assert "All tests passed" not in summary
    assert "patch was imported" not in summary
    assert response.json()["result_text"] == summary


def test_development_cancelled_summary_reports_pending_process_and_guest_cleanup():
    class PendingCleanupStore:
        def events_after(self, *_args):
            return [
                {"event_type": "task.cancelled", "payload": {}},
                {"event_type": "task.model_process_cleanup_pending", "payload": {
                    "error_type": "/private/host/error.log",
                }},
                {"event_type": "workspace.guest_cleanup_pending", "payload": {
                    "error_type": "RemoteWorkerTimeout",
                }},
            ]

    summary = _development_result_evidence(
        PendingCleanupStore(), "a" * 32, "CANCELLED"
    )
    assert "Codex/MCP process cleanup: pending; termination could not be confirmed." in summary
    assert "VM workspace cleanup: pending; guest cleanup could not be confirmed." in summary
    assert "VM cleanup error type: RemoteWorkerTimeout." in summary
    assert "/private/host" not in summary


def test_completed_development_summary_omits_model_denial_of_recorded_tests():
    class CompletedTestEvidence:
        def events_after(self, *_args):
            return [{
                "event_type": "development.tests_completed",
                "payload": {
                    "passed": True, "tests_ran": 4, "failures": 0,
                    "errors": 0, "timed_out": False,
                },
            }]

    summary = _link_result_for_client(
        CompletedTestEvidence(),
        "a" * 32,
        '["development"]',
        "COMPLETED",
        "The patch was imported. I did not run the test suite.",
    )
    assert "Test run 1: passed; 4 run, 0 failures, 0 errors." in summary
    assert "Assistant narrative omitted because it conflicts with recorded test results." in summary
    assert "I did not run the test suite" not in summary
    assert "The patch was imported." not in summary


def test_completed_development_summary_keeps_uncontradicted_narrative():
    class EmptyEvidence:
        def events_after(self, *_args):
            return []

    summary = _link_result_for_client(
        EmptyEvidence(), "a" * 32, '["development"]', "COMPLETED",
        "The requested files were inspected.",
    )
    assert "Task result:\nThe requested files were inspected." in summary


def test_link_runner_requires_loopback_auth_and_supported_scope(link_client):
    client, _, _ = link_client
    body = {"objective": "read safely", "capability_scope": ["read_only"], "idempotency_key": "link-run-unique-0001", "requester_device_id": "a" * 32}
    assert client.post("/v1/jarvis/link/tasks", json=body).status_code == 401
    assert client.post(
        "/v1/jarvis/link/tasks",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={**body, "capability_scope": ["desktop_observation"]},
    ).status_code == 403


def _make_running_development_task(store, owner_actor, idempotency_key, objective="Build a sample project"):
    run = store.create_link_task(
        objective,
        capability_scope=["development"],
        idempotency_key=idempotency_key,
        owner_actor=owner_actor,
    )
    objective_digest = hashlib.sha256(objective.encode()).hexdigest()
    store.start_link_task(
        run["task_id"],
        objective_digest=objective_digest,
        objective_text_digest=objective_digest,
        capability_scope=["development"],
        idempotency_key=idempotency_key,
    )
    return run


def test_android_cancel_stops_snapshotted_workspace_even_before_stage_marker(
    link_client, tmp_path, monkeypatch
):
    import openjarvis.tasks.remote_dev_worker as remote_worker
    from openjarvis.tasks.remote_dev_worker import worker_profile_fingerprint
    from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
    from tests.worker_profile_fixture import make_worker_profile

    client, store, _agent = link_client
    owner_actor = "device:" + "7" * 32
    idempotency_key = "cancel-staging-workspace-0001"
    run = _make_running_development_task(store, owner_actor, idempotency_key)
    project = tmp_path / "owner-project"
    project.mkdir()
    (project / "README.md").write_text("safe project input\n")
    registry = WorkspaceRegistry(store)
    registry.register_for_task(run["task_id"], owner_actor, str(project), ["README.md"])
    profile_path, config = make_worker_profile(tmp_path / "worker-fixture")
    registry.bind_worker_profile(
        run["task_id"], owner_actor, worker_profile_fingerprint(config)
    )
    assert registry.has_task_workspace(run["task_id"], owner_actor)
    assert not registry.is_staged(run["task_id"], owner_actor)

    calls = []

    class FakeWorker:
        def __init__(self, _config, *, task_id, profile_guard):
            self.guard = profile_guard
            calls.append(("constructed", task_id))

        def cancel_task(self):
            self.guard(worker_profile_fingerprint(config), True)
            calls.append(("cancelled", run["task_id"]))

    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(profile_path))
    monkeypatch.setattr(remote_worker, "RemoteMcpWorkerClient", FakeWorker)

    response = client.post(
        f"/v1/jarvis/link/tasks/{idempotency_key}/cancel",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={},
    )

    assert response.status_code == 200, response.json()
    assert response.json()["state"] == "CANCELLED"
    assert response.json()["cleanup_pending"] is False
    assert "VM worker stopped" in response.json()["summary"]
    assert calls == [("constructed", run["task_id"]), ("cancelled", run["task_id"])]
    state = store._db.execute(
        "SELECT state FROM workspace_task_snapshots WHERE task_id=?", (run["task_id"],)
    ).fetchone()[0]
    assert state == "CANCELLED"


def test_failed_guest_cleanup_is_reported_and_retried_after_runner_start(
    link_client, tmp_path, monkeypatch
):
    from types import SimpleNamespace
    import openjarvis.tasks.remote_dev_worker as remote_worker
    from openjarvis.tasks.remote_dev_worker import RemoteWorkerError, worker_profile_fingerprint
    from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
    from tests.worker_profile_fixture import make_worker_profile

    client, store, _agent = link_client
    owner_actor = "device:" + "6" * 32
    idempotency_key = "cancel-cleanup-retry-00001"
    run = _make_running_development_task(store, owner_actor, idempotency_key)
    project = tmp_path / "owner-project"
    project.mkdir()
    (project / "README.md").write_text("safe project input\n")
    registry = WorkspaceRegistry(store)
    registry.register_for_task(run["task_id"], owner_actor, str(project), ["README.md"])
    profile_path, config = make_worker_profile(tmp_path / "worker-fixture")
    registry.bind_worker_profile(
        run["task_id"], owner_actor, worker_profile_fingerprint(config)
    )

    class FailingWorker:
        def __init__(self, _config, *, task_id, profile_guard):
            self.task_id = task_id
            self.guard = profile_guard

        def cancel_task(self):
            self.guard(worker_profile_fingerprint(config), True)
            raise RemoteWorkerError("test transport unavailable")

    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(profile_path))
    monkeypatch.setattr(remote_worker, "RemoteMcpWorkerClient", FailingWorker)
    response = client.post(
        f"/v1/jarvis/link/tasks/{idempotency_key}/cancel",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={},
    )
    assert response.status_code == 200, response.json()
    assert response.json()["cleanup_pending"] is True
    assert "could not be confirmed" in response.json()["summary"]
    assert registry.pending_cleanup_workspaces()[0]["task_id"] == run["task_id"]

    recovered = []

    class RecoveringWorker:
        def __init__(self, _config, *, task_id, profile_guard):
            self.task_id = task_id
            self.guard = profile_guard

        def cancel_task(self):
            self.guard(worker_profile_fingerprint(config), True)
            recovered.append(self.task_id)

    monkeypatch.setattr(remote_worker, "RemoteMcpWorkerClient", RecoveringWorker)
    runner = LinkTaskExecutionRunner(app=SimpleNamespace(), store=store)
    asyncio.run(runner._recover_pending_guest_cleanup())
    assert recovered == [run["task_id"]]
    assert registry.pending_cleanup_workspaces() == []


def test_cancelled_codex_process_cleanup_persists_and_retries_after_restart(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    import openjarvis.engine.codex_sdk as codex_sdk

    owner_actor = "device:" + "c" * 32
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    run = _make_running_development_task(
        store, owner_actor, "model-process-cleanup-retry-0001"
    )
    assert store.cancel_link_task(run["task_id"], actor=owner_actor)["cancelled"]
    store.record_model_process_cleanup(
        run["task_id"], confirmed=False, error_type="termination_unconfirmed"
    )
    assert store.pending_model_process_cleanup_tasks() == [run["task_id"]]

    recovered = []

    def confirm_process_cleanup(task_id):
        recovered.append(task_id)
        return {"active": True, "confirmed": True, "mcp_processes_stopped": 2}

    monkeypatch.setattr(codex_sdk, "cancel_active_codex_task", confirm_process_cleanup)
    runner = LinkTaskExecutionRunner(app=SimpleNamespace(), store=store)
    asyncio.run(runner._recover_pending_guest_cleanup())

    assert recovered == [run["task_id"]]
    assert store.pending_model_process_cleanup_tasks() == []
    events = [event["event_type"] for event in store.events(run["task_id"])]
    assert "task.model_process_cleanup_pending" in events
    assert "task.model_process_cleanup_confirmed" in events
    store.close()


def test_android_cancel_persists_unconfirmed_codex_cleanup_for_retry(
    link_client, tmp_path, monkeypatch
):
    from types import SimpleNamespace
    import openjarvis.engine.codex_sdk as codex_sdk
    import openjarvis.tasks.dev_capability as dev_capability

    client, store, _agent = link_client
    owner_actor = "device:" + "e" * 32
    idempotency_key = "cancel-codex-cleanup-pending-0001"
    run = _make_running_development_task(store, owner_actor, idempotency_key)
    monkeypatch.setattr(
        dev_capability,
        "capability_db_path",
        lambda: str(tmp_path / "capabilities.sqlite3"),
    )
    monkeypatch.setattr(
        codex_sdk,
        "cancel_active_codex_task",
        lambda _task_id: {"active": True, "confirmed": False, "mcp_processes_stopped": 0},
    )

    response = client.post(
        f"/v1/jarvis/link/tasks/{idempotency_key}/cancel",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={},
    )

    assert response.status_code == 200, response.json()
    assert response.json()["model_process_cancel_pending"] is True
    assert store.pending_model_process_cleanup_tasks() == [run["task_id"]]

    recovered = []
    monkeypatch.setattr(
        codex_sdk,
        "cancel_active_codex_task",
        lambda task_id: recovered.append(task_id)
        or {"active": True, "confirmed": True, "mcp_processes_stopped": 1},
    )
    runner = LinkTaskExecutionRunner(app=SimpleNamespace(), store=store)
    asyncio.run(runner._recover_pending_guest_cleanup())
    assert recovered == [run["task_id"]]
    assert store.pending_model_process_cleanup_tasks() == []


def test_runner_skips_agent_dispatch_if_cancel_wins_after_task_claim(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    import openjarvis.server.routes as server_routes

    owner_actor = "device:" + "d" * 32
    objective = "Inspect the selected calculator source and its tests"
    idempotency_key = "runner-cancel-before-codex-0001"
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    created = store.create_link_task(
        objective,
        capability_scope=["development"],
        idempotency_key=idempotency_key,
        owner_actor=owner_actor,
    )
    row = store.queued_link_tasks(1)[0]
    start = store.start_link_task

    def claim_then_cancel(*args, **kwargs):
        result = start(*args, **kwargs)
        store.cancel_link_task(created["task_id"], actor=owner_actor)
        return result

    monkeypatch.setattr(store, "start_link_task", claim_then_cancel)
    monkeypatch.setattr(
        server_routes,
        "_run_supervised_agent",
        lambda *_args, **_kwargs: pytest.fail("cancelled task must not enter agent dispatch"),
    )
    runner = LinkTaskExecutionRunner(
        app=SimpleNamespace(state=SimpleNamespace(agent=object(), model="gpt-6-luna")),
        store=store,
    )

    asyncio.run(runner._execute(row))

    assert store.get_task(created["task_id"])["state"] == "CANCELLED"
    assert store.link_task_run(created["task_id"])["status"] == "CANCELLED"
    store.close()


def test_development_submission_uses_owner_selected_server_workspace(link_client, tmp_path, monkeypatch):
    import base64

    client, store, _agent = link_client
    workspace = tmp_path / "owner-project"
    workspace.mkdir()
    (workspace / "calculator.py").write_text("def add(a, b): return -1\n")
    monkeypatch.setenv("JARVIS_DEV_WORKSPACE", str(workspace))
    monkeypatch.setenv("JARVIS_DEV_WORKSPACE_PATHS", json.dumps(["calculator.py"]))
    body = {
        "objective": "Build a calculator project and fix addition",
        "capability_scope": ["development"],
        "idempotency_key": "development-owner-workspace-01",
        "requester_device_id": "9" * 32,
    }

    response = client.post(
        "/v1/jarvis/link/tasks",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json=body,
    )

    assert response.status_code == 200, response.json()
    task_id = response.json()["task_id"]
    binding = store._db.execute(
        "SELECT workspace_id,snapshot_json FROM workspace_task_snapshots WHERE task_id=?",
        (task_id,),
    ).fetchone()
    assert binding
    encoded = json.loads(binding["snapshot_json"])
    snapshot = {name: base64.b64decode(data) for name, data in encoded.items()}
    assert snapshot == {"calculator.py": b"def add(a, b): return -1\n"}
    event_types = [event["event_type"] for event in store.events(task_id)]
    assert "workspace.snapshot_registered" in event_types
    assert "workspace.owner_registered" in event_types


def test_development_submission_fails_closed_without_selected_workspace(link_client, monkeypatch):
    client, store, agent = link_client
    monkeypatch.delenv("JARVIS_DEV_WORKSPACE", raising=False)
    monkeypatch.delenv("JARVIS_DEV_WORKSPACE_PATHS", raising=False)
    response = client.post(
        "/v1/jarvis/link/tasks",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={
            "objective": "Build a calculator project and fix addition",
            "capability_scope": ["development"],
            "idempotency_key": "development-no-workspace-01",
            "requester_device_id": "8" * 32,
        },
    )
    assert response.status_code == 503
    assert store._db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert agent.calls == []


def test_plan_decision_closes_runner_wait_race_before_consuming_approval(
    link_client, tmp_path, monkeypatch
):
    import threading
    import openjarvis.engine.codex_sdk as codex_sdk
    import openjarvis.server.routes as server_routes
    import openjarvis.server.supervisor_routes as supervisor_routes
    import openjarvis.tasks.dev_capability as dev_capability
    from openjarvis.tasks.dev_capability_adapter import DevelopmentCapabilityMCPAdapter

    client, store, _agent = link_client
    device_id = "5" * 32
    owner_actor = "device:" + device_id
    objective = "Build a calculator project and run its tests"
    idempotency_key = "approve-plan-runner-race-0001"
    run = _make_running_development_task(store, owner_actor, idempotency_key, objective)
    task_id = run["task_id"]
    (tmp_path / "owner-workspace").mkdir()
    monkeypatch.setenv("JARVIS_DEV_WORKSPACE", str(tmp_path / "unrelated-workspace"))

    # create_approval moves the task row to WAITING_APPROVAL, but the model
    # call is still running and LinkTaskExecutionRunner has not yet reconciled
    # the Link run row from RUNNING to WAITING_APPROVAL.
    plan = {
        "plan_id": "race-proof-plan",
        "device_id": device_id,
        "user_id": owner_actor,
        "workspace_root": str(tmp_path / "owner-workspace"),
        "allowed_ops": ["run_tests"],
        "allowed_paths": ["tests"],
        "max_file_bytes": 1,
        "max_total_bytes": 1,
        "max_writes": 0,
        "max_test_runs": 1,
        "max_repairs": 0,
        "max_duration_s": 900,
        "ttl_s": 600,
    }
    operation = "mcp:jarvis_dev:approve_plan"
    target = "taskflow:plan:" + plan["plan_id"]
    arguments = {"plan": plan, "plan_digest": "d" * 64}
    approval_id, digest = store.create_approval(
        task_id,
        operation,
        target,
        arguments,
        "Run the existing tests once and wait for review.",
    )
    monkeypatch.setattr(
        dev_capability,
        "capability_db_path",
        lambda: str(tmp_path / "capabilities.sqlite3"),
    )
    prepared_roots = []
    monkeypatch.setattr(
        DevelopmentCapabilityMCPAdapter,
        "prepare_approved_plan_issuance",
        lambda self, _approval_id: prepared_roots.append(self.workspace_root),
    )
    scheduled = threading.Event()
    capability_ids = []

    async def fake_execute_test_plan(_store, *, task_id, capability_id):
        capability_ids.append((task_id, capability_id))
        scheduled.set()

    monkeypatch.setattr(
        codex_sdk,
        "_call_local_dev_mcp",
        lambda *_args, **_kwargs: {
            "content": [{"type": "text", "text": "The exact approved plan is active. Use capability_id=" + "a" * 32}],
            "isError": False,
        },
    )
    monkeypatch.setattr(supervisor_routes, "_execute_plan_approved_tests", fake_execute_test_plan)
    monkeypatch.setattr(
        server_routes,
        "_run_supervised_agent",
        lambda *_args, **_kwargs: pytest.fail("test-only plan should dispatch the fixed test operation directly"),
    )

    response = client.post(
        f"/v1/jarvis/approvals/{approval_id}/decision",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={
            "decision": "approve",
            "task_id": task_id,
            "expected_operation_digest": digest,
            "idempotency_key": "approve-plan-race-nonce-0001",
            "requester_device_id": device_id,
            "continuation_objective": objective,
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["status"] == "CONSUMED"
    assert prepared_roots == [str(tmp_path / "owner-workspace")]
    assert response.json()["execution_state"] == "RUNNING"
    assert "fixed test suite is running" in response.json()["result_summary"]
    assert scheduled.wait(2)
    assert capability_ids == [(task_id, "a" * 32)]
    assert store.approval(approval_id)["status"] == "CONSUMED"
    assert store.link_task_run(task_id)["status"] == "RUNNING"
    events = [event["event_type"] for event in store.events(task_id)]
    assert "link_task.waiting_approval" in events
    assert "link_task.approval_consumed" in events
    assert "approval.mac_mcp_dispatched" in events
    assert "development.test_execution_scheduled" in events


def test_link_task_submit_requires_and_binds_verified_requester_device(link_client):
    client, store, agent = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {
        "objective": "Read the current Mac status",
        "capability_scope": ["read_only"],
        "idempotency_key": "link-owner-binding-submit-01",
        "requester_device_id": "a" * 32,
    }
    created = client.post("/v1/jarvis/link/tasks", headers=headers, json=body)
    assert created.status_code == 200, created.json()
    task = store.get_task(created.json()["task_id"])
    assert json.loads(task["recovery_json"])["owner_actor"] == "device:" + "a" * 32

    missing = client.post(
        "/v1/jarvis/link/tasks", headers=headers,
        json={key: value for key, value in body.items() if key != "requester_device_id"},
    )
    assert missing.status_code == 422
    conflicting_replay = client.post(
        "/v1/jarvis/link/tasks", headers=headers,
        json={**body, "requester_device_id": "b" * 32},
    )
    assert conflicting_replay.status_code == 403
    assert agent.calls == [body["objective"]]

    remote = TestClient(client.app, base_url="http://127.0.0.1:8000", client=("192.168.1.7", 12345))
    assert remote.post(
        "/v1/jarvis/link/tasks",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json=body,
    ).status_code == 403


def test_link_runner_rejects_conflicting_idempotency_reuse(link_client):
    client, _, agent = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {"objective": "first objective", "capability_scope": ["read_only"], "idempotency_key": "link-run-conflict-0001", "requester_device_id": "a" * 32}
    assert client.post("/v1/jarvis/link/tasks", headers=headers, json=body).status_code == 200
    changed = {**body, "objective": "different objective"}
    assert client.post("/v1/jarvis/link/tasks", headers=headers, json=changed).status_code == 409
    assert len(agent.calls) == 1


def test_link_request_and_codex_prompt_keep_newlines_and_literal_markers(link_client):
    from types import SimpleNamespace
    from openjarvis.engine.codex_sdk import _serialize_messages

    client, _store, agent = link_client
    objective = "I\napprove\nOpen the Calculator app %n **approve**"
    response = client.post(
        "/v1/jarvis/link/tasks",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={
            "objective": objective,
            "capability_scope": ["read_only"],
            "idempotency_key": "multiline-link-request-0001",
            "requester_device_id": "a" * 32,
        },
    )
    assert response.status_code == 200
    assert agent.calls == [objective]
    assert response.json()["summary"] == "Safe summary: " + objective
    prompt = _serialize_messages([SimpleNamespace(role="user", content=objective)])
    assert prompt == "USER: " + objective


def test_fast_mac_status_is_deterministic_and_does_not_call_agent(link_client):
    client, _store, agent = link_client
    response = client.post(
        "/v1/jarvis/link/fast-command",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={"command": "mac.status", "requester_device_id": "a" * 32},
    )
    assert response.status_code == 200
    assert response.json() == {
        "command": "mac.status", "state": "COMPLETED", "online": True,
        "ai_available": True, "executed": True, "success": True, "summary": "Mac is online.",
    }
    assert agent.calls == []


@pytest.mark.parametrize(
    ("bundle_id", "display_name"),
    [("com.apple.calculator", "Calculator"), ("com.spotify.client", "Spotify")],
)
def test_trusted_bundle_fast_open_is_durable_and_bypasses_codex(link_client, monkeypatch, bundle_id, display_name):
    import types
    import openjarvis.server.supervisor_routes as routes

    client, store, agent = link_client
    # The MCP kill switch is scoped away from this typed, trusted fast path.
    monkeypatch.setenv("JARVIS_MCP_OPEN_APP_ENABLED", "0")
    monkeypatch.setattr(routes.sys, "platform", "darwin")
    calls = []

    def fake_open(argv, **kwargs):
        calls.append((argv, kwargs))
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(routes.subprocess, "run", fake_open)
    request_id = uuid.uuid4().hex
    body = {
        "command": "app.open",
        "requester_device_id": "a" * 32,
        "app": bundle_id,
        "idempotency_key": request_id,
    }
    headers = {"Authorization": "Bearer link-test-admin-key"}

    response = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    assert response.status_code == 200, response.json()
    assert response.json() == {
        "command": "app.open",
        "state": "COMPLETED",
        "executed": True,
        "success": True,
        "bundle_id": bundle_id,
        "summary": f"{display_name} opened on the Mac.",
        "idempotent_replay": False,
    }
    assert calls == [(
        ["/usr/bin/open", "-b", bundle_id],
        {"capture_output": True, "text": True, "timeout": 12, "check": False},
    )]
    assert agent.calls == []
    assert store.pending_approvals(20) == []

    replay = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    assert replay.status_code == 200
    assert replay.json()["state"] == "COMPLETED"
    assert replay.json()["idempotent_replay"] is True
    assert len(calls) == 1


def test_trusted_bundle_fast_open_failure_is_truthful_and_not_retried(link_client, monkeypatch):
    import types
    import openjarvis.server.supervisor_routes as routes

    client, store, agent = link_client
    monkeypatch.setattr(routes.sys, "platform", "darwin")
    calls = []
    monkeypatch.setattr(
        routes.subprocess,
        "run",
        lambda argv, **kwargs: calls.append((argv, kwargs)) or types.SimpleNamespace(returncode=1, stdout="", stderr=""),
    )
    body = {
        "command": "app.open", "requester_device_id": "a" * 32,
        "app": "com.spotify.client", "idempotency_key": uuid.uuid4().hex,
    }
    headers = {"Authorization": "Bearer link-test-admin-key"}

    first = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    second = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    assert first.status_code == second.status_code == 200
    assert first.json()["state"] == second.json()["state"] == "FAILED"
    assert first.json()["success"] is second.json()["success"] is False
    assert first.json()["executed"] is second.json()["executed"] is False
    assert second.json()["idempotent_replay"] is True
    assert len(calls) == 1
    assert agent.calls == []
    assert store.pending_approvals(20) == []


def test_fast_open_replay_after_stale_inflight_claim_is_indeterminate_not_reexecuted(link_client, monkeypatch):
    import openjarvis.server.supervisor_routes as routes

    client, store, agent = link_client
    monkeypatch.setattr(routes.sys, "platform", "darwin")
    calls = []
    monkeypatch.setattr(routes.subprocess, "run", lambda *args, **kwargs: calls.append(args))
    request_id = uuid.uuid4().hex
    store.claim_fast_command(
        request_id=request_id, requester="a" * 32,
        command="app.open", target="com.apple.calculator",
    )
    store._db.execute(
        "UPDATE fast_command_requests SET updated_at=? WHERE request_id=?",
        ("2000-01-01T00:00:00+00:00", request_id),
    )
    store._db.commit()
    response = client.post(
        "/v1/jarvis/link/fast-command",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={
            "command": "app.open", "requester_device_id": "a" * 32,
            "app": "com.apple.calculator", "idempotency_key": request_id,
        },
    )
    assert response.status_code == 200
    assert response.json()["state"] == "INDETERMINATE"
    assert response.json()["executed"] is False
    assert response.json()["success"] is False
    assert calls == []
    assert agent.calls == []


def test_fast_open_rejects_unknown_or_injected_bundle_and_idempotency_conflict(link_client, monkeypatch):
    import openjarvis.server.supervisor_routes as routes

    client, store, agent = link_client
    calls = []
    monkeypatch.setattr(routes.subprocess, "run", lambda *args, **kwargs: calls.append(args))
    headers = {"Authorization": "Bearer link-test-admin-key"}
    request_id = uuid.uuid4().hex
    base = {"command": "app.open", "requester_device_id": "a" * 32, "idempotency_key": request_id}

    unknown = client.post(
        "/v1/jarvis/link/fast-command", headers=headers,
        json={**base, "app": "com.attacker.app;touch /tmp/x"},
    )
    assert unknown.status_code == 422
    assert calls == []

    monkeypatch.setattr(routes.sys, "platform", "darwin")
    monkeypatch.setattr(
        routes.subprocess, "run",
        lambda argv, **kwargs: calls.append(argv) or __import__("types").SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    valid = {**base, "app": "com.apple.calculator"}
    assert client.post("/v1/jarvis/link/fast-command", headers=headers, json=valid).status_code == 200
    conflict = client.post(
        "/v1/jarvis/link/fast-command", headers=headers,
        json={**valid, "requester_device_id": "b" * 32},
    )
    assert conflict.status_code == 409
    assert len(calls) == 1
    assert agent.calls == []
    assert store.pending_approvals(20) == []


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("Now drawing from 'AC Power'\n -InternalBattery-0 (id=123) 83%; charging; 0:43 remaining present: true", (83, True)),
        ("Now drawing from 'Battery Power'\n -InternalBattery-0 (id=123) 65%; discharging; 2:18 remaining present: true", (65, False)),
        ("No battery information available.", (None, None)),
    ],
)
def test_pmset_battery_parser_reports_actual_fields(output, expected):
    from openjarvis.server.supervisor_routes import _parse_pmset_battery

    assert _parse_pmset_battery(output) == expected


def test_mac_battery_fast_command_uses_fixed_bounded_provider(link_client, monkeypatch):
    import types
    import openjarvis.server.supervisor_routes as routes

    client, store, agent = link_client
    monkeypatch.setattr(routes.sys, "platform", "darwin")
    calls = []

    def fake_pmset(argv, **kwargs):
        calls.append((argv, kwargs))
        return types.SimpleNamespace(
            returncode=0,
            stdout="Now drawing from 'AC Power'\n -InternalBattery-0 (id=123) 94%; charged; (no estimate) present: true",
            stderr="",
        )

    monkeypatch.setattr(routes.subprocess, "run", fake_pmset)
    response = client.post(
        "/v1/jarvis/link/fast-command",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={"command": "mac.battery", "requester_device_id": "a" * 32},
    )
    assert response.status_code == 200, response.json()
    assert response.json() == {
        "command": "mac.battery", "state": "COMPLETED", "executed": True, "success": True,
        "battery_percent": 94, "charging": False,
        "summary": "Mac battery is 94% and is not charging.",
    }
    assert calls == [(
        ["/usr/bin/pmset", "-g", "batt"],
        {"capture_output": True, "text": True, "timeout": 3, "check": False},
    )]
    assert agent.calls == []
    assert store.pending_approvals(20) == []


def test_mac_battery_failure_and_non_mac_do_not_fabricate_status(link_client, monkeypatch):
    import types
    import openjarvis.server.supervisor_routes as routes

    client, store, agent = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {"command": "mac.battery", "requester_device_id": "a" * 32}
    calls = []
    monkeypatch.setattr(routes.sys, "platform", "darwin")
    monkeypatch.setattr(
        routes.subprocess, "run",
        lambda argv, **kwargs: calls.append(argv) or types.SimpleNamespace(returncode=1, stdout="", stderr="private provider detail"),
    )
    failed = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    assert failed.status_code == 200
    assert failed.json()["state"] == "FAILED"
    assert failed.json()["success"] is False
    assert failed.json()["battery_percent"] is None
    assert "private provider detail" not in failed.text
    assert calls == [["/usr/bin/pmset", "-g", "batt"]]

    monkeypatch.setattr(routes.sys, "platform", "linux")
    calls.clear()
    desktop = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    assert desktop.status_code == 200
    assert desktop.json()["state"] == "FAILED"
    assert desktop.json()["success"] is False
    assert desktop.json()["battery_percent"] is None
    assert calls == []
    assert agent.calls == []
    assert store.pending_approvals(20) == []


def test_mac_battery_reports_desktop_without_fabricating_percentage(link_client, monkeypatch):
    import types
    import openjarvis.server.supervisor_routes as routes

    client, _, agent = link_client
    monkeypatch.setattr(routes.sys, "platform", "darwin")
    monkeypatch.setattr(
        routes.subprocess, "run",
        lambda argv, **kwargs: types.SimpleNamespace(returncode=0, stdout="No battery information available.", stderr=""),
    )
    response = client.post(
        "/v1/jarvis/link/fast-command",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={"command": "mac.battery", "requester_device_id": "a" * 32},
    )
    assert response.status_code == 200
    assert response.json()["state"] == "FAILED"
    assert response.json()["executed"] is True
    assert response.json()["success"] is False
    assert response.json()["battery_percent"] is None
    assert response.json()["charging"] is None
    assert "does not report an internal battery" in response.json()["summary"]
    assert agent.calls == []


def test_fast_task_status_is_owner_bound_and_does_not_call_agent(link_client):
    client, store, agent = link_client
    task = store.create_link_task(
        "Read task status", capability_scope=["read_only"],
        idempotency_key="fast-status-owner-check-0001", owner_actor="device:" + "a" * 32,
    )
    headers = {"Authorization": "Bearer link-test-admin-key"}
    allowed = client.post("/v1/jarvis/link/fast-command", headers=headers,
                          json={"command": "task.status", "requester_device_id": "a" * 32, "task_id": task["task_id"]})
    denied = client.post("/v1/jarvis/link/fast-command", headers=headers,
                         json={"command": "task.status", "requester_device_id": "b" * 32, "task_id": task["task_id"]})
    assert allowed.status_code == 200 and allowed.json()["state"] == "CREATED"
    assert denied.status_code == 403
    assert agent.calls == []


def test_fast_task_status_reports_approval_expiry_without_running_the_operation(link_client):
    client, store, agent = link_client
    task = store.create_link_task(
        "Open Calculator on the Mac", capability_scope=["assistant"],
        idempotency_key="fast-status-expiry-owner-0001", owner_actor="device:" + "a" * 32,
    )
    task_id = task["task_id"]
    store.start_link_task(
        task_id, objective_digest=task["objective_digest"], objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"], idempotency_key=task["idempotency_key"],
    )
    approval_id, _ = store.create_approval(
        task_id, "mcp:jarvis_mac:open_app", "Calculator", {"name": "Calculator"},
        "Exact app opening requires approval.", ttl_seconds=600,
    )
    store.mark_link_task_waiting_approval(task_id, approval_id)
    store.expire_approval(approval_id)

    response = client.post(
        "/v1/jarvis/link/fast-command",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={"command": "task.status", "requester_device_id": "a" * 32, "task_id": task_id},
    )
    assert response.status_code == 200
    assert response.json()["state"] == "EXPIRED"
    assert "expired" in response.json()["summary"].lower()
    # Expiry is terminal, but never consumes approval or executes Calculator.
    assert store.get_task(task_id)["state"] == "FAILED"
    assert store.get_task(task_id)["last_error"] == "approval_expired"
    assert store.link_task_run(task_id)["status"] == "FAILED"
    assert store.approval(approval_id)["status"] == "EXPIRED"
    assert agent.calls == []


def test_fast_calculator_creates_exact_approval_without_invoking_agent(link_client):
    client, store, agent = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {"command": "app.open", "requester_device_id": "c" * 32, "app": "Calculator", "idempotency_key": "d" * 32}
    response = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    assert response.status_code == 200, response.json()
    result = response.json()
    assert result["state"] == "WAITING_APPROVAL"
    assert result["approval"]["operation"] == "mcp:jarvis_mac:open_app"
    assert result["approval"]["target"] == "Calculator"
    assert result["approval"]["canonical_arguments_digest"]
    approvals = [row for row in store.pending_approvals(20) if row["task_id"] == result["task_id"]]
    assert len(approvals) == 1
    assert approvals[0]["status"] == "PENDING"
    replay = client.post("/v1/jarvis/link/fast-command", headers=headers, json=body)
    assert replay.status_code == 200
    assert replay.json()["task_id"] == result["task_id"]
    assert replay.json()["approval"]["approval_id"] == result["approval"]["approval_id"]
    assert agent.calls == []


def test_fast_command_rejects_unapproved_app_and_extra_fields(link_client):
    client, _store, agent = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    base = {"command": "app.open", "requester_device_id": "d" * 32, "idempotency_key": "f" * 32}
    assert client.post("/v1/jarvis/link/fast-command", headers=headers, json={**base, "app": "Terminal"}).status_code == 422
    assert client.post("/v1/jarvis/link/fast-command", headers=headers, json={**base, "app": "Calculator", "shell": "echo bad"}).status_code == 422
    assert agent.calls == []


def test_existing_link_task_header_requires_local_auth_digest_scope_and_idempotency(link_client):
    _, store, _ = link_client
    objective = "Run one exact Codex Link turn"
    idempotency_key = "link-host-idempotency-0001"
    created = store.create_link_task(objective, capability_scope=["read_only"], idempotency_key=idempotency_key)
    task_id = created["task_id"]
    digest = created["objective_digest"]
    headers = {
        "Authorization": "Bearer link-test-admin-key",
        "X-OpenJarvis-Task": task_id,
        "X-OpenJarvis-Objective-Digest": digest,
        "Idempotency-Key": idempotency_key,
    }
    assert _begin_supervised_request(_request(headers), objective) == task_id
    assert store.get_task(task_id)["state"] == "RUNNING"
    with pytest.raises(HTTPException) as replay:
        _begin_supervised_request(_request(headers), objective)
    assert replay.value.status_code == 409

    other = store.create_link_task("Different objective", capability_scope=["read_only"], idempotency_key="link-host-idempotency-0002")
    bad_headers = {**headers, "X-OpenJarvis-Task": other["task_id"], "X-OpenJarvis-Objective-Digest": "0" * 64}
    with pytest.raises(HTTPException) as mismatch:
        _begin_supervised_request(_request(bad_headers), "Different objective")
    assert mismatch.value.status_code == 409

    unauthenticated = {key: value for key, value in headers.items() if key != "Authorization"}
    with pytest.raises(HTTPException) as denied:
        _begin_supervised_request(_request(unauthenticated), objective)
    assert denied.value.status_code == 401


def test_link_engine_context_selects_basic_mcp_mode(monkeypatch):
    from openjarvis.engine.codex_sdk import _approval_handler, _desktop_mode_for_current_task

    assert _desktop_mode_for_current_task() == "control"
    with bind_task("f" * 32, source="jarvis_link", scope="read_only", allowed_capabilities=frozenset({"file:read", "agent:spawn"})):
        assert _desktop_mode_for_current_task() == "basic"
        handler = _approval_handler("basic")
        assert handler("item/commandExecution/requestApproval", {})["decision"] == "decline"
        assert handler("item/fileChange/requestApproval", {})["decision"] == "decline"
        assert handler("mcpServer/tool/call", {"server": "other", "tool": "get_disk_usage"})["isError"] is True


def test_development_codex_cwd_and_registered_mcp_are_workspace_scoped(tmp_path, monkeypatch):
    from pathlib import Path
    from openjarvis.engine import codex_sdk
    from openjarvis.engine.codex_sdk import _config_overrides, _working_directory_for_current_task
    from openjarvis.tasks.task_workspace import TaskWorkspace

    workspace = tmp_path / "taskflow"
    workspace.mkdir()
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        '[mcp_servers.untrusted]\ncommand="/usr/bin/true"\n'
        '[mcp_servers.jarvis_mac]\ncommand="/usr/bin/true"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(codex_sdk, "CODEX_HOME", codex_home)
    monkeypatch.setenv("JARVIS_DEV_WORKSPACE", str(workspace))
    with bind_task(
        "a" * 32,
        source="jarvis_link",
        scope="development",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["development"],
    ):
        analysis = Path(_working_directory_for_current_task())
        assert analysis == TaskWorkspace("a" * 32).ensure_agent_analysis_dir()
        assert analysis != workspace.resolve()
        assert list(analysis.iterdir()) == []
        overrides = _config_overrides("control")
        assert any("mcp_servers.jarvis_dev.command" in entry for entry in overrides)
        assert "mcp_servers.jarvis_dev.enabled=true" in overrides
        assert "mcp_servers.jarvis_mac.enabled=false" in overrides
        assert "mcp_servers.untrusted.enabled=false" in overrides
        assert 'mcp_servers.jarvis_mac.command="/usr/bin/false"' in overrides
        assert "mcp_servers.jarvis_mac.args=[]" in overrides
        assert "features.shell_tool=false" in overrides
        assert "features.unified_exec=false" in overrides
        assert 'mcp_servers.jarvis_dev.env.JARVIS_DEV_EXECUTION_MODE="vm"' in overrides
        assert "features.unified_exec_tty=false" in overrides

        monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", "/tmp/jarvis-worker.json")
        monkeypatch.setenv("JARVIS_SUPERVISOR_DB", "/tmp/jarvis-supervisor.db")
        overrides = _config_overrides("control")
        assert 'mcp_servers.jarvis_dev.env.JARVIS_DEV_WORKER_CONFIG="/tmp/jarvis-worker.json"' in overrides
        bound_database = str(supervisor.get_supervisor_store().db_path)
        assert f'mcp_servers.jarvis_dev.env.JARVIS_SUPERVISOR_DB={json.dumps(bound_database)}' in overrides

    with bind_task(
        "b" * 32,
        source="jarvis_link",
        scope="assistant",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["assistant"],
    ):
        assert Path(_working_directory_for_current_task()) == get_config_dir()
        assistant_overrides = _config_overrides("control")
        assert "features.shell_tool=false" in assistant_overrides
        assert "mcp_servers.jarvis_supervisor.enabled=true" in assistant_overrides
        assert "mcp_servers.untrusted.enabled=false" in assistant_overrides


def test_codex_mcp_callback_routes_only_bound_development_tools(link_client, monkeypatch):
    from openjarvis.engine.codex_sdk import _approval_handler

    _, store, _ = link_client
    owner = "device:" + "d" * 32
    run = store.create_link_task(
        "Create a bounded evaluation project",
        capability_scope=["development"],
        idempotency_key="codex-dev-mcp-callback-0001",
        owner_actor=owner,
    )
    task_id = run["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["development"],
        idempotency_key=run["idempotency_key"],
    )
    dispatched = []

    def fake_dev_call(tool, arguments, **authorization):
        dispatched.append((tool, dict(arguments), authorization))
        return {"content": [{"type": "text", "text": "isolated dev tool result"}], "isError": False}

    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_dev_mcp", fake_dev_call)
    handler = _approval_handler("control")
    with bind_task(
        task_id,
        source="jarvis_link",
        scope="development",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["development"],
    ):
        result = handler(
            "mcpServer/tool/call",
            {"server": "jarvis_dev", "tool": "list_project_files", "arguments": {"dir": "."}},
        )
        denied = handler(
            "mcpServer/tool/call",
            {"server": "jarvis_dev", "tool": "shell_exec", "arguments": {"command": "open -a TextEdit"}},
        )
    assert result["isError"] is False
    assert result["content"][0]["text"] == "isolated dev tool result"
    assert len(dispatched) == 1
    assert dispatched[0][0:2] == ("list_project_files", {"dir": "."})
    assert dispatched[0][2] == {
        "supervisor_task_id": task_id,
        "supervisor_task_source": "jarvis_link",
        "supervisor_task_scope": "development",
    }
    assert denied["isError"] is True
    assert len(dispatched) == 1


def test_link_executor_denies_code_execution_outside_read_only_scope(tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    link = store.create_link_task(
        "inspect read-only state",
        capability_scope=["read_only"],
        idempotency_key="link-tool-scope-test-001",
    )
    store.start_link_task(
        link["task_id"],
        objective_digest=link["objective_digest"],
        objective_text_digest=link["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=link["idempotency_key"],
    )
    shell = FakeShell()
    executor = ToolExecutor([shell], supervisor_store=store)
    with bind_task(
        link["task_id"],
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        result = executor.execute(ToolCall(id="link-shell", name="shell_exec", arguments=json.dumps({"command": "echo unsafe"})))
    assert not result.success
    assert result.metadata["error_code"] == "LINK_SCOPE_DENIED"
    assert shell.calls == []
    store.close()


def test_development_link_scope_cannot_fall_back_to_generic_shell_executor(tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    link = store.create_link_task(
        "create a bounded project",
        capability_scope=["development"],
        idempotency_key="link-development-executor-test-001",
    )
    store.start_link_task(
        link["task_id"],
        objective_digest=link["objective_digest"],
        objective_text_digest=link["objective_digest"],
        capability_scope=["development"],
        idempotency_key=link["idempotency_key"],
    )
    shell = FakeShell()
    executor = ToolExecutor([shell], supervisor_store=store)
    with bind_task(
        link["task_id"],
        source="jarvis_link",
        scope="development",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["development"],
    ):
        result = executor.execute(ToolCall(id="link-dev-shell", name="shell_exec", arguments=json.dumps({"command": "echo unsafe"})))
    assert not result.success
    assert result.metadata["error_code"] == "LINK_SCOPE_DENIED"
    assert "isolated VM worker" in result.content
    assert shell.calls == []
    store.close()


def _install_control_agent(client, monkeypatch):
    agent = FakeMacControlAgent()
    client.app.state.agent = agent
    return agent


@pytest.mark.parametrize("verified", [False, True])
def test_computer_child_approval_resume_requires_recorded_native_postcondition(
    link_client, monkeypatch, verified
):
    from openjarvis.security import authorization_policy as policy
    from openjarvis.security.mcp_supervisor_bridge import create_mcp_approval
    from openjarvis.tasks.computer_children import delegate_computer_work

    client, store, _ = link_client
    app = "org.thozha.editor"
    parent = store.create_link_task(
        f"Use computer-use in {app} to click the selected safe button",
        capability_scope=["assistant"], idempotency_key="native-child-resume-0001",
        owner_actor="device:" + "a" * 32,
    )
    store.start_link_task(
        parent["task_id"], objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"], capability_scope=["assistant"],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"], source="jarvis_link", scope="assistant",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["assistant"],
    ):
        child = delegate_computer_work(
            store, current_task_context(), app=app, query="Click the selected button"
        )["task_id"]
    run = store.link_task_run(child)
    store.start_link_task(
        child, objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"], capability_scope=["computer_child"],
        idempotency_key=run["idempotency_key"],
    )
    store.record_event(child, "mac.desktop.visual_observed", {"app": app, "success": True})
    monkeypatch.setattr(policy, "classify_mac_operation", lambda *args, **kwargs: policy.PolicyDecision("APPROVAL_REQUIRED", "fixture exact action"))
    approval_id, _, _, digest = create_mcp_approval(
        store, task_id=child, source="jarvis_link", scope="computer_child",
        tool="desktop_action", arguments={"app": app, "action": "click", "label": "Confirm"},
    )
    store.mark_link_task_waiting_approval(child, approval_id)

    def native_result(tool, arguments, mode, **authorization):
        assert mode == "computer_child"
        assert authorization["supervisor_task_id"] == child
        if verified:
            store.record_event(child, "mac.desktop.dispatch_completed", {
                "app": app, "success": True, "verified": True,
            })
        return {"content": [{"type": "text", "text": "Native operation returned."}]}

    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", native_result)
    response = client.post(
        f"/v1/jarvis/approvals/{approval_id}/decision",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={
            "decision": "approve", "task_id": child,
            "expected_operation_digest": digest, "requester_device_id": "a" * 32,
            "idempotency_key": "native-child-decision-0001",
        },
    )
    assert response.status_code == 200, response.json()
    assert response.json()["executed"] is True
    assert response.json()["success"] is verified
    assert store.get_task(child)["state"] == ("COMPLETED" if verified else "FAILED")
    assert store.link_task_run(child)["status"] == ("COMPLETED" if verified else "NEEDS_REVIEW")


def test_phone_assistant_scope_waits_for_exact_approval_then_continues(link_client, monkeypatch):
    client, store, _ = link_client
    agent = _install_control_agent(client, monkeypatch)
    dispatched = []

    def fake_mcp_call(tool, arguments, mode, **authorization):
        dispatched.append((tool, dict(arguments), mode, authorization))
        return {"content": [{"type": "text", "text": "Opened TextEdit."}], "isError": False}

    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", fake_mcp_call)
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {
        "objective": "Open TextEdit, then tell me it is open.",
        "capability_scope": ["assistant"],
        "idempotency_key": "phone-assistant-flow-0001",
        "requester_device_id": "a" * 32,
    }
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json=body)
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    assert accepted.json()["state"] == "WAITING_APPROVAL"
    assert agent.approval_result["isError"] is True
    assert dispatched == []
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    assert approval["operation"] == "mcp:jarvis_mac:open_app"
    assert approval["target"] == "TextEdit"
    store.mark_link_task_waiting_approval(task_id, approval["id"])
    assert approval["status"] == "PENDING"
    store.recover_after_restart()
    assert store.get_task(task_id)["state"] == "PAUSED"
    assert store.approval(approval["id"])["status"] == "PENDING"
    assert dispatched == []

    decision = {
        "decision": "approve",
        "task_id": task_id,
        "expected_operation_digest": approval["args_digest"],
        "requester_device_id": "a" * 32,
        "idempotency_key": "phone-approval-once-0001",
        "continuation_objective": body["objective"],
    }
    result = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision",
        headers=headers,
        json=decision,
    )
    assert result.status_code == 200
    assert result.json()["status"] == "CONSUMED"
    assert result.json()["executed"] is True
    assert result.json()["success"] is True
    assert result.json()["execution_state"] == "COMPLETED"
    assert result.json()["result_summary"] == "TextEdit opened after approval; the task is complete."
    assert result.json()["result_text"] == "TextEdit opened after approval; the task is complete."
    assert result.json()["task_state"] == "COMPLETED"
    assert len(dispatched) == 1
    assert dispatched[0][:3] == ("open_app", {"name": "TextEdit"}, "control")
    assert dispatched[0][3]["supervisor_approved"] is True
    assert dispatched[0][3]["supervisor_approval_id"] == approval["id"]
    assert dispatched[0][3]["supervisor_task_id"] == task_id
    assert dispatched[0][3]["supervisor_operation"] == approval["operation"]
    assert dispatched[0][3]["supervisor_target"] == approval["target"]
    assert dispatched[0][3]["supervisor_operation_digest"] == approval["args_digest"]
    assert agent.calls == [body["objective"], body["objective"]]
    assert store.approval(approval["id"])["status"] == "CONSUMED"
    assert store.get_task(task_id)["state"] == "COMPLETED"
    assert store.link_task_run(task_id)["result_summary"] == "TextEdit opened after approval; the task is complete."

    replay = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision",
        headers=headers,
        json=decision,
    )
    assert replay.status_code == 200
    assert replay.json()["status"] == "CONSUMED"
    assert replay.json()["execution_state"] == "COMPLETED"
    assert replay.json()["executed"] is True
    assert replay.json()["success"] is True
    assert len(dispatched) == 1
    assert len(agent.calls) == 2


def test_replayed_consumed_approval_without_terminal_execution_event_is_indeterminate(link_client, monkeypatch):
    client, store, agent = link_client
    control_agent = _install_control_agent(client, monkeypatch)
    dispatched = []
    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", lambda *args, **kwargs: dispatched.append(args))
    headers = {"Authorization": "Bearer link-test-admin-key"}
    objective = "Open TextEdit, then report the actual result."
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json={
        "objective": objective,
        "capability_scope": ["assistant"],
        "idempotency_key": "phone-approval-crash-window-01",
        "requester_device_id": "a" * 32,
    })
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    nonce = "phone-approval-crash-window-decision"

    # Simulate a process crash after the one-shot approval is consumed but
    # before the MCP call's durable terminal event is written.
    assert store.decide_approval(
        approval["id"], decision="approve", expected_digest=approval["args_digest"],
        task_id=task_id, actor="device:" + "a" * 32, nonce=nonce,
    )
    assert store.consume_approval(
        approval["id"], task_id=task_id, operation=approval["operation"],
        target=approval["target"], arguments=json.loads(approval["arguments_json"]),
    )
    assert store.approval(approval["id"])["status"] == "CONSUMED"

    replay = client.post(f"/v1/jarvis/approvals/{approval['id']}/decision", headers=headers, json={
        "decision": "approve", "task_id": task_id,
        "expected_operation_digest": approval["args_digest"],
        "requester_device_id": "a" * 32,
        "idempotency_key": nonce, "continuation_objective": objective,
    })
    assert replay.status_code == 200
    assert replay.json()["status"] == "CONSUMED"
    assert replay.json()["execution_state"] == "INDETERMINATE"
    assert replay.json()["executed"] is False
    assert replay.json()["success"] is False
    assert replay.json()["task_state"] == "RUNNING"
    assert dispatched == []
    assert len(control_agent.calls) == 1


def test_approval_replay_reports_persisted_mcp_failure_without_retry(link_client, monkeypatch):
    client, store, _ = link_client
    agent = _install_control_agent(client, monkeypatch)
    dispatched = []

    def fake_mcp_call(tool, arguments, mode, **authorization):
        dispatched.append((tool, dict(arguments), mode))
        return {"content": [{"type": "text", "text": "Activation failed."}], "isError": True}

    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", fake_mcp_call)
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {
        "objective": "Open TextEdit and tell me whether it opened.",
        "capability_scope": ["assistant"],
        "idempotency_key": "phone-approval-failure-0001",
        "requester_device_id": "a" * 32,
    }
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json=body)
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    decision = {
        "decision": "approve", "task_id": task_id,
        "expected_operation_digest": approval["args_digest"],
        "requester_device_id": "a" * 32,
        "idempotency_key": "phone-approval-failure-decision-0001",
        "continuation_objective": body["objective"],
    }
    first = client.post(f"/v1/jarvis/approvals/{approval['id']}/decision", headers=headers, json=decision)
    replay = client.post(f"/v1/jarvis/approvals/{approval['id']}/decision", headers=headers, json=decision)
    assert first.status_code == replay.status_code == 200
    assert first.json()["execution_state"] == replay.json()["execution_state"] == "FAILED"
    assert first.json()["success"] is replay.json()["success"] is False
    assert replay.json()["executed"] is False
    assert len(dispatched) == 1
    assert agent.calls == [body["objective"]]


def test_phone_assistant_reject_never_dispatches_or_continues(link_client, monkeypatch):
    client, store, _ = link_client
    agent = _install_control_agent(client, monkeypatch)
    dispatched = []
    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", lambda *args, **kwargs: dispatched.append(args))
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {
        "objective": "Open TextEdit only if I approve.",
        "capability_scope": ["assistant"],
        "idempotency_key": "phone-assistant-reject-0001",
        "requester_device_id": "a" * 32,
    }
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json=body)
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    rejected = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision",
        headers=headers,
        json={
            "decision": "reject",
            "task_id": task_id,
            "expected_operation_digest": approval["args_digest"],
            "requester_device_id": "a" * 32,
            "idempotency_key": "phone-approval-reject-0001",
            "continuation_objective": body["objective"],
        },
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "REJECTED"
    assert rejected.json()["executed"] is False
    assert store.approval(approval["id"])["status"] == "REJECTED"
    assert store.get_task(task_id)["state"] == "REJECTED"
    assert store.link_task_run(task_id)["status"] == "REJECTED"
    assert dispatched == []
    assert len(agent.calls) == 1


def test_disabled_mcp_open_app_blocks_approval_consumption_but_allows_reject(link_client, monkeypatch):
    client, store, _ = link_client
    monkeypatch.setenv("JARVIS_MCP_OPEN_APP_ENABLED", "0")
    device_id = "e" * 32
    objective = "Open an app only if the MCP launch gate permits it."
    run = store.create_link_task(
        objective,
        capability_scope=["assistant"],
        idempotency_key="disabled-mcp-open-app-approval-0001",
        owner_actor="device:" + device_id,
    )
    task_id = run["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=run["idempotency_key"],
    )
    arguments = {"name": "MCP Gate Probe"}
    approval_id, digest = store.create_approval(
        task_id, "mcp:jarvis_mac:open_app", "MCP Gate Probe", arguments, "isolated test",
    )
    store.mark_link_task_waiting_approval(task_id, approval_id)
    headers = {"Authorization": "Bearer link-test-admin-key"}

    blocked = client.post(
        f"/v1/jarvis/approvals/{approval_id}/decision",
        headers=headers,
        json={
            "decision": "approve", "task_id": task_id,
            "expected_operation_digest": digest,
            "requester_device_id": device_id,
            "idempotency_key": "disabled-mcp-open-app-approve-0001",
            "continuation_objective": objective,
        },
    )
    assert blocked.status_code == 409
    assert store.approval(approval_id)["status"] == "PENDING"
    assert store._db.execute(
        "SELECT 1 FROM mcp_approval_dispatches WHERE approval_id=?", (approval_id,),
    ).fetchone() is None

    rejected = client.post(
        f"/v1/jarvis/approvals/{approval_id}/decision",
        headers=headers,
        json={
            "decision": "reject", "task_id": task_id,
            "expected_operation_digest": digest,
            "requester_device_id": device_id,
            "idempotency_key": "disabled-mcp-open-app-reject-0001",
            "continuation_objective": objective,
        },
    )
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "REJECTED"
    assert store.approval(approval_id)["status"] == "REJECTED"
    assert store.link_task_run(task_id)["status"] == "REJECTED"
    assert store._db.execute(
        "SELECT 1 FROM mcp_approval_dispatches WHERE approval_id=?", (approval_id,),
    ).fetchone() is None


def test_link_approval_requires_matching_requester_device_before_decision(link_client, monkeypatch):
    client, store, _ = link_client
    agent = _install_control_agent(client, monkeypatch)
    dispatched = []
    monkeypatch.setattr(
        "openjarvis.engine.codex_sdk._call_local_mcp",
        lambda tool, arguments, mode, **kwargs: dispatched.append(tool) or {
            "content": [{"type": "text", "text": "Opened TextEdit."}], "isError": False,
        },
    )
    headers = {"Authorization": "Bearer link-test-admin-key"}
    objective = "Open TextEdit and report the outcome."
    task_body = {
        "objective": objective,
        "capability_scope": ["assistant"],
        "idempotency_key": "link-owner-binding-approval-01",
        "requester_device_id": "a" * 32,
    }
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json=task_body)
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    base = {
        "decision": "approve", "task_id": task_id,
        "expected_operation_digest": approval["args_digest"],
        "requester_device_id": "a" * 32,
        "idempotency_key": "link-owner-binding-decision-01",
        "continuation_objective": objective,
    }

    missing = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision", headers=headers,
        json={key: value for key, value in base.items() if key != "requester_device_id"},
    )
    wrong = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision", headers=headers,
        json={**base, "requester_device_id": "b" * 32},
    )
    assert missing.status_code == wrong.status_code == 403
    assert store.approval(approval["id"])["status"] == "PENDING"
    assert store.get_task(task_id)["state"] == "WAITING_APPROVAL"
    assert dispatched == []

    correct = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision", headers=headers,
        json={**base, "requester_device_id": "a" * 32},
    )
    assert correct.status_code == 200, correct.json()
    assert correct.json()["execution_state"] == "COMPLETED"
    assert correct.json()["success"] is True
    assert dispatched == ["open_app"]
    assert len(agent.calls) == 2


def test_expired_link_approval_returns_terminal_expired_without_execution(link_client, monkeypatch):
    client, store, _ = link_client
    _install_control_agent(client, monkeypatch)
    dispatched = []
    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", lambda *args, **kwargs: dispatched.append(args))
    headers = {"Authorization": "Bearer link-test-admin-key"}
    objective = "Open TextEdit if the approval is still valid."
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json={
        "objective": objective,
        "capability_scope": ["assistant"],
        "idempotency_key": "expired-link-approval-test-01",
        "requester_device_id": "a" * 32,
    })
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    store._db.execute(
        "UPDATE operation_approvals SET expires_at=? WHERE id=?",
        ("2000-01-01T00:00:00+00:00", approval["id"]),
    )
    store._db.commit()
    response = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision",
        headers=headers,
        json={
            "decision": "approve", "task_id": task_id,
            "expected_operation_digest": approval["args_digest"],
            "requester_device_id": "a" * 32,
            "idempotency_key": "expired-link-approval-decision-01",
            "continuation_objective": objective,
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "EXPIRED"
    assert response.json()["execution_state"] == "EXPIRED"
    assert response.json()["executed"] is False
    assert response.json()["success"] is False
    assert store.approval(approval["id"])["status"] == "EXPIRED"
    assert store.get_task(task_id)["state"] == "FAILED"
    assert store.get_task(task_id)["current_step"] == "approval_expired"
    assert store.link_task_run(task_id)["status"] == "FAILED"
    assert store.link_task_run(task_id)["last_error"] == "approval_expired"
    assert dispatched == []


def test_old_expired_link_approval_is_reconciled_to_terminal_on_status_read(link_client, monkeypatch):
    client, store, _ = link_client
    _install_control_agent(client, monkeypatch)
    headers = {"Authorization": "Bearer link-test-admin-key"}
    idempotency_key = "expired-link-status-reconcile-01"
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json={
        "objective": "Open TextEdit if approved.",
        "capability_scope": ["assistant"],
        "idempotency_key": idempotency_key,
        "requester_device_id": "a" * 32,
    })
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    # Model the previously persisted state: approval row expired, task/run still waiting.
    store._db.execute(
        "UPDATE operation_approvals SET status='EXPIRED',expires_at=? WHERE id=?",
        ("2000-01-01T00:00:00+00:00", approval["id"]),
    )
    store._db.commit()
    assert store.get_task(task_id)["state"] == "WAITING_APPROVAL"

    status = client.get(f"/v1/jarvis/link/tasks/{idempotency_key}", headers=headers)
    assert status.status_code == 200
    assert status.json()["state"] == "EXPIRED"
    assert "Approval expired" in status.json()["summary"]
    assert store.get_task(task_id)["current_step"] == "approval_expired"
    assert store.link_task_run(task_id)["status"] == "FAILED"
    assert store.pending_approvals(20) == []


def test_approved_operation_without_authorized_executor_fails_durably(link_client, monkeypatch):
    client, store, _ = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    link = store.create_link_task(
        "Run an unsupported Mac action",
        capability_scope=["assistant"],
        idempotency_key="unsupported-approved-operation-0001",
        owner_actor="device:" + "a" * 32,
    )
    store.start_link_task(
        link["task_id"], objective_digest=link["objective_digest"],
        objective_text_digest=link["objective_digest"], capability_scope=["assistant"],
        idempotency_key=link["idempotency_key"],
    )
    operation = "mcp:jarvis_mac:unknown_tool"
    arguments = {"name": "not-allowlisted"}
    approval_id, digest = store.create_approval(
        link["task_id"], operation, "unknown target", arguments, "Test only.",
    )
    store.mark_link_task_waiting_approval(link["task_id"], approval_id)
    store.decide_approval(
        approval_id, decision="approve", expected_digest=digest,
        task_id=link["task_id"], actor="device:" + "a" * 32, nonce="unsupported-tool-decision-01",
    )

    result = client.post(f"/v1/jarvis/approvals/{approval_id}/decision", headers=headers, json={
        "decision": "approve", "task_id": link["task_id"],
        "expected_operation_digest": digest, "requester_device_id": "a" * 32,
        "idempotency_key": "unsupported-tool-decision-01",
    })
    assert result.status_code == 200, result.json()
    assert result.json()["execution_state"] == "FAILED"
    assert result.json()["executed"] is False
    assert result.json()["success"] is False
    assert result.json()["error_code"] == "NO_AUTHORIZED_DISPATCHER"
    assert store.approval(approval_id)["status"] == "CONSUMED"
    assert store.get_task(link["task_id"])["state"] == "FAILED"
    assert store.link_task_run(link["task_id"])["status"] == "FAILED"
    replay = client.post(f"/v1/jarvis/approvals/{approval_id}/decision", headers=headers, json={
        "decision": "approve", "task_id": link["task_id"],
        "expected_operation_digest": digest, "requester_device_id": "a" * 32,
        "idempotency_key": "unsupported-tool-decision-01",
    })
    assert replay.status_code == 200
    assert replay.json()["execution_state"] == "FAILED"
    assert replay.json()["executed"] is False


def test_cancelled_safari_mcp_dispatch_remains_cancelled(link_client, monkeypatch):
    from openjarvis.security.mcp_supervisor_bridge import claim_consumed_mcp_approval

    client, store, _ = link_client
    device_id = "b" * 32
    owner = "device:" + device_id
    run = store.create_link_task(
        "Search YouTube for Avengers Doomsday trailer",
        capability_scope=["assistant"],
        idempotency_key="safari-mcp-cancel-after-dispatch-0001",
        owner_actor=owner,
    )
    task_id = run["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=run["idempotency_key"],
    )
    arguments = {"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"}
    operation = "mcp:jarvis_mac:safari_youtube_search"
    approval_id, digest = store.create_approval(
        task_id, operation, "com.apple.Safari", arguments, "Exact Safari search approval."
    )
    store.mark_link_task_waiting_approval(task_id, approval_id)

    def dispatch_then_cancel(_tool, _arguments, _mode, **kwargs):
        assert claim_consumed_mcp_approval(
            store,
            approval_id=approval_id,
            task_id=task_id,
            operation=operation,
            target="com.apple.Safari",
            arguments=arguments,
            expected_digest=digest,
        )
        store.cancel_link_task(task_id, actor=owner)
        return {"isError": True, "content": [{"type": "text", "text": "cancelled"}]}

    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", dispatch_then_cancel)
    response = client.post(
        f"/v1/jarvis/approvals/{approval_id}/decision",
        headers={"Authorization": "Bearer link-test-admin-key"},
        json={
            "decision": "approve",
            "task_id": task_id,
            "expected_operation_digest": digest,
            "requester_device_id": device_id,
            "idempotency_key": "safari-mcp-cancel-approve-0001",
        },
    )

    assert response.status_code == 200, response.json()
    assert response.json()["execution_state"] == "CANCELLED"
    assert store.get_task(task_id)["state"] == "CANCELLED"
    assert store.link_task_run(task_id)["status"] == "CANCELLED"
    assert any(
        event["event_type"] == "approval.mac_mcp_cancelled_after_dispatch"
        for event in store.events(task_id)
    )


def test_link_event_feed_exposes_terminal_approval_state_without_arguments(link_client):
    client, store, _ = link_client
    headers = {"Authorization": "Bearer link-test-admin-key"}
    device_id = "a" * 32
    objective = "Open TextEdit and report the result."
    run = store.create_link_task(
        objective, capability_scope=["assistant"],
        idempotency_key="approval-event-feed-test-0001", owner_actor="device:" + device_id,
    )
    task_id = run["task_id"]
    store.start_link_task(
        task_id, objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"], capability_scope=["assistant"],
        idempotency_key=run["idempotency_key"],
    )
    approval_id, _ = store.create_approval(
        task_id, "mcp:jarvis_mac:open_app", "TextEdit", {"name": "TextEdit"}, "Open the app.",
    )
    store.mark_link_task_waiting_approval(task_id, approval_id)
    store.record_event(task_id, "approval.execution_failed", {
        "approval_id": approval_id, "operation": "mcp:jarvis_mac:open_app",
        "error_code": "APPROVED_OPERATION_FAILED", "success": False,
        "private_arguments": {"name": "TextEdit"},
    })
    response = client.get(
        f"/v1/jarvis/link/tasks/{run['idempotency_key']}/events?after_seq=0",
        headers=headers,
    )
    assert response.status_code == 200
    event = next(row for row in response.json()["events"] if row["event_type"] == "approval.execution_failed")
    assert event["payload"] == {
        "approval_id": approval_id,
        "operation": "mcp:jarvis_mac:open_app",
        "error_code": "APPROVED_OPERATION_FAILED",
        "success": False,
    }


def test_phone_can_cancel_pending_approval_and_revoke_it(link_client, monkeypatch):
    client, store, _ = link_client
    agent = _install_control_agent(client, monkeypatch)
    dispatched = []
    monkeypatch.setattr("openjarvis.engine.codex_sdk._call_local_mcp", lambda *args, **kwargs: dispatched.append(args))
    headers = {"Authorization": "Bearer link-test-admin-key"}
    body = {
        "objective": "Open TextEdit, then report the result.",
        "capability_scope": ["assistant"],
        "idempotency_key": "phone-assistant-cancel-0001",
        "requester_device_id": "a" * 32,
    }
    accepted = client.post("/v1/jarvis/link/tasks", headers=headers, json=body)
    assert accepted.status_code == 202
    task_id = accepted.json()["task_id"]
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)

    cancelled = client.post(
        f"/v1/jarvis/link/tasks/{body['idempotency_key']}/cancel",
        headers=headers,
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["state"] == "CANCELLED"
    assert store.get_task(task_id)["state"] == "CANCELLED"
    assert store.link_task_run(task_id)["status"] == "CANCELLED"
    assert store.approval(approval["id"])["status"] == "EXPIRED"
    assert store.pending_approvals(20) == []
    assert dispatched == []

    # Even a correctly signed stale approval cannot make a cancelled task run.
    stale_decision = client.post(
        f"/v1/jarvis/approvals/{approval['id']}/decision",
        headers=headers,
        json={
            "decision": "approve",
            "task_id": task_id,
            "expected_operation_digest": approval["args_digest"],
            "requester_device_id": "a" * 32,
            "idempotency_key": "phone-cancelled-approval-replay-01",
        },
    )
    assert stale_decision.status_code == 409
    assert dispatched == []
    assert agent.calls == [body["objective"]]

    status = client.get(f"/v1/jarvis/link/tasks/{body['idempotency_key']}", headers=headers)
    assert status.status_code == 200
    assert status.json()["state"] == "CANCELLED"


def test_link_task_owner_is_bound_to_paired_device(link_client):
    client, store, _ = link_client
    token_a = "ojd_owner_test_device_a"
    token_b = "ojd_owner_test_device_b"
    device_a = "a" * 32
    device_b = "b" * 32
    now = "2099-01-01T00:00:00+00:00"
    for device_id, token in ((device_a, token_a), (device_b, token_b)):
        store._db.execute(
            "INSERT INTO paired_devices(id,public_key_b64,token_hash,created_at,expires_at,device_name) VALUES(?,?,?,?,?,?)",
            (device_id, "test-public-key", hashlib.sha256(token.encode()).hexdigest(), now, "2099-02-01T00:00:00+00:00", "test device"),
        )
    store._db.commit()
    body = {
        "objective": "A device-bound task",
        "capability_scope": ["read_only"],
        "idempotency_key": "device-owned-link-task-01",
        "requester_device_id": device_a,
    }
    created = client.post("/v1/jarvis/link/tasks", headers={"Authorization": f"Bearer {token_a}"}, json=body)
    assert created.status_code == 200
    task_id = created.json()["task_id"]
    assert store.get_task(task_id)["state"] == "COMPLETED"
    assert client.get(
        f"/v1/jarvis/link/tasks/{body['idempotency_key']}",
        headers={"Authorization": f"Bearer {token_b}"},
    ).status_code == 403
    assert client.post(
        f"/v1/jarvis/link/tasks/{body['idempotency_key']}/cancel",
        headers={"Authorization": f"Bearer {token_b}"},
    ).status_code == 403
    assert store.get_task(task_id)["state"] == "COMPLETED"


def test_cancel_after_mcp_dispatch_claim_stops_continuation_but_reports_possible_action(tmp_path):
    from openjarvis.security.mcp_supervisor_bridge import claim_consumed_mcp_approval

    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    run = store.create_link_task(
        "Open TextEdit, then summarize",
        capability_scope=["assistant"],
        idempotency_key="cancel-after-mcp-claim-0001",
        owner_actor="device:" + "c" * 32,
    )
    task_id = run["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=run["idempotency_key"],
    )
    arguments = {"name": "TextEdit"}
    operation = "mcp:jarvis_mac:open_app"
    target = "TextEdit"
    approval_id, digest = store.create_approval(task_id, operation, target, arguments, "test")
    store.mark_link_task_waiting_approval(task_id, approval_id)
    assert store.decide_approval(
        approval_id, decision="approve", expected_digest=digest, task_id=task_id,
        actor="device:" + "c" * 32, nonce="cancel-after-mcp-decision-01",
    )
    assert store.consume_approval(
        approval_id, task_id=task_id, operation=operation, target=target, arguments=arguments,
    )
    store.resume_link_task_after_approval(task_id, approval_id)
    assert claim_consumed_mcp_approval(
        store, approval_id=approval_id, task_id=task_id, operation=operation,
        target=target, arguments=arguments, expected_digest=digest,
    )

    cancelled = store.cancel_link_task(task_id, actor="device:" + "c" * 32)
    assert cancelled == {
        "state": "CANCELLED",
        "cancelled": True,
        "action_may_have_started": True,
        "child_task_ids": [],
    }
    assert store.link_task_run(task_id)["status"] == "CANCELLED"
    assert store.get_task(task_id)["state"] == "CANCELLED"
    assert not claim_consumed_mcp_approval(
        store, approval_id=approval_id, task_id=task_id, operation=operation,
        target=target, arguments=arguments, expected_digest=digest,
    )
    store.close()


def test_cancel_after_consumed_tool_approval_without_mcp_dispatch_reports_possible_action(tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    owner = "device:" + "c" * 32
    run = store.create_link_task(
        "Run one approved fixture tool",
        capability_scope=["assistant"],
        idempotency_key="cancel-after-tool-consume-0001",
        owner_actor=owner,
    )
    task_id = run["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=run["idempotency_key"],
    )
    arguments = {"fixture": "single-action"}
    operation = "fixture_tool"
    target = "fixture:one-shot"
    approval_id, digest = store.create_approval(task_id, operation, target, arguments, "fixture")
    store.mark_link_task_waiting_approval(task_id, approval_id)
    assert store.decide_approval(
        approval_id, decision="approve", expected_digest=digest, task_id=task_id,
        actor=owner, nonce="cancel-after-tool-approve-01",
    )
    assert store.consume_approval(
        approval_id, task_id=task_id, operation=operation, target=target, arguments=arguments,
    )
    cancelled = store.cancel_link_task(task_id, actor=owner)
    assert cancelled["cancelled"] is True
    assert cancelled["action_may_have_started"] is True
    store.close()


def test_local_mcp_child_approval_is_exact_and_claimed_once(tmp_path):
    from openjarvis.security.mcp_supervisor_bridge import claim_consumed_mcp_approval, create_mcp_approval

    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    task = store.create_link_task(
        "Open TextEdit then summarize its state",
        capability_scope=["assistant"],
        idempotency_key="mcp-child-approval-20261116-01",
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    arguments = {"name": "TextEdit"}
    approval_id, operation, target, digest = create_mcp_approval(
        store,
        task_id=task["task_id"],
        source="jarvis_link",
        scope="assistant",
        tool="open_app",
        arguments=arguments,
    )
    assert operation == "mcp:jarvis_mac:open_app"
    assert target == "TextEdit"
    assert store.approval(approval_id)["status"] == "PENDING"
    assert not claim_consumed_mcp_approval(
        store,
        approval_id=approval_id,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=arguments,
        expected_digest=digest,
    )

    assert store.decide_approval(
        approval_id,
        decision="approve",
        expected_digest=digest,
        task_id=task["task_id"],
        actor="test-phone",
        nonce="mcp-approval-decision-01",
    )
    assert store.consume_approval(
        approval_id,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=arguments,
    )
    assert claim_consumed_mcp_approval(
        store,
        approval_id=approval_id,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=arguments,
        expected_digest=digest,
    )
    assert not claim_consumed_mcp_approval(
        store,
        approval_id=approval_id,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=arguments,
        expected_digest=digest,
    )
    assert not claim_consumed_mcp_approval(
        store,
        approval_id=approval_id,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments={"name": "Calculator"},
        expected_digest=digest,
    )
    store.close()


def test_mcp_child_store_open_does_not_pause_the_live_supervisor(tmp_path):
    path = str(tmp_path / "supervisor.db")
    supervisor_store = SupervisorStore(path)
    task_id = supervisor_store.create_task("Keep the active service task running")
    supervisor_store.transition(task_id, "RUNNING")
    mcp_child_store = SupervisorStore(path, run_recovery=False)
    try:
        assert supervisor_store.get_task(task_id)["state"] == "RUNNING"
        assert mcp_child_store.get_task(task_id)["state"] == "RUNNING"
    finally:
        mcp_child_store.close()
        supervisor_store.close()


def test_real_mac_mcp_bridge_queues_then_claims_only_the_exact_approval(tmp_path, monkeypatch):
    import importlib.util
    import subprocess
    from pathlib import Path

    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_DESKTOP_MODE", "control")
    monkeypatch.setenv("JARVIS_MCP_OPEN_APP_ENABLED", "1")
    task_id = "f" * 32
    store = SupervisorStore()
    link = store.create_link_task(
        "Open TextEdit and report the result",
        capability_scope=["assistant"],
        idempotency_key="mcp-script-approval-20261116-01",
    )
    task_id = link["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=link["objective_digest"],
        objective_text_digest=link["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=link["idempotency_key"],
    )
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_ID", task_id)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link")
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SCOPE", "assistant")
    monkeypatch.setenv("JARVIS_SUPERVISOR_APPROVED_OPERATION", "0")
    spec = importlib.util.spec_from_file_location(
        "jarvis_test_mac_desktop_mcp",
        Path(__file__).resolve().parents[2] / "src" / "openjarvis" / "mac_desktop_mcp.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    arguments = {"name": "TextEdit"}
    pending = module.call_tool("open_app", arguments)
    assert pending["isError"] is True
    assert store.get_task(task_id)["state"] == "WAITING_APPROVAL"
    approval = next(item for item in store.pending_approvals(20) if item["task_id"] == task_id)
    assert approval["operation"] == "mcp:jarvis_mac:open_app"
    assert approval["target"] == "TextEdit"
    store.mark_link_task_waiting_approval(task_id, approval["id"])

    assert store.decide_approval(
        approval["id"], decision="approve", expected_digest=approval["args_digest"],
        task_id=task_id, actor="test-phone", nonce="mcp-script-approved-01",
    )
    assert store.consume_approval(
        approval["id"], task_id=task_id, operation=approval["operation"],
        target=approval["target"], arguments=arguments,
    )
    store.resume_link_task_after_approval(task_id, approval["id"])

    monkeypatch.setenv("JARVIS_SUPERVISOR_APPROVED_OPERATION", "1")
    monkeypatch.setenv("JARVIS_SUPERVISOR_APPROVAL_ID", approval["id"])
    monkeypatch.setenv("JARVIS_SUPERVISOR_OPERATION", approval["operation"])
    monkeypatch.setenv("JARVIS_SUPERVISOR_TARGET", approval["target"])
    monkeypatch.setenv("JARVIS_SUPERVISOR_OPERATION_DIGEST", approval["args_digest"])
    module._SUPERVISOR_APPROVAL_CONSUMED = True
    module._SUPERVISOR_APPROVAL_ID = approval["id"]
    module._SUPERVISOR_OPERATION = approval["operation"]
    module._SUPERVISOR_TARGET = approval["target"]
    module._SUPERVISOR_DIGEST = approval["args_digest"]
    executed = []
    monkeypatch.setattr(module, "run", lambda command, timeout=15: executed.append(list(command)) or subprocess.CompletedProcess(command, 0, "", ""))
    result = module.call_tool("open_app", arguments)
    assert result["isError"] is False
    assert executed == [["/usr/bin/open", "-a", "TextEdit"]]
    replay = module.call_tool("open_app", arguments)
    assert replay["isError"] is True
    assert len(executed) == 1
    boundary_events = [event for event in store.events(task_id) if event["event_type"].startswith("mac.open_app.")]
    stages = {event["event_type"] for event in boundary_events}
    assert {
        "mac.open_app.approval_requested",
        "mac.open_app.dispatch_claim",
        "mac.open_app.execution_attempt",
        "mac.open_app.execution_result",
    }.issubset(stages)
    claim_event = next(event for event in boundary_events if event["event_type"] == "mac.open_app.dispatch_claim")
    assert claim_event["payload"]["task_id"] == task_id
    assert claim_event["payload"]["approval_id"] == approval["id"]
    assert claim_event["payload"]["requested_application"] == "TextEdit"
    assert claim_event["payload"]["dispatch_claim_outcome"] == "claimed"
    assert claim_event["payload"]["execution_attempted"] is False
    attempt_event = next(event for event in boundary_events if event["event_type"] == "mac.open_app.execution_attempt")
    result_event = next(event for event in boundary_events if event["event_type"] == "mac.open_app.execution_result")
    assert attempt_event["payload"]["execution_attempted"] is True
    assert attempt_event["payload"]["process_context"]["pid"] > 0
    assert result_event["payload"]["result"] == "launch_command_accepted"
    assert result_event["payload"]["exit_code"] == 0
    assert not {"stdout", "stderr", "arguments"}.intersection(result_event["payload"])
    module._STORE.close()
    store.close()


@pytest.mark.parametrize("invalid_state", ["rejected", "expired", "unconsumed", "mismatched"])
def test_mac_mcp_open_app_never_calls_launch_handler_without_exact_consumed_approval(
    tmp_path, monkeypatch, invalid_state,
):
    import importlib.util
    import subprocess
    from pathlib import Path

    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_DESKTOP_MODE", "control")
    monkeypatch.setenv("JARVIS_MCP_OPEN_APP_ENABLED", "1")
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    owner = "device:" + "b" * 32
    run = store.create_link_task(
        "Open a test app only after approval",
        capability_scope=["assistant"],
        idempotency_key=f"mcp-invalid-{invalid_state}-0001",
        owner_actor=owner,
    )
    task_id = run["task_id"]
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=run["idempotency_key"],
    )
    arguments = {"name": "MCP Gate Probe"}
    operation = "mcp:jarvis_mac:open_app"
    approval_id, digest = store.create_approval(task_id, operation, "MCP Gate Probe", arguments, "isolated test")
    store.mark_link_task_waiting_approval(task_id, approval_id)
    call_arguments = arguments
    if invalid_state == "rejected":
        assert store.decide_approval(
            approval_id, decision="reject", expected_digest=digest, task_id=task_id,
            actor=owner, nonce=f"mcp-invalid-reject-{invalid_state}",
        )
        store.reject_link_task_after_approval(task_id, approval_id)
        assert store.get_task(task_id)["state"] == "REJECTED"
    elif invalid_state == "expired":
        store.expire_approval(approval_id, reason="isolated_test_expiry")
    elif invalid_state == "unconsumed":
        assert store.decide_approval(
            approval_id, decision="approve", expected_digest=digest, task_id=task_id,
            actor=owner, nonce=f"mcp-invalid-approve-{invalid_state}",
        )
    else:
        assert store.decide_approval(
            approval_id, decision="approve", expected_digest=digest, task_id=task_id,
            actor=owner, nonce=f"mcp-invalid-approve-{invalid_state}",
        )
        assert store.consume_approval(
            approval_id, task_id=task_id, operation=operation, target="MCP Gate Probe", arguments=arguments,
        )
        store.resume_link_task_after_approval(task_id, approval_id)
        call_arguments = {"name": "Different App"}

    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_ID", task_id)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link")
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SCOPE", "assistant")
    monkeypatch.setenv("JARVIS_SUPERVISOR_APPROVED_OPERATION", "1")
    monkeypatch.setenv("JARVIS_SUPERVISOR_APPROVAL_ID", approval_id)
    monkeypatch.setenv("JARVIS_SUPERVISOR_OPERATION", operation)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TARGET", "MCP Gate Probe")
    monkeypatch.setenv("JARVIS_SUPERVISOR_OPERATION_DIGEST", digest)
    spec = importlib.util.spec_from_file_location(
        f"jarvis_test_mac_mcp_{invalid_state}",
        Path(__file__).resolve().parents[2] / "src" / "openjarvis" / "mac_desktop_mcp.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    module._STORE = store
    module._SUPERVISOR_APPROVAL_CONSUMED = True
    module._SUPERVISOR_APPROVAL_ID = approval_id
    module._SUPERVISOR_TASK_ID = task_id
    module._SUPERVISOR_OPERATION = operation
    module._SUPERVISOR_TARGET = "MCP Gate Probe"
    module._SUPERVISOR_DIGEST = digest
    launches = []
    monkeypatch.setattr(
        module, "run",
        lambda command, timeout=15: launches.append(list(command)) or subprocess.CompletedProcess(command, 0, "", ""),
    )

    result = module.call_tool("open_app", call_arguments)
    assert result["isError"] is True
    assert launches == []
    assert store._db.execute(
        "SELECT 1 FROM mcp_approval_dispatches WHERE approval_id=?", (approval_id,),
    ).fetchone() is None
    boundary = [event for event in store.events(task_id) if event["event_type"] == "mac.open_app.dispatch_claim"]
    assert boundary
    assert boundary[-1]["payload"]["execution_attempted"] is False
    module._STORE = None
    store.close()


def test_mcp_open_app_is_default_off_and_does_not_change_trusted_fast_path(link_client, monkeypatch):
    import importlib.util
    import subprocess
    from pathlib import Path
    from openjarvis.engine.codex_sdk import _approval_handler, _call_local_mcp, _config_overrides

    _, store, _ = link_client
    monkeypatch.setenv("JARVIS_DESKTOP_MODE", "control")
    monkeypatch.delenv("JARVIS_MCP_OPEN_APP_ENABLED", raising=False)
    assert 'mcp_servers.jarvis_mac.env.JARVIS_MCP_OPEN_APP_ENABLED="0"' in _config_overrides("control")

    spec = importlib.util.spec_from_file_location(
        "jarvis_test_mac_mcp_disabled",
        Path(__file__).resolve().parents[2] / "src" / "openjarvis" / "mac_desktop_mcp.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    assert "open_app" not in {tool["name"] for tool in module.tool_list()}
    launches = []
    monkeypatch.setattr(module, "run", lambda command, timeout=15: launches.append(list(command) or []) or subprocess.CompletedProcess(command, 0, "", ""))
    assert module.call_tool("open_app", {"name": "MCP Gate Probe"})["isError"] is True
    assert launches == []

    task = store.create_link_task(
        "Open an app only through the configured MCP gate",
        capability_scope=["assistant"],
        idempotency_key="mcp-open-app-disabled-callback-0001",
        owner_actor="device:" + "c" * 32,
    )
    store.start_link_task(
        task["task_id"], objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"], capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    with bind_task(
        task["task_id"], source="jarvis_link", scope="assistant",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["assistant"],
    ):
        callback_result = _approval_handler("control")(
            "mcpServer/tool/call",
            {"server": "jarvis_mac", "tool": "open_app", "arguments": {"name": "MCP Gate Probe"}},
        )
    assert callback_result["isError"] is True
    assert not [approval for approval in store.pending_approvals(20) if approval["task_id"] == task["task_id"]]

    # Even a direct call through the parent local-MCP bridge must stop before
    # spawning the child while the kill switch is off.
    monkeypatch.setattr(
        "openjarvis.engine.codex_sdk.subprocess.Popen",
        lambda *args, **kwargs: pytest.fail("disabled open_app must not spawn the MCP child"),
    )
    blocked = _call_local_mcp("open_app", {"name": "MCP Gate Probe"}, "control", supervisor_approved=True)
    assert blocked["isError"] is True
