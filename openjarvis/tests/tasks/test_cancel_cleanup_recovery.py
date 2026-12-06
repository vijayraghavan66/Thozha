"""Cancellation crash boundaries using real stores and inert selected files.

No model, native helper, SSH worker, or selected project code is executed.
"""

from __future__ import annotations

import json
import uuid

import pytest

from openjarvis.tasks.supervisor import SupervisorStore
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

OWNER = "device:" + "a" * 32


def _create(store, *, scope="development", parent=None):
    arguments = {}
    if parent:
        arguments.update(parent_task_id=parent, authorization_digest="b" * 64)
    return store.create_link_task(
        "Review the selected task",
        capability_scope=[scope],
        idempotency_key="cancel-recovery-" + uuid.uuid4().hex,
        owner_actor=OWNER,
        **arguments,
    )["task_id"]


def _claim(store, task_id):
    run = store.link_task_run(task_id)
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=json.loads(run["scope"]),
        idempotency_key=run["idempotency_key"],
    )


def _stage(store, task_id, project):
    project.mkdir()
    (project / "calc.py").write_text("value = 1\n", encoding="utf-8")
    registry = WorkspaceRegistry(store)
    binding = registry.register_for_task(task_id, OWNER, str(project), ["calc.py"])
    registry.mark_staged(task_id, binding["workspace_id"])
    return registry


@pytest.mark.parametrize("scope", ["read_only", "assistant", "development"])
@pytest.mark.parametrize("claimed", [False, True])
def test_cancel_cleanup_intent_survives_crash_before_cleanup(tmp_path, scope, claimed):
    db_path = str(tmp_path / "supervisor.sqlite3")
    store = SupervisorStore(db_path, run_recovery=False)
    task = _create(store, scope=scope)
    registry = (
        _stage(store, task, tmp_path / "project")
        if scope == "development" else WorkspaceRegistry(store)
    )
    if claimed:
        _claim(store, task)
    try:
        assert store.cancel_link_task(task, actor=OWNER)["cancelled"]
        assert store.pending_model_process_cleanup_tasks() == [task]
        assert [row["task_id"] for row in registry.pending_cleanup_workspaces()] == (
            [task] if scope == "development" else []
        )
        assert not any(
            event["event_type"].endswith("cleanup_confirmed")
            or event["event_type"] == "workspace.guest_cleanup_completed"
            for event in store.events(task)
        )
    finally:
        # Simulate process loss immediately after the durable cancel: no call
        # to _post_cancel_link_task_cleanup has happened.
        store.close()

    recovered = SupervisorStore(db_path)
    try:
        assert recovered.get_task(task)["state"] == "CANCELLED"
        assert recovered.link_task_run(task)["status"] == "CANCELLED"
        assert recovered.queued_link_tasks() == []
        assert recovered.pending_model_process_cleanup_tasks() == [task]
        pending = WorkspaceRegistry(recovered).pending_cleanup_workspaces()
        assert [row["task_id"] for row in pending] == (
            [task] if scope == "development" else []
        )
        assert sum(
            event["event_type"] == "task.model_process_cleanup_pending"
            for event in recovered.events(task)
        ) == 1
    finally:
        recovered.close()


@pytest.mark.parametrize("child_claimed", [False, True])
def test_parent_cancel_persists_cleanup_for_each_active_child(tmp_path, child_claimed):
    db_path = str(tmp_path / "supervisor.sqlite3")
    store = SupervisorStore(db_path, run_recovery=False)
    parent = _create(store, scope="read_only")
    _claim(store, parent)
    child = _create(store, scope="child_read_only", parent=parent)
    if child_claimed:
        _claim(store, child)
    completed = _create(store, scope="child_read_only", parent=parent)
    _claim(store, completed)
    store.transition(completed, "VERIFYING")
    store.finish_link_task(completed, result_text="Finished context analysis")
    store.transition(completed, "COMPLETED")
    try:
        result = store.cancel_link_task(parent, actor=OWNER)
        assert result["child_task_ids"] == [child]
        assert set(store.pending_model_process_cleanup_tasks()) == {parent, child}
    finally:
        store.close()

    recovered = SupervisorStore(db_path)
    try:
        assert set(recovered.pending_model_process_cleanup_tasks()) == {parent, child}
        assert recovered.get_task(child)["state"] == "CANCELLED"
        assert recovered.get_task(completed)["state"] == "COMPLETED"
        assert recovered.queued_link_tasks() == []
    finally:
        recovered.close()


def test_cancel_cleanup_and_approval_revocation_commit_atomically(
    tmp_path, monkeypatch
):
    store = SupervisorStore(str(tmp_path / "supervisor.sqlite3"), run_recovery=False)
    task = _create(store)
    registry = _stage(store, task, tmp_path / "project")
    _claim(store, task)
    monkeypatch.setattr(store, "schedule_approval_notification", lambda _approval: None)
    approval, _ = store.create_approval(
        task, "fixture.operation", "fixture", {}, "Exact fixture approval"
    )
    original_event = store._event

    def fail_after_cleanup_insert(db, task_id, event_type, payload):
        original_event(db, task_id, event_type, payload)
        if event_type == "workspace.guest_cleanup_pending":
            raise RuntimeError("synthetic crash before cancellation commit")

    monkeypatch.setattr(store, "_event", fail_after_cleanup_insert)
    try:
        with pytest.raises(RuntimeError, match="before cancellation commit"):
            store.cancel_link_task(task, actor=OWNER)
        assert store.get_task(task)["state"] == "WAITING_APPROVAL"
        assert store.link_task_run(task)["status"] == "RUNNING"
        assert store.approval(approval)["status"] == "PENDING"
        assert store.pending_model_process_cleanup_tasks() == []
        assert registry.pending_cleanup_workspaces() == []
        assert registry.is_staged(task, OWNER)
        assert not any(
            event["event_type"] == "task.cancelled" for event in store.events(task)
        )
    finally:
        store.close()


@pytest.mark.parametrize("model_confirmed", [False, True])
def test_restart_backfills_legacy_cancel_gap_without_replaying_work(
    tmp_path, model_confirmed
):
    db_path = str(tmp_path / "supervisor.sqlite3")
    store = SupervisorStore(db_path, run_recovery=False)
    task = _create(store)
    _stage(store, task, tmp_path / "project")
    _claim(store, task)
    store.cancel_link_task(task, actor=OWNER)
    if model_confirmed:
        store.record_model_process_cleanup(task, confirmed=True)
    with store._tx() as db:
        if not model_confirmed:
            db.execute("DELETE FROM task_process_cleanup WHERE task_id=?", (task,))
        # This is the durable state left by cancellation in the old version
        # when the service stopped before recording guest cleanup intent.
        db.execute(
            "UPDATE workspace_task_snapshots SET state='STAGED' WHERE task_id=?",
            (task,),
        )
    store.close()

    recovered = SupervisorStore(db_path)
    try:
        assert recovered.get_task(task)["state"] == "CANCELLED"
        assert recovered.queued_link_tasks() == []
        assert recovered.pending_model_process_cleanup_tasks() == (
            [] if model_confirmed else [task]
        )
        assert [
            row["task_id"]
            for row in WorkspaceRegistry(recovered).pending_cleanup_workspaces()
        ] == [task]
    finally:
        recovered.close()


def test_repeat_cancel_and_restart_preserve_confirmed_cleanup(tmp_path):
    db_path = str(tmp_path / "supervisor.sqlite3")
    store = SupervisorStore(db_path, run_recovery=False)
    task = _create(store)
    registry = _stage(store, task, tmp_path / "project")
    _claim(store, task)
    store.cancel_link_task(task, actor=OWNER)
    store.record_model_process_cleanup(task, confirmed=True)
    registry.mark_cancelled(task, cleanup_succeeded=True)
    events_before = len(store.events(task))
    try:
        assert store.cancel_link_task(task, actor=OWNER)["cancelled"]
        assert store.pending_model_process_cleanup_tasks() == []
        assert registry.pending_cleanup_workspaces() == []
        assert len(store.events(task)) == events_before
    finally:
        store.close()

    recovered = SupervisorStore(db_path)
    try:
        assert recovered.pending_model_process_cleanup_tasks() == []
        assert WorkspaceRegistry(recovered).pending_cleanup_workspaces() == []
        assert len(recovered.events(task)) == events_before
    finally:
        recovered.close()


def test_foreign_owner_cannot_queue_cleanup_for_another_task(tmp_path):
    store = SupervisorStore(str(tmp_path / "supervisor.sqlite3"), run_recovery=False)
    task = _create(store)
    registry = _stage(store, task, tmp_path / "project")
    _claim(store, task)
    try:
        with pytest.raises(PermissionError, match="another paired device"):
            store.cancel_link_task(task, actor="device:" + "c" * 32)
        assert store.get_task(task)["state"] == "RUNNING"
        assert store.pending_model_process_cleanup_tasks() == []
        assert registry.pending_cleanup_workspaces() == []
    finally:
        store.close()
