"""Tests for durable Supervisor-backed child task tools."""

from __future__ import annotations

import hashlib
import json

import pytest

import openjarvis.tasks.supervisor as supervisor
from openjarvis.tasks.supervisor import SupervisorStore, bind_task
from openjarvis.tools import agent_tools
from openjarvis.tools.agent_tools import AgentListTool, AgentSpawnTool


OWNER = "device:" + "a" * 32


def _active_parent(store: SupervisorStore) -> str:
    task = store.create_link_task(
        "Read-only parent request",
        capability_scope=["read_only"],
        idempotency_key="read-only-parent-task-test-0001",
        owner_actor=OWNER,
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=task["idempotency_key"],
    )
    return task["task_id"]


def _bind_canonical_store(monkeypatch, store: SupervisorStore) -> None:
    monkeypatch.setattr("openjarvis.tasks.supervisor._STORE_INSTANCE", store)


def test_spawn_creates_owner_bound_read_only_child_and_exact_audit(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    agent_tools._SPAWNED_AGENTS.clear()

    with bind_task(
        parent_id,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        result = AgentSpawnTool().execute(agent_type="link", query="Read the summary")

    assert result.success
    data = json.loads(result.content)
    assert data["status"] == "queued"
    assert data["state"] == "CREATED"
    child_id = data["task_id"]
    child = store.get_task(child_id)
    run = store.link_task_run(child_id)
    parent_metadata = json.loads(store.get_task(parent_id)["recovery_json"])
    child_metadata = json.loads(child["recovery_json"])
    assert run["parent_task_id"] == parent_id
    assert run["owner_actor"] == OWNER
    assert child["state"] == "CREATED"
    assert json.loads(child["capabilities_json"]) == []
    assert set(json.loads(store.get_task(parent_id)["capabilities_json"])) == {
        "agent:spawn",
        "file:read",
    }
    assert child_metadata["owner_actor"] == parent_metadata["owner_actor"] == OWNER
    assert child_metadata["scope"] == "child_read_only"
    assert "authorization_scope" not in child_metadata
    events = store.events(parent_id)
    audit = next(item for item in events if item["event_type"] == "agent.child_task.authorized")
    expected = hashlib.sha256(
        json.dumps(
            {
                "operation": "agent_spawn",
                "target": "supervisor-child-task",
                "arguments": {
                    "parent_task_id": parent_id,
                    "agent_type": "link",
                    "query_digest": hashlib.sha256(b"Read the summary").hexdigest(),
                },
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()
    assert audit["payload"]["operation_digest"] == expected
    assert agent_tools._SPAWNED_AGENTS == {}


def test_read_only_parent_can_list_only_its_durable_children(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    with bind_task(
        parent_id,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        created = AgentSpawnTool().execute(agent_type="link", query="Inspect data")
        listed = AgentListTool().execute()

    child_id = json.loads(created.content)["task_id"]
    children = json.loads(listed.content)
    assert listed.success
    assert [child["task_id"] for child in children] == [child_id]
    assert children[0]["task_state"] == "CREATED"
    assert "objective_text" not in children[0]


def test_research_child_is_limited_to_owner_named_public_github_sources(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    source_url = "https://github.com/example/project"
    parent = store.create_link_task(
        f"Research this public project {source_url} and explain its architecture.",
        capability_scope=["read_only"],
        idempotency_key="read-only-research-parent-0001",
        owner_actor=OWNER,
    )
    assert parent["scope"] == "read_only_research"
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=[parent["scope"]],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"],
        source="jarvis_link",
        scope="read_only_research",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only_research"],
    ):
        queued = AgentSpawnTool().execute(
            agent_type="research",
            query=f"Review the README for {source_url}",
        )
        denied = AgentSpawnTool().execute(
            agent_type="research",
            query="Also inspect https://github.com/unrelated/private-project",
        )

    assert queued.success
    assert not denied.success
    child_id = json.loads(queued.content)["task_id"]
    child = store.get_task(child_id)
    child_run = store.link_task_run(child_id)
    child_metadata = json.loads(child["recovery_json"])
    assert child_run["scope"] == '["research_child"]'
    assert child_run["owner_actor"] == OWNER
    assert json.loads(child["capabilities_json"]) == ["network:fetch"]
    assert child_metadata["authorization_scope"]["repository_research"]["projects"] == [
        source_url
    ]
    assert child_metadata["authorization_scope"]["repository_research"]["write_report"] is False
    claimed = store.start_link_task(
        child_id,
        objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["research_child"],
        idempotency_key=child_run["idempotency_key"],
    )
    assert claimed["status"] == "RUNNING"
    listed = store.child_link_tasks(parent["task_id"], owner_actor=OWNER)
    assert listed[0]["agent_identity"] == "Codex Research · public GitHub"
    ordinary_parent_id = _active_parent(store)
    with bind_task(
        ordinary_parent_id,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only"],
    ):
        denied_from_unscoped_parent = AgentSpawnTool().execute(
            agent_type="research", query=f"Read {source_url}"
        )
    assert not denied_from_unscoped_parent.success
    store.close()


def test_verification_child_is_bound_to_owner_named_public_sources(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    source_url = "https://github.com/example/project"
    parent = store.create_link_task(
        f"Research {source_url} and verify the key claims.",
        capability_scope=["read_only"],
        idempotency_key="read-only-verification-parent-0001",
        owner_actor=OWNER,
    )
    assert parent["scope"] == "read_only_research"
    store.start_link_task(
        parent["task_id"],
        objective_digest=parent["objective_digest"],
        objective_text_digest=parent["objective_digest"],
        capability_scope=["read_only_research"],
        idempotency_key=parent["idempotency_key"],
    )
    with bind_task(
        parent["task_id"],
        source="jarvis_link",
        scope="read_only_research",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["read_only_research"],
    ):
        queued = AgentSpawnTool().execute(
            agent_type="verification",
            query=f"Independently verify this claim about {source_url}",
        )
        denied = AgentSpawnTool().execute(
            agent_type="verification",
            query="Inspect https://github.com/unrelated/other and verify its claims",
        )

    assert queued.success
    assert not denied.success
    child_id = json.loads(queued.content)["task_id"]
    child = store.get_task(child_id)
    run = store.link_task_run(child_id)
    metadata = json.loads(child["recovery_json"])
    assert run["scope"] == '["verification_child"]'
    assert json.loads(child["capabilities_json"]) == ["network:fetch"]
    assert metadata["authorization_scope"]["repository_research"]["projects"] == [
        source_url
    ]
    listed = store.child_link_tasks(parent["task_id"], owner_actor=OWNER)
    assert listed[0]["agent_identity"] == "Codex Verification · public GitHub"
    store.close()


def test_terminal_child_state_emits_sanitized_persisted_parent_event(
    tmp_path, monkeypatch
):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    with bind_task(
        parent_id,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        queued = AgentSpawnTool().execute(
            agent_type="link", query="Review public project documentation"
        )
    child_id = json.loads(queued.content)["task_id"]
    run = store.link_task_run(child_id)
    store.start_link_task(
        child_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=run["idempotency_key"],
    )
    store.finish_link_task(
        child_id,
        result_text="A private child response must stay in its own record.",
    )
    store.transition(child_id, "VERIFYING")
    store.transition(child_id, "COMPLETED")
    child_digest = store.link_task_run(child_id)["result_digest"]

    event = next(
        item
        for item in store.events(parent_id)
        if item["event_type"] == "agent.child_task.updated"
        and item["payload"].get("state") == "COMPLETED"
    )
    assert event["payload"] == {
        "child_task_id": child_id,
        "state": "COMPLETED",
        "result_digest": child_digest,
    }
    assert "private child response" not in json.dumps(event["payload"])
    states = [item["payload"]["state"] for item in store.events(parent_id)
              if item["event_type"] == "agent.child_task.updated"]
    assert states == ["RUNNING", "VERIFYING", "COMPLETED"]


@pytest.mark.parametrize("tamper", ["owner", "parent", "capabilities"])
def test_child_lifecycle_projection_revalidates_persisted_relationship(tmp_path, monkeypatch, tamper):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    with bind_task(parent_id, source="jarvis_link", scope="read_only",
                   allowed_capabilities=frozenset({"file:read", "agent:spawn"})):
        child_id = json.loads(AgentSpawnTool().execute(agent_type="link", query="Read supplied context").content)["task_id"]
    child = store.get_task(child_id)
    metadata = json.loads(child["recovery_json"])
    with store._tx() as db:
        if tamper == "capabilities":
            db.execute("UPDATE tasks SET capabilities_json='[\"file:write\"]' WHERE id=?", (child_id,))
        else:
            metadata["owner_actor" if tamper == "owner" else "parent_task_id"] = "b" * 32
            db.execute("UPDATE tasks SET recovery_json=? WHERE id=?", (json.dumps(metadata), child_id))
    store.transition(child_id, "PLANNING", step="private task prompt")
    assert not [event for event in store.events(parent_id)
                if event["event_type"] == "agent.child_task.updated"]
    store.close()


def test_child_scope_is_not_a_public_task_creation_scope(tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    with pytest.raises(ValueError, match="requires a parent task"):
        store.create_link_task(
            "forged child",
            capability_scope=["child_read_only"],
            idempotency_key="forged-child-public-scope-001",
            owner_actor=OWNER,
        )


def test_child_fanout_is_bounded(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    with bind_task(
        parent_id,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        children = [
            AgentSpawnTool().execute(agent_type="link", query=f"Read item {index}")
            for index in range(3)
        ]
        denied = AgentSpawnTool().execute(agent_type="link", query="Read one more")
    assert all(result.success for result in children)
    assert not denied.success
    assert "fanout limit" in denied.content
    assert len(store.child_link_tasks(parent_id, owner_actor=OWNER)) == 3


def test_spawn_requires_owner_bound_read_only_task_context(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    with bind_task(parent_id, source="jarvis_link", scope="read_only", allowed_capabilities=frozenset({"file:read"})):
        denied = AgentSpawnTool().execute(agent_type="link", query="Read this")
    assert not denied.success
    assert store.child_link_tasks(parent_id, owner_actor=OWNER) == []


def test_child_scope_cannot_spawn_a_grandchild(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    parent_context = bind_task(
        parent_id,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    )
    with parent_context:
        child_result = AgentSpawnTool().execute(agent_type="link", query="Child one")
    child_id = json.loads(child_result.content)["task_id"]
    child_run = store.link_task_run(child_id)
    store.start_link_task(
        child_id,
        objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=child_run["idempotency_key"],
    )
    with bind_task(
        child_id,
        source="jarvis_link",
        scope="child_read_only",
        allowed_capabilities=frozenset(),
    ):
        denied = AgentSpawnTool().execute(agent_type="link", query="Grandchild")
    assert not denied.success
    assert "active owner-bound read-only Link task" in denied.content
    assert len(store.child_link_tasks(parent_id, owner_actor=OWNER)) == 1


def test_codex_supervisor_mcp_tools_list_call_and_list_use_persisted_parent(tmp_path, monkeypatch):
    from openjarvis.tasks import jarvis_supervisor_mcp as mcp

    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    parent_id = _active_parent(store)
    monkeypatch.setattr(mcp, "_STORE", store)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_ID", parent_id)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link")
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SCOPE", "read_only")

    inventory = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {item["name"] for item in inventory["result"]["tools"]}
    assert names == {"agent_spawn", "agent_list"}
    unsupported = mcp.handle({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "agent_spawn",
            "arguments": {"agent_type": "implementation", "query": "Edit code"},
        },
    })
    assert unsupported["result"]["isError"] is True
    refusal = unsupported["result"]["content"][0]["text"]
    assert "agent_type='link', 'research', or 'verification'" in refusal
    assert "Do not add workspace" in refusal
    assert "capability fields" in refusal
    spawned = mcp.handle({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {
            "name": "agent_spawn",
            "arguments": {"agent_type": "link", "query": "Read the MCP fixture"},
        },
    })
    assert spawned["result"]["isError"] is False
    child_id = json.loads(spawned["result"]["content"][0]["text"])["task_id"]
    listed = mcp.handle({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "agent_list", "arguments": {}},
    })
    rows = json.loads(listed["result"]["content"][0]["text"])
    assert len(rows) == 1
    assert rows[0]["task_id"] == child_id
    assert rows[0]["parent_task_id"] == parent_id
    assert rows[0]["status"] == rows[0]["task_state"] == "CREATED"
    assert rows[0]["scope"] == '["child_read_only"]'
    assert rows[0]["agent_identity"] == "Codex Analysis · task context"
    assert rows[0]["assigned_task_title"] == "Read MCP fixture"
    assert rows[0]["progress_summary"] == "Queued for an independent worker."
    assert rows[0]["latest_activity"] == "Child task progress updated."
    assert isinstance(rows[0]["latest_activity_at"], str)
    assert rows[0]["tool_activity_summary"] == (
        "No external tools were used; this child is read-only."
    )
    assert rows[0]["result_digest"] is None
    assert rows[0]["result_summary"] is None
    assert "objective_text" not in rows[0]
    assert rows[0]["result_summary"] is None
    assert rows[0]["result_digest"] is None

    child_run = store.link_task_run(child_id)
    store.start_link_task(
        child_id,
        objective_digest=child_run["objective_digest"],
        objective_text_digest=child_run["objective_digest"],
        capability_scope=["child_read_only"],
        idempotency_key=child_run["idempotency_key"],
    )
    store.transition(child_id, "VERIFYING")
    store.finish_link_task(
        child_id,
        result_text="token=childsecret /Users/private/child.txt completed",
    )
    store.transition(child_id, "COMPLETED", expected="VERIFYING")
    completed_listing = mcp.handle({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "agent_list", "arguments": {}},
    })
    completed = json.loads(completed_listing["result"]["content"][0]["text"])[0]
    assert completed["task_state"] == "COMPLETED"
    assert completed["result_digest"] == store.link_task_run(child_id)["result_digest"]
    assert "childsecret" not in completed["result_summary"]
    assert "/Users/" not in completed["result_summary"]
    assert "result_text" not in completed and "objective_text" not in completed
    assert len(completed["result_summary"]) <= 240


def test_same_query_child_idempotency_is_parent_bound(tmp_path, monkeypatch):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_a = _active_parent(store)
    parent_b_task = store.create_link_task(
        "Another read-only parent request",
        capability_scope=["read_only"],
        idempotency_key="read-only-parent-task-test-0002",
        owner_actor=OWNER,
    )
    store.start_link_task(
        parent_b_task["task_id"],
        objective_digest=parent_b_task["objective_digest"],
        objective_text_digest=parent_b_task["objective_digest"],
        capability_scope=["read_only"],
        idempotency_key=parent_b_task["idempotency_key"],
    )
    query = "Read the shared fixture"
    with bind_task(
        parent_a,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        first = AgentSpawnTool().execute(agent_type="link", query=query)
        replay = AgentSpawnTool().execute(agent_type="link", query=query)
    with bind_task(
        parent_b_task["task_id"],
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        other_parent = AgentSpawnTool().execute(agent_type="link", query=query)

    first_id = json.loads(first.content)["task_id"]
    assert first_id == json.loads(replay.content)["task_id"]
    other_id = json.loads(other_parent.content)["task_id"]
    assert other_id != first_id
    assert store.link_task_run(first_id)["parent_task_id"] == parent_a
    assert store.link_task_run(other_id)["parent_task_id"] == parent_b_task["task_id"]


def test_terminal_parent_cannot_list_children_in_tool_or_mcp(tmp_path, monkeypatch):
    from openjarvis.tasks import jarvis_supervisor_mcp as mcp

    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    _bind_canonical_store(monkeypatch, store)
    parent_id = _active_parent(store)
    monkeypatch.setattr(mcp, "_STORE", store)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_ID", parent_id)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link")
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SCOPE", "read_only")
    store.transition(parent_id, "VERIFYING")
    store.transition(parent_id, "COMPLETED", expected="VERIFYING")

    with bind_task(
        parent_id,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=frozenset({"file:read", "agent:spawn"}),
    ):
        local_listing = AgentListTool().execute()
    mcp_listing = mcp.handle({
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "agent_list", "arguments": {}},
    })
    assert not local_listing.success
    assert "owner-bound Link task" in local_listing.content
    assert mcp_listing["result"]["isError"] is True
    assert "no longer active" in mcp_listing["result"]["content"][0]["text"]
