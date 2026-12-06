"""Computer delegation boundary tests, without live native input."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from openjarvis.tasks.computer_children import (
    computer_evidence,
    delegate_computer_work,
    validate_computer_child,
)
from openjarvis.tasks.supervisor import (
    LINK_SCOPE_CAPABILITIES,
    SupervisorStore,
    bind_task,
    current_task_context,
)

OWNER = "device:" + "d" * 32
APP = "org.thozha.editor"


def claim(store, task_id):
    run = store.link_task_run(task_id)
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=json.loads(run["scope"]),
        idempotency_key=run["idempotency_key"],
    )


@pytest.fixture
def world(tmp_path, monkeypatch):
    import openjarvis.tasks.supervisor as module

    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    monkeypatch.setattr(module, "_STORE_INSTANCE", store)
    parent = store.create_link_task(
        f"Use computer-use to inspect {APP} and org.thozha.viewer "
        "and click the selected safe target",
        capability_scope=["assistant"],
        idempotency_key="computer-parent-0001",
        owner_actor=OWNER,
    )["task_id"]
    claim(store, parent)
    yield store, parent
    store.close()


def delegate(world, query="Inspect the visible window", app=APP):
    store, parent = world
    with bind_task(
        parent,
        source="jarvis_link",
        scope="assistant",
        allowed_capabilities=LINK_SCOPE_CAPABILITIES["assistant"],
    ):
        return delegate_computer_work(
            store, current_task_context(), app=app, query=query
        )["task_id"]


def test_computer_child_inherits_one_app_without_file_or_descendant_authority(world):
    store, parent = world
    child = delegate(world)
    assert delegate(world) == child
    metadata = json.loads(store.get_task(child)["recovery_json"])
    assert metadata["authorization_scope"]["apps"] == [APP]
    assert json.loads(store.get_task(child)["capabilities_json"]) == ["tool:invoke"]
    assert metadata["owner_actor"] == OWNER
    assert metadata["parent_task_id"] == parent
    assert metadata["authorization_scope"]["computer_use_visual"] is True
    assert "authorized_filesystem" not in metadata["authorization_scope"]
    claim(store, child)
    assert validate_computer_child(store, child)["id"] == child
    with bind_task(
        child,
        source="jarvis_link",
        scope="computer_child",
        allowed_capabilities=LINK_SCOPE_CAPABILITIES["computer_child"],
    ):
        with pytest.raises(PermissionError):
            delegate_computer_work(
                store, current_task_context(), app=APP, query="Inspect"
            )
    with pytest.raises(PermissionError, match="one computer child"):
        delegate(world, app="org.thozha.viewer")


def test_unmentioned_app_and_read_only_parent_cannot_create_computer_child(world):
    with pytest.raises(PermissionError, match="not explicitly authorized"):
        delegate(world, app="org.thozha.secret")
    store, parent = world
    with bind_task(
        parent,
        source="jarvis_link",
        scope="read_only",
        allowed_capabilities=LINK_SCOPE_CAPABILITIES["read_only"],
    ):
        with pytest.raises(PermissionError):
            delegate_computer_work(
                store, current_task_context(), app=APP, query="Inspect"
            )
    assert store.child_link_tasks(parent, owner_actor=OWNER) == []


@pytest.mark.parametrize("change", ["owner", "parent", "apps", "capabilities"])
def test_computer_context_tampering_is_rejected_before_native_dispatch(world, change):
    store, _ = world
    child = delegate(world)
    claim(store, child)
    task = store.get_task(child)
    metadata = json.loads(task["recovery_json"])
    if change == "owner":
        metadata["owner_actor"] = "device:" + "e" * 32
    elif change == "parent":
        metadata["parent_task_id"] = "0" * 32
    elif change == "apps":
        metadata["authorization_scope"]["apps"].append("org.thozha.secret")
    with store._tx() as db:
        db.execute(
            "UPDATE tasks SET recovery_json=? WHERE id=?", (json.dumps(metadata), child)
        )
        if change == "capabilities":
            db.execute(
                "UPDATE tasks SET capabilities_json=? WHERE id=?",
                ('["tool:invoke","code:execute"]', child),
            )
    with pytest.raises(PermissionError):
        validate_computer_child(store, child)


def test_parent_cancellation_blocks_child_and_expires_exact_action_approval(
    world, monkeypatch
):
    from openjarvis.security import authorization_policy as policy
    from openjarvis.security.mcp_supervisor_bridge import create_mcp_approval

    store, parent = world
    child = delegate(world, query="Click the selected safe target")
    claim(store, child)
    monkeypatch.setattr(
        policy,
        "classify_mac_operation",
        lambda *args, **kwargs: policy.PolicyDecision(
            "APPROVAL_REQUIRED", "fixture exact action"
        ),
    )
    approval, _, _, _ = create_mcp_approval(
        store,
        task_id=child,
        source="jarvis_link",
        scope="computer_child",
        tool="desktop_action",
        arguments={
            "app": APP,
            "action": "click",
            "role": "AXButton",
            "label": "Confirm",
        },
    )
    assert store.approval(approval)["status"] == "PENDING"
    assert store.get_task(child)["state"] == "WAITING_APPROVAL"
    store.cancel_link_task(parent, actor=OWNER)
    assert store.approval(approval)["status"] == "EXPIRED"
    with pytest.raises(PermissionError):
        validate_computer_child(store, child)


def test_child_cannot_request_approval_for_launch_or_file_tools(world):
    from openjarvis.security.mcp_supervisor_bridge import create_mcp_approval

    store, _ = world
    child = delegate(world)
    claim(store, child)
    for tool in ("open_app", "finder_write_task_summary", "open_browser_workspace"):
        with pytest.raises(PermissionError, match="cannot request"):
            create_mcp_approval(
                store,
                task_id=child,
                source="jarvis_link",
                scope="computer_child",
                tool=tool,
                arguments={"app": APP},
            )
    assert store.pending_approvals() == []


def test_approval_cannot_expand_computer_child_to_a_second_parent_app(
    world, monkeypatch
):
    from openjarvis.security import authorization_policy as policy
    from openjarvis.security.mcp_supervisor_bridge import create_mcp_approval

    store, _ = world
    child = delegate(world)
    claim(store, child)
    monkeypatch.setattr(
        policy,
        "classify_mac_operation",
        lambda *args, **kwargs: policy.PolicyDecision(
            "APPROVAL_REQUIRED", "scope expansion"
        ),
    )
    with pytest.raises(PermissionError, match="inherited app"):
        create_mcp_approval(
            store,
            task_id=child,
            source="jarvis_link",
            scope="computer_child",
            tool="desktop_action",
            arguments={"app": "org.thozha.viewer", "action": "launch"},
        )
    assert store.pending_approvals() == []


def test_already_consumed_approval_cannot_expand_computer_child_app(world):
    from openjarvis.security.mcp_supervisor_bridge import claim_consumed_mcp_approval
    from openjarvis.tasks.supervisor import operation_target

    store, _ = world
    child = delegate(world)
    claim(store, child)
    operation = "mcp:jarvis_mac:desktop_action"
    args = {"app": "org.thozha.viewer", "action": "launch"}
    target = operation_target(operation, args)
    approval_id, digest = store.create_approval(
        child, operation, target, args, "fixture persisted exact approval"
    )
    assert store.decide_approval(
        approval_id,
        decision="approve",
        expected_digest=digest,
        task_id=child,
        actor=OWNER,
        nonce="computer-other-app-0001",
    )
    assert store.consume_approval(
        approval_id,
        task_id=child,
        operation=operation,
        target=target,
        arguments=args,
    )
    assert not claim_consumed_mcp_approval(
        store,
        approval_id=approval_id,
        task_id=child,
        operation=operation,
        target=target,
        arguments=args,
        expected_digest=digest,
    )


def test_parent_cancellation_discloses_claimed_computer_child_action(
    world, monkeypatch
):
    from openjarvis.security import authorization_policy as policy
    from openjarvis.security.mcp_supervisor_bridge import (
        claim_consumed_mcp_approval,
        create_mcp_approval,
    )

    store, parent = world
    child = delegate(world, query="Click the selected safe target")
    claim(store, child)
    monkeypatch.setattr(
        policy,
        "classify_mac_operation",
        lambda *args, **kwargs: policy.PolicyDecision(
            "APPROVAL_REQUIRED", "fixture exact action"
        ),
    )
    args = {"app": APP, "action": "click", "label": "Confirm"}
    approval_id, operation, target, digest = create_mcp_approval(
        store,
        task_id=child,
        source="jarvis_link",
        scope="computer_child",
        tool="desktop_action",
        arguments=args,
    )
    store.mark_link_task_waiting_approval(child, approval_id)
    assert store.decide_approval(
        approval_id,
        decision="approve",
        expected_digest=digest,
        task_id=child,
        actor=OWNER,
        nonce="computer-action-cancel-0001",
    )
    assert store.consume_approval(
        approval_id,
        task_id=child,
        operation=operation,
        target=target,
        arguments=args,
    )
    store.resume_link_task_after_approval(child, approval_id)
    assert claim_consumed_mcp_approval(
        store,
        approval_id=approval_id,
        task_id=child,
        operation=operation,
        target=target,
        arguments=args,
        expected_digest=digest,
    )
    result = store.cancel_link_task(parent, actor=OWNER)
    assert result["action_may_have_started"] is True
    for task_id in (parent, child):
        event = next(
            item
            for item in store.events(task_id)
            if item["event_type"] == "task.cancelled"
        )
        assert event["payload"]["action_may_have_started"] is True
    assert (
        store.cancel_link_task(parent, actor=OWNER)["action_may_have_started"] is True
    )


def test_actual_native_observation_and_verified_action_are_required(world):
    store, _ = world
    child = delegate(world, query="Click the selected safe target")
    claim(store, child)
    assert computer_evidence(store, child)["evidence_complete"] is False
    store.record_event(
        child, "mac.desktop.visual_observed", {"app": APP, "success": True}
    )
    assert computer_evidence(store, child)["evidence_complete"] is False
    store.record_event(
        child,
        "mac.desktop.dispatch_completed",
        {"app": "org.thozha.viewer", "success": True, "verified": True},
    )
    assert computer_evidence(store, child)["verified_actions"] == 0
    store.record_event(
        child,
        "mac.desktop.dispatch_completed",
        {"app": APP, "success": True, "verified": True},
    )
    assert computer_evidence(store, child)["evidence_complete"] is True
    store.record_event(
        child,
        "mac.desktop.computer_use_action_dispatched",
        {"app": APP, "verification_required": True},
    )
    assert computer_evidence(store, child)["evidence_complete"] is False


def test_native_prose_without_tool_evidence_cannot_complete_a_child(world, monkeypatch):
    from openjarvis.server import routes

    store, _ = world
    child = delegate(world, query="Click the selected safe target")
    claim(store, child)
    result = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="I clicked it; everything succeeded.")
            )
        ]
    )
    monkeypatch.setattr(routes, "_handle_agent", lambda *args, **kwargs: result)
    routes._run_supervised_agent(
        child, None, object(), "test-model", SimpleNamespace(messages=[])
    )
    assert store.get_task(child)["state"] == "FAILED"
    assert store.link_task_run(child)["status"] == "NEEDS_REVIEW"


def test_computer_parent_defers_and_synthesizes_actual_child_evidence(
    world, monkeypatch
):
    from openjarvis.server import routes

    store, parent = world
    child = delegate(world)
    result = SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content="Observation delegated."))
        ]
    )
    monkeypatch.setattr(routes, "_handle_agent", lambda *args, **kwargs: result)
    routes._run_supervised_agent(
        parent, None, object(), "test-model", SimpleNamespace(messages=[])
    )
    assert store.get_task(parent)["state"] == "VERIFYING"
    assert store.link_task_synthesis(parent)["state"] == "WAITING_CHILDREN"
    claim(store, child)
    store.record_event(
        child, "mac.desktop.visual_observed", {"app": APP, "success": True}
    )
    routes._run_supervised_agent(
        child, None, object(), "test-model", SimpleNamespace(messages=[])
    )
    assert store.get_task(child)["state"] == "COMPLETED"
    checkpoint = store.claim_link_task_synthesis(parent)
    assert checkpoint["children"][0]["task_id"] == child


def test_supervisor_mcp_advertises_only_parent_appropriate_tools(world, monkeypatch):
    from openjarvis.tasks import jarvis_supervisor_mcp as mcp

    store, parent = world
    monkeypatch.setattr(mcp, "_STORE", store)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_ID", parent)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link")
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SCOPE", "assistant")
    names = {
        tool["name"]
        for tool in mcp.handle({"method": "tools/list", "id": 1})["result"]["tools"]
    }
    assert names == {"delegate_computer_work", "agent_list"}
    assert (
        mcp.call_tool("agent_spawn", {"agent_type": "link", "query": "Inspect"})[
            "isError"
        ]
        is True
    )
