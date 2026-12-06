"""Durable SSH identity binding with real stores and transport doubles.

No key in these fixtures authenticates anywhere, and no project code is run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from tests.worker_profile_fixture import (
    make_worker_profile,
    replace_worker_fixture_bytes,
)

from openjarvis.security.private_files import write_private_bytes
from openjarvis.tasks.dev_capability import CapabilityError
from openjarvis.tasks.remote_dev_worker import (
    RemoteMcpWorkerClient,
    RemoteWorkspace,
    source_manifest_sha256,
    worker_profile_fingerprint,
)
from openjarvis.tasks.supervisor import SupervisorStore
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

OWNER = "device:" + "8" * 32


@pytest.fixture
def bound(tmp_path):
    path, config = make_worker_profile(tmp_path / "worker-fixture")
    store = SupervisorStore(str(tmp_path / "supervisor.sqlite3"), run_recovery=False)
    task = store.create_link_task(
        "Review the selected source",
        capability_scope=["development"],
        idempotency_key="worker-profile-binding-0001",
        owner_actor=OWNER,
    )["task_id"]
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("value = 1\n", encoding="utf-8")
    registry = WorkspaceRegistry(store)
    binding = registry.register_for_task(task, OWNER, str(project), ["main.py"])
    digest = worker_profile_fingerprint(config)
    registry.bind_worker_profile(task, OWNER, digest)
    yield SimpleNamespace(
        path=path, config=config, digest=digest, store=store, task=task,
        registry=registry, workspace_id=binding["workspace_id"],
    )
    store.close()


def _guard(world):
    return lambda fingerprint, cleanup: world.registry.validate_worker_profile(
        world.task, OWNER, fingerprint, for_cleanup=cleanup
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("host", "replacement.example.invalid"),
        ("port", 2203),
        ("ssh_user", "another_admin"),
        ("worker_path", "/usr/local/libexec/another-worker.py"),
        ("guest_workspace_root", "/workspace/another"),
        ("architecture", "aarch64"),
        ("worker_user", "another_worker"),
        ("expected_marker_sha256", "a" * 64),
        ("host_only_sentinel_path", "/root/another-canary"),
    ],
)
def test_fingerprint_binds_each_execution_setting(bound, field, value):
    changed = replace(bound.config, **{field: value})
    fingerprint = worker_profile_fingerprint(changed)
    assert fingerprint != bound.digest
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        bound.registry.validate_worker_profile(bound.task, OWNER, fingerprint)


def test_fingerprint_normalizes_dns_case_but_binds_host_paths(bound, tmp_path):
    assert worker_profile_fingerprint(
        replace(bound.config, host=bound.config.host.upper())
    ) == bound.digest
    assert worker_profile_fingerprint(
        replace(bound.config, workspace_root=tmp_path / "another-project")
    ) != bound.digest
    for field in ("identity_file", "known_hosts_file"):
        previous = getattr(bound.config, field)
        copied = previous.with_name(previous.name + "-copy")
        write_private_bytes(copied, previous.read_bytes())
        assert worker_profile_fingerprint(
            replace(bound.config, **{field: copied})
        ) != bound.digest


@pytest.mark.parametrize("field", ["identity_file", "known_hosts_file"])
def test_changed_key_or_host_pins_stop_every_remote_call_before_transport(bound, field):
    replace_worker_fixture_bytes(
        getattr(bound.config, field), b"rotated fixture identity\n"
    )
    client = RemoteMcpWorkerClient(
        bound.config, task_id=bound.task, profile_guard=_guard(bound),
        runner=lambda *args, **kwargs: pytest.fail("changed identity reached SSH"),
    )
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        client.call_tool("read_project_file", {"path": "main.py"})
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        client.call_tool("write_project_file", {"path": "main.py", "content": "x"})
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        client.call_tool("run_project_tests", {"command": "unittest-tests"})
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        client.cancel_task()
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        client.cleanup_task_workspace()


def test_transport_completion_is_rejected_if_pins_change_during_operation(bound):
    calls = []

    def transport(*args, **kwargs):
        calls.append(True)
        replace_worker_fixture_bytes(
            bound.config.known_hosts_file, b"changed during fixture call\n"
        )
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "id": 2, "result": {"structuredContent": {"text": "fixture"}}
            }),
        )

    client = RemoteMcpWorkerClient(
        bound.config, task_id=bound.task, profile_guard=_guard(bound), runner=transport
    )
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        client.call_tool("read_project_file", {"path": "main.py"})
    assert calls == [True]


def test_verifier_snapshot_setup_preserves_the_durable_worker_guard(bound):
    content = b"value = 1\n"
    manifest = {"main.py": hashlib.sha256(content).hexdigest()}
    validations = []

    def guard(fingerprint, cleanup):
        _guard(bound)(fingerprint, cleanup)
        validations.append((fingerprint, cleanup))

    def transport(argv, **kwargs):
        request = json.loads(kwargs["input"].splitlines()[-1])
        assert request["params"]["name"] == "write_project_file"
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({
                "id": 2,
                "result": {"structuredContent": {
                    "path": "main.py", "sha256": manifest["main.py"],
                    "bytes": len(content),
                }},
            }),
        )

    client = RemoteMcpWorkerClient(
        bound.config, task_id=bound.task, profile_guard=guard, runner=transport,
        read_only=True, source_digest=source_manifest_sha256(manifest),
        source_paths=["main.py"],
    )
    receipt = RemoteWorkspace(bound.config.workspace_root, client).stage_snapshot(
        {"main.py": content}, manifest
    )
    assert receipt["files"] == 1
    assert validations == [(bound.digest, False), (bound.digest, False)]


def test_binding_is_immutable_and_persists_only_aggregate_digest(bound):
    bound.registry.mark_staged(bound.task, bound.workspace_id)
    bound.registry.bind_worker_profile(bound.task, OWNER, bound.digest)
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        bound.registry.bind_worker_profile(bound.task, OWNER, "f" * 64)
    events = [
        row["payload"] for row in bound.store.events(bound.task)
        if row["event_type"] == "workspace.worker_profile_bound"
    ]
    assert events == [{"binding_version": 1, "worker_profile_sha256": bound.digest}]
    rows = bound.store._db.execute(
        "SELECT worker_binding_version,worker_profile_sha256 "
        "FROM workspace_task_snapshots WHERE task_id=?", (bound.task,),
    ).fetchall()
    persisted = json.dumps([dict(row) for row in rows] + events)
    for value in (
        str(bound.config.identity_file),
        str(bound.config.known_hosts_file),
        bound.config.identity_file.read_text(),
        bound.config.known_hosts_file.read_text(),
        hashlib.sha256(bound.config.identity_file.read_bytes()).hexdigest(),
    ):
        assert value not in persisted
    reopened = SupervisorStore(bound.store.db_path, run_recovery=False)
    try:
        assert WorkspaceRegistry(reopened).bound_worker_profile(
            bound.task, OWNER
        ) == bound.digest
    finally:
        reopened.close()


@pytest.mark.parametrize("staged", [False, True])
def test_schema_migration_never_adopts_current_profile_for_legacy_snapshot(
    bound, staged
):
    if staged:
        bound.registry.mark_staged(bound.task, bound.workspace_id)
    original_snapshot = bound.registry.snapshot_for_task(bound.task, OWNER)
    original_task = bound.store.get_task(bound.task)
    # Reconstruct the old durable schema, including the interrupted staging case.
    with bound.store._tx() as db:
        db.execute(
            "ALTER TABLE workspace_task_snapshots DROP COLUMN worker_profile_sha256"
        )
        db.execute(
            "ALTER TABLE workspace_task_snapshots DROP COLUMN worker_binding_version"
        )
        db.execute(
            "DELETE FROM task_events WHERE task_id=? "
            "AND event_type='workspace.worker_profile_bound'", (bound.task,),
        )
    registry = WorkspaceRegistry(bound.store)
    assert registry.snapshot_for_task(bound.task, OWNER) == original_snapshot
    assert bound.store.get_task(bound.task) == original_task
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_UNBOUND"):
        registry.bind_worker_profile(bound.task, OWNER, bound.digest)
    bound.store.cancel_link_task(bound.task, actor=OWNER)
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_UNBOUND"):
        registry.validate_worker_profile(
            bound.task, OWNER, bound.digest, for_cleanup=True
        )
    row = bound.store._db.execute(
        "SELECT worker_binding_version,worker_profile_sha256,state "
        "FROM workspace_task_snapshots WHERE task_id=?", (bound.task,),
    ).fetchone()
    assert dict(row) == {
        "worker_binding_version": 0,
        "worker_profile_sha256": None,
        "state": "CLEANUP_PENDING",
    }


def test_foreign_owner_and_cancelled_task_cannot_establish_worker_binding(bound):
    with pytest.raises(CapabilityError, match="WORKSPACE_NOT_AUTHORIZED"):
        bound.registry.bind_worker_profile(
            bound.task, "device:" + "f" * 32, bound.digest
        )
    bound.store.cancel_link_task(bound.task, actor=OWNER)
    with pytest.raises(CapabilityError, match="TASK_INACTIVE"):
        bound.registry.bind_worker_profile(bound.task, OWNER, bound.digest)
    with pytest.raises(CapabilityError, match="TASK_INACTIVE"):
        bound.registry.validate_worker_profile(bound.task, OWNER, bound.digest)
    bound.registry.validate_worker_profile(
        bound.task, OWNER, bound.digest, for_cleanup=True
    )


def test_parent_mcp_binds_snapshot_before_constructing_remote_client(
    bound, monkeypatch
):
    from openjarvis.tasks import jarvis_dev_mcp, remote_dev_worker

    with bound.store._tx() as db:
        db.execute(
            "UPDATE workspace_task_snapshots SET worker_profile_sha256=NULL "
            "WHERE task_id=?", (bound.task,),
        )
    monkeypatch.setenv("JARVIS_DEV_EXECUTION_MODE", "vm")
    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(bound.path))
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_ID", bound.task)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SCOPE", "development")
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link")
    monkeypatch.setattr(jarvis_dev_mcp, "_STORE", bound.store)
    observed = []

    class Client:
        def __init__(self, config, *, task_id, trace_id, profile_guard):
            assert bound.registry.bound_worker_profile(task_id, OWNER) == bound.digest
            profile_guard(worker_profile_fingerprint(config), False)
            observed.append(task_id)

    monkeypatch.setattr(remote_dev_worker, "RemoteMcpWorkerClient", Client)
    jarvis_dev_mcp._workspace()
    assert observed == [bound.task]


@pytest.mark.parametrize("mutation", ["endpoint", "guest_root", "pins", "identity"])
def test_cleanup_recovery_refuses_changed_profile_then_accepts_restored_profile(
    bound, monkeypatch, mutation
):
    from openjarvis.engine import codex_sdk
    from openjarvis.server.link_task_runner import LinkTaskExecutionRunner
    from openjarvis.server.supervisor_routes import _post_cancel_link_task_cleanup
    from openjarvis.tasks import remote_dev_worker

    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(bound.path))
    monkeypatch.setattr(
        codex_sdk, "cancel_active_codex_task",
        lambda _task: {"active": False, "confirmed": True},
    )
    bound.registry.mark_staged(bound.task, bound.workspace_id)
    cancelled = bound.store.cancel_link_task(bound.task, actor=OWNER)
    original = {
        path: path.read_bytes()
        for path in (
            bound.path, bound.config.identity_file, bound.config.known_hosts_file
        )
    }
    if mutation in {"endpoint", "guest_root"}:
        values = json.loads(original[bound.path])
        if mutation == "endpoint":
            values["host"] = "another.example.invalid"
        else:
            values["guest_workspace_root"] = "/workspace/another"
        replace_worker_fixture_bytes(
            bound.path, json.dumps(values).encode()
        )
    else:
        changed = (
            bound.config.known_hosts_file if mutation == "pins"
            else bound.config.identity_file
        )
        replace_worker_fixture_bytes(changed, b"replacement fixture identity\n")
    calls = []

    class Client:
        def __init__(self, config, *, task_id, profile_guard):
            assert worker_profile_fingerprint(config) == bound.digest
            self.config, self.task_id, self.guard = config, task_id, profile_guard
            calls.append(("constructed", task_id))

        def cancel_task(self):
            self.guard(worker_profile_fingerprint(self.config), True)
            calls.append(("cancelled", self.task_id))

    monkeypatch.setattr(remote_dev_worker, "RemoteMcpWorkerClient", Client)
    response = _post_cancel_link_task_cleanup(
        bound.store, bound.task, OWNER, cancelled
    )
    assert response["cleanup_pending"] is True
    assert response["guest_workspace_cleanup_pending"] == [bound.task]
    assert calls == []
    runner = LinkTaskExecutionRunner(app=SimpleNamespace(), store=bound.store)
    asyncio.run(runner._recover_pending_guest_cleanup())
    assert calls == []
    assert bound.registry.pending_cleanup_workspaces()[0]["task_id"] == bound.task
    for path, data in original.items():
        replace_worker_fixture_bytes(path, data)
    asyncio.run(runner._recover_pending_guest_cleanup())
    assert calls == [("constructed", bound.task), ("cancelled", bound.task)]
    assert bound.registry.pending_cleanup_workspaces() == []


def test_cleanup_does_not_confirm_when_identity_changes_during_remote_cleanup(
    bound, monkeypatch
):
    from openjarvis.engine import codex_sdk
    from openjarvis.server.supervisor_routes import _post_cancel_link_task_cleanup
    from openjarvis.tasks import remote_dev_worker

    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(bound.path))
    monkeypatch.setattr(
        codex_sdk, "cancel_active_codex_task",
        lambda _task: {"active": False, "confirmed": True},
    )
    result = bound.store.cancel_link_task(bound.task, actor=OWNER)
    calls = []

    def transport(argv, **kwargs):
        calls.append(argv[-1])
        if "systemctl" in argv[-1]:
            return SimpleNamespace(returncode=3)
        assert " rm " in argv[-1]
        replace_worker_fixture_bytes(
            bound.config.identity_file, b"rotated during cleanup\n"
        )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(remote_dev_worker.subprocess, "run", transport)
    outcome = _post_cancel_link_task_cleanup(bound.store, bound.task, OWNER, result)
    assert outcome["cleanup_pending"] is True
    assert outcome["guest_workspace_cleanup_pending"] == [bound.task]
    assert len(calls) == 2
    assert any(
        event["event_type"] == "workspace.guest_cleanup_pending"
        and event["payload"].get("error_type") == "CapabilityError"
        for event in bound.store.events(bound.task)
    )
    assert not any(
        event["event_type"] == "workspace.guest_cleanup_completed"
        for event in bound.store.events(bound.task)
    )


def test_legacy_unbound_cleanup_never_contacts_current_worker(bound, monkeypatch):
    from openjarvis.engine import codex_sdk
    from openjarvis.server.link_task_runner import LinkTaskExecutionRunner
    from openjarvis.server.supervisor_routes import _post_cancel_link_task_cleanup
    from openjarvis.tasks import remote_dev_worker

    bound.registry.mark_staged(bound.task, bound.workspace_id)
    with bound.store._tx() as db:
        db.execute(
            "UPDATE workspace_task_snapshots SET worker_binding_version=0,"
            "worker_profile_sha256=NULL WHERE task_id=?", (bound.task,),
        )
    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(bound.path))
    monkeypatch.setattr(
        codex_sdk, "cancel_active_codex_task",
        lambda _task: {"active": False, "confirmed": True},
    )
    monkeypatch.setattr(
        remote_dev_worker, "RemoteMcpWorkerClient",
        lambda *args, **kwargs: pytest.fail("unknown worker must not be adopted"),
    )
    result = bound.store.cancel_link_task(bound.task, actor=OWNER)
    outcome = _post_cancel_link_task_cleanup(bound.store, bound.task, OWNER, result)
    assert outcome["guest_workspace_cleanup_pending"] == [bound.task]
    runner = LinkTaskExecutionRunner(app=SimpleNamespace(), store=bound.store)
    asyncio.run(runner._recover_pending_guest_cleanup())
    assert bound.registry.pending_cleanup_workspaces()[0]["task_id"] == bound.task


@pytest.mark.parametrize("cleanup_path", ["cancel", "restart"])
def test_new_unbound_snapshot_cleanup_finishes_locally_without_worker_config(
    bound, monkeypatch, cleanup_path
):
    from openjarvis.engine import codex_sdk
    from openjarvis.server.link_task_runner import LinkTaskExecutionRunner
    from openjarvis.server.supervisor_routes import _post_cancel_link_task_cleanup
    from openjarvis.tasks import remote_dev_worker

    fresh = bound.store.create_link_task(
        "Cancel before any worker operation",
        capability_scope=["development"],
        idempotency_key="fresh-unbound-worker-0001", owner_actor=OWNER,
    )["task_id"]
    bound.registry.register_for_task(
        fresh, OWNER, bound.registry.root_for_task(bound.task, OWNER), ["main.py"]
    )
    monkeypatch.delenv("JARVIS_DEV_WORKER_CONFIG", raising=False)
    monkeypatch.setattr(
        codex_sdk, "cancel_active_codex_task",
        lambda _task: {"active": False, "confirmed": True},
    )
    monkeypatch.setattr(
        remote_dev_worker, "RemoteMcpWorkerClient",
        lambda *args, **kwargs: pytest.fail("no remote operation ever started"),
    )
    result = bound.store.cancel_link_task(fresh, actor=OWNER)
    if cleanup_path == "cancel":
        outcome = _post_cancel_link_task_cleanup(bound.store, fresh, OWNER, result)
        assert outcome["cleanup_pending"] is False
        assert outcome["summary"].endswith("No isolated worker operation had started.")
    else:
        bound.store.recover_after_restart()
        runner = LinkTaskExecutionRunner(app=SimpleNamespace(), store=bound.store)
        asyncio.run(runner._recover_pending_guest_cleanup())
    assert bound.registry.pending_cleanup_workspaces() == []
    assert any(
        event["event_type"] == "workspace.guest_cleanup_completed"
        and event["payload"].get("reason") == "worker_never_started"
        and event["payload"].get("remote_cleanup_performed") is False
        for event in bound.store.events(fresh)
    )
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_UNBOUND"):
        bound.registry.bound_worker_profile(fresh, OWNER)


@pytest.mark.parametrize("evidence", ["binding", "staging"])
def test_missing_binding_with_prior_remote_evidence_remains_pending(bound, evidence):
    if evidence == "staging":
        bound.registry.mark_staged(bound.task, bound.workspace_id)
    with bound.store._tx() as db:
        db.execute(
            "UPDATE workspace_task_snapshots SET worker_profile_sha256=NULL "
            "WHERE task_id=?", (bound.task,),
        )
        if evidence == "staging":
            db.execute(
                "DELETE FROM task_events WHERE task_id=? "
                "AND event_type='workspace.worker_profile_bound'", (bound.task,),
            )
    bound.store.cancel_link_task(bound.task, actor=OWNER)
    assert bound.registry.complete_unstarted_worker_cleanup(bound.task, OWNER) is False
    assert bound.registry.pending_cleanup_workspaces()[0]["task_id"] == bound.task
