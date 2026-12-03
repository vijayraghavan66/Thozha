"""Tests for the fail-closed inter-agent lifecycle tool entry points."""

from __future__ import annotations

from openjarvis.tasks.supervisor import SupervisorStore, bind_task
from openjarvis.tools import agent_tools
from openjarvis.tools.agent_tools import (
    AgentKillTool,
    AgentListTool,
    AgentSendTool,
    AgentSpawnTool,
)


def _parent(store: SupervisorStore) -> str:
    return store.create_task("parent task", metadata={"owner_actor": "owner:test"})


def test_spawn_without_supervisor_parent_fails_without_fabricating_running(monkeypatch, tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr("openjarvis.tasks.supervisor.get_supervisor_store", lambda: store)
    agent_tools._SPAWNED_AGENTS.clear()

    result = AgentSpawnTool().execute(agent_type="simple", query="do work", agent_id="child-1")

    assert not result.success
    assert "Supervisor parent task" in result.content
    assert agent_tools._SPAWNED_AGENTS == {}
    assert store.recent_tasks() == []


def test_spawn_with_parent_fails_closed_until_supervisor_child_runner_exists(monkeypatch, tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr("openjarvis.tasks.supervisor.get_supervisor_store", lambda: store)
    parent_id = _parent(store)
    before_events = store.events(parent_id)

    with bind_task(parent_id, source="test"):
        result = AgentSpawnTool().execute(agent_type="simple", query="do work")

    assert not result.success
    assert "no agent action was performed" in result.content
    assert agent_tools._SPAWNED_AGENTS == {}
    assert [task["id"] for task in store.recent_tasks()] == [parent_id]
    assert store.events(parent_id) == before_events


def test_supervisor_parent_resolution_is_the_durable_integration_seam(monkeypatch, tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr("openjarvis.tasks.supervisor.get_supervisor_store", lambda: store)
    parent_id = _parent(store)

    assert agent_tools._supervisor_parent_task() is None
    with bind_task(parent_id):
        resolved = agent_tools._supervisor_parent_task()

    assert resolved is not None
    resolved_store, task = resolved
    assert resolved_store is store
    assert task["id"] == parent_id
    assert task["state"] == "CREATED"


def test_send_list_and_kill_fail_without_claiming_delivery_or_cancellation():
    agent_tools._SPAWNED_AGENTS.clear()

    send = AgentSendTool().execute(agent_id="child-1", message="hello")
    listing = AgentListTool().execute()
    kill = AgentKillTool().execute(agent_id="child-1")

    assert not send.success and "no agent action was performed" in send.content
    assert not listing.success and "no agent action was performed" in listing.content
    assert not kill.success and "no agent action was performed" in kill.content
    assert agent_tools._SPAWNED_AGENTS == {}


def test_tool_contracts_keep_existing_capability_gates_and_kill_confirmation():
    assert "system:admin" in AgentSpawnTool().spec.required_capabilities
    assert "system:admin" in AgentSendTool().spec.required_capabilities
    assert "system:admin" in AgentListTool().spec.required_capabilities
    kill_spec = AgentKillTool().spec
    assert "system:admin" in kill_spec.required_capabilities
    assert kill_spec.requires_confirmation is True
