"""Real-store publication/restart tests; no model, worker or project execution."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from openjarvis.revenue import execution as module
from openjarvis.revenue.execution import RevenueExecution, revenue_task_ready
from openjarvis.revenue.store import RevenueStore
from openjarvis.server import routes
from openjarvis.server.link_task_runner import LinkTaskExecutionRunner
from openjarvis.tasks.dev_capability import CapabilityError
from openjarvis.tasks.supervisor import SupervisorStore, canonical_json
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
from tests.test_revenue_store import OWNER, job, key


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "private"))
    db_path = tmp_path / "supervisor.db"
    supervisor = SupervisorStore(str(db_path), run_recovery=False)
    store = RevenueStore(supervisor)
    created = job(store)
    source = tmp_path / "fixture-source"
    source.mkdir(mode=0o700)
    (source / "tests").mkdir(mode=0o700)
    (source / "calc.py").write_text("VALUE = 1\n")
    (source / "tests/test_calc.py").write_text("# Fixture data only; never executed.\n")
    monkeypatch.setattr(module, "execution_health", lambda _app: {
        "worker": {"status": "configured_unverified"},
        "execution": {"status": "configured_unverified"},
    })
    monkeypatch.setattr(routes, "_engine_key_for_model", lambda *_args: "codex_sdk")
    monkeypatch.setattr(module, "presets_for_owner", lambda owner: {"fixture": {
        "root": str(source), "paths": ["calc.py", "tests/test_calc.py"],
        "customer_id": created["customer_id"], "record_mode": "test",
    }})
    app = SimpleNamespace(state=SimpleNamespace(
        engine=object(), agent=object(), model="fixture",
        link_task_runner=SimpleNamespace(wake=lambda: None),
    ))
    context = SimpleNamespace(store=store, supervisor=supervisor, app=app,
                              db_path=db_path, created=created)
    yield context
    context.supervisor.close()


def start(context):
    return RevenueExecution(context.app, context.store, None).start(
        OWNER, key(), context.created["id"], preset_id="fixture",
        proposal_digest=context.created["proposal_digest"],
    )


def restart(context):
    context.supervisor.close()
    context.supervisor = SupervisorStore(str(context.db_path), run_recovery=True)
    context.store = RevenueStore(context.supervisor)


def run_queued(context, monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "_run_supervised_agent", lambda *args, **kwargs: calls.append(args[0]))
    rows = context.supervisor.queued_link_tasks()
    assert len(rows) == 1
    runner = LinkTaskExecutionRunner(app=context.app, store=context.supervisor,
                                     min_available_memory_mib=0)
    asyncio.run(runner._execute(rows[0]))
    return rows[0]["task_id"], calls


@pytest.mark.parametrize("crash_point", ["task_created", "workspace_registered"])
def test_interrupted_parent_publication_pauses_before_model_dispatch(setup, monkeypatch, crash_point):
    class Crash(BaseException):
        """Simulate process death, which application exception cleanup cannot catch."""

    if crash_point == "task_created":
        original = setup.supervisor.create_link_task

        def interrupt(*args, **kwargs):
            original(*args, **kwargs)
            raise Crash()

        monkeypatch.setattr(setup.supervisor, "create_link_task", interrupt)
    else:
        original = WorkspaceRegistry.register_for_task

        def interrupt(self, *args, **kwargs):
            original(self, *args, **kwargs)
            raise Crash()

        monkeypatch.setattr(WorkspaceRegistry, "register_for_task", interrupt)
    with pytest.raises(Crash):
        start(setup)
    restart(setup)
    queued = setup.supervisor.queued_link_tasks()
    assert len(queued) == 1
    task_id = queued[0]["task_id"]
    with pytest.raises(CapabilityError, match="REVENUE_ATTEMPT_UNBOUND"):
        module._attempt(setup.supervisor, task_id)
    actual, calls = run_queued(setup, monkeypatch)
    assert actual == task_id and calls == []
    assert setup.supervisor.get_task(task_id)["state"] == "PAUSED"
    run = setup.supervisor.link_task_run(task_id)
    assert run["status"] == "NEEDS_REVIEW" and run["objective_text"] is None
    assert setup.supervisor.queued_link_tasks() == []
    RevenueExecution(setup.app, setup.store, None).reconcile(OWNER)
    assert setup.store.get(OWNER, "job", setup.created["id"])["status"] == "needs_review"


def test_complete_publication_survives_restart_and_allows_one_test_callback(setup, monkeypatch):
    started = start(setup)
    restart(setup)
    assert revenue_task_ready(setup.supervisor, started["task_id"])
    task_id, calls = run_queued(setup, monkeypatch)
    assert calls == [task_id]
    assert setup.supervisor.get_task(task_id)["state"] == "RUNNING"
    # The callback is a fixture only: it has neither executed code nor claimed success.
    assert setup.store.get(OWNER, "job", setup.created["id"])["status"] == "running"


@pytest.mark.parametrize("mutation", ["copy_missing", "copy_foreign", "expired", "cleanup_pending"])
def test_retention_binding_fails_closed_before_model_dispatch(setup, monkeypatch, mutation):
    started = start(setup)
    with setup.supervisor._tx() as db:
        if mutation == "copy_missing":
            db.execute("DELETE FROM revenue_retention_copies")
        elif mutation == "copy_foreign":
            db.execute("UPDATE revenue_retention_copies SET owner_actor=?", ("device:" + "b" * 32,))
        elif mutation == "expired":
            db.execute("UPDATE revenue_job_retention SET source_expires_at=?", ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),))
        else:
            db.execute("UPDATE revenue_job_retention SET state='CLEANUP_PENDING'")
    assert not revenue_task_ready(setup.supervisor, started["task_id"])
    task_id, calls = run_queued(setup, monkeypatch)
    assert task_id == started["task_id"] and calls == []
    assert setup.supervisor.get_task(task_id)["state"] == "PAUSED"


@pytest.mark.parametrize("mutation", [
    "attempt_owner", "attempt_status", "job_task", "job_attempt", "job_input",
    "job_key", "run_owner", "snapshot_missing", "snapshot_bytes", "snapshot_manifest",
])
def test_stale_or_incomplete_business_binding_cannot_dispatch(setup, monkeypatch, mutation):
    started = start(setup)
    task_id = started["task_id"]
    with setup.supervisor._tx() as db:
        if mutation == "attempt_owner":
            db.execute("UPDATE revenue_attempts SET owner_actor=?", ("device:" + "b" * 32,))
        elif mutation == "attempt_status":
            db.execute("UPDATE revenue_attempts SET status='STAGING'")
        elif mutation == "run_owner":
            db.execute("UPDATE link_task_runs SET owner_actor=? WHERE task_id=?", ("device:" + "b" * 32, task_id))
        elif mutation == "snapshot_missing":
            db.execute("DELETE FROM workspace_task_snapshots WHERE task_id=?", (task_id,))
        elif mutation == "snapshot_bytes":
            db.execute("UPDATE workspace_task_snapshots SET snapshot_json='{}' WHERE task_id=?", (task_id,))
        elif mutation == "snapshot_manifest":
            db.execute("UPDATE workspace_task_snapshots SET manifest_json='{}' WHERE task_id=?", (task_id,))
        else:
            payload = json.loads(db.execute("SELECT payload_json FROM revenue_entities WHERE id=?", (started["id"],)).fetchone()[0])
            field = {"job_task": "task_id", "job_attempt": "attempt_id", "job_input": "input_revision", "job_key": "task_idempotency_key"}[mutation]
            payload[field] = "stale-fixture-binding"
            db.execute("UPDATE revenue_entities SET payload_json=? WHERE id=?", (canonical_json(payload), started["id"]))
    assert not revenue_task_ready(setup.supervisor, task_id)
    actual, calls = run_queued(setup, monkeypatch)
    assert actual == task_id and calls == []
    assert setup.supervisor.get_task(task_id)["state"] == "PAUSED"


@pytest.mark.parametrize("status", ["cancelled", "needs_review", "verified", "delivery_prepared"])
def test_business_stop_blocks_child_actions_but_preserves_readonly_binding(setup, status):
    started = start(setup)
    setup.store.checkpoint_job(OWNER, started["id"], status=status, fields={}, event="fixture")
    assert module._attempt(setup.supervisor, started["task_id"])["job_id"] == started["id"]
    grant = {"parent_task_id": started["task_id"], "role": "coding_child"}
    with pytest.raises(CapabilityError, match="REVENUE_JOB_INACTIVE"):
        module.before_revenue_write(setup.supervisor, grant)
    with pytest.raises(CapabilityError, match="REVENUE_JOB_INACTIVE"):
        module.before_revenue_test(setup.supervisor, grant, None)
    assert setup.supervisor._db.execute("SELECT tests,writes FROM revenue_execution_usage").fetchone()[:] == (0, 0)


def test_expired_deadline_blocks_dispatch_and_child_calls(setup):
    started = start(setup)
    setup.store.checkpoint_job(OWNER, started["id"], status="running", fields={
        "deadline_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
    }, event="fixture")
    assert not revenue_task_ready(setup.supervisor, started["task_id"])
    grant = {"parent_task_id": started["task_id"], "role": "coding_child"}
    for operation in (module.before_revenue_write, lambda db, item: module.before_revenue_test(db, item, None)):
        with pytest.raises(CapabilityError, match="REVENUE_DEADLINE_EXPIRED"):
            operation(setup.supervisor, grant)
    assert module._attempt(setup.supervisor, started["task_id"])["job_id"] == started["id"]


def test_reserved_prefix_without_revenue_schema_never_falls_back(tmp_path):
    supervisor = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    try:
        run = supervisor.create_link_task("Never execute fixture", capability_scope=["development"],
                                          idempotency_key="revenue-" + "a" * 32 + "-1", owner_actor=OWNER)
        with pytest.raises(CapabilityError, match="REVENUE_ATTEMPT_UNBOUND"):
            module._attempt(supervisor, run["task_id"])
        assert not revenue_task_ready(supervisor, run["task_id"], pause_unready=True)
        assert supervisor.get_task(run["task_id"])["state"] == "PAUSED"
        ordinary = supervisor.create_link_task("Ordinary fixture", capability_scope=["development"],
                                               idempotency_key=key(), owner_actor=OWNER)
        assert module._attempt(supervisor, ordinary["task_id"]) is None
        assert revenue_task_ready(supervisor, ordinary["task_id"])
    finally:
        supervisor.close()
