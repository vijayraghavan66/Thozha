"""Lease/dependency/import integration with disposable stores and fake transport.

These tests verify the real Supervisor and host artifact boundary. The remote
worker is a deterministic test double; they are not live model or VM acceptance.
"""

from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from tests.worker_profile_fixture import make_worker_profile

from openjarvis.tasks.dev_capability import CapabilityError, CapabilityStore
from openjarvis.tasks.dev_capability_adapter import DevelopmentCapabilityMCPAdapter
from openjarvis.tasks.development_children import DevelopmentChildren
from openjarvis.tasks.remote_dev_worker import worker_profile_fingerprint
from openjarvis.tasks.supervisor import SupervisorStore
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

OWNER = "device:" + "b" * 32
SOURCE = b"def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
TEST = (
    b"import unittest\nfrom calc import add\nclass TestAdd(unittest.TestCase):\n"
    b"    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
)


def claim(store, task_id):
    run = store.link_task_run(task_id)
    return store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=json.loads(run["scope"]),
        idempotency_key=run["idempotency_key"],
    )


def finish(store, task_id, text="Recorded tool evidence"):
    store.transition(task_id, "VERIFYING")
    store.finish_link_task(task_id, result_text=text)
    store.transition(task_id, "COMPLETED")


class FakeRemote:
    def __init__(self, files):
        self.files = dict(files)
        self.receipt = {}
        self.write_calls = 0
        self.test_calls = 0

    def read_bytes(self, path, *, max_bytes):
        data = self.files[path]
        assert len(data) <= max_bytes
        return data

    def write_text(self, path, content, *, expected_sha256):
        self.write_calls += 1
        data = content.encode()
        assert hashlib.sha256(data).hexdigest() == expected_sha256
        self.files[path] = data
        return {"path": path, "bytes": len(data), "sha256": expected_sha256}

    def run_tests(self):
        self.test_calls += 1
        return dict(self.receipt)


def receipt(digest):
    return {
        "passed": True,
        "verification_profile": True,
        "runner_completed": True,
        "runner_protocol": "unittest-v1",
        "returncode": 0,
        "timed_out": False,
        "tests_ran": 1,
        "failures": 0,
        "errors": 0,
        "source_read_only": True,
        "source_unchanged": True,
        "task_namespace_isolated": True,
        "proc_access_denied": True,
        "source_digest": digest,
        "source_digest_before": digest,
        "source_digest_after": digest,
    }


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "private"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "tests").mkdir()
    (root / "calc.py").write_bytes(SOURCE)
    (root / "tests/test_calc.py").write_bytes(TEST)
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    capabilities = CapabilityStore(tmp_path / "capabilities.db")
    monkeypatch.setenv("JARVIS_DEV_CAPABILITY_DB", capabilities.path)
    parent = store.create_link_task(
        "Fix addition in the selected workspace and verify its original tests",
        capability_scope=["development"],
        idempotency_key="development-parent-0001",
        owner_actor=OWNER,
    )["task_id"]
    registry = WorkspaceRegistry(store)
    selected = registry.register_for_task(
        parent, OWNER, str(root), ["calc.py", "tests/test_calc.py"]
    )
    worker_path, worker_config = make_worker_profile(tmp_path / "worker-fixture")
    registry.bind_worker_profile(
        parent, OWNER, worker_profile_fingerprint(worker_config)
    )
    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(worker_path))
    registry.mark_staged(parent, selected["workspace_id"])
    claim(store, parent)
    adapter = DevelopmentCapabilityMCPAdapter(
        store, capabilities, task_id=parent, user_id=OWNER, workspace_root=str(root)
    )
    plan = {
        "plan_id": "child-development-0001",
        "allowed_ops": ["write_file", "run_tests", "artifact_export"],
        "allowed_paths": ["calc.py", "tests/test_calc.py"],
        "max_file_bytes": 4096,
        "max_total_bytes": 16384,
        "max_writes": 4,
        "max_test_runs": 3,
        "max_repairs": 1,
    }
    authorization = adapter.authorize_task_scoped_plan(plan)
    assert authorization is not None
    broker = DevelopmentChildren(store, capabilities)
    yield {
        "root": root,
        "store": store,
        "capabilities": capabilities,
        "parent": parent,
        "capability": authorization.capability_id,
        "broker": broker,
        "adapter": adapter,
        "worker_config": worker_config,
    }
    capabilities.close()
    store.close()


def pair(world):
    result = world["broker"].delegate(
        world["parent"], world["capability"], "Fix add so 2 + 3 returns 5"
    )
    roles = {
        json.loads(item["scope"])[0]: item["task_id"] for item in result["children"]
    }
    return roles["coding_child"], roles["code_verification_child"]


def test_children_inherit_parent_worker_identity_and_refuse_unbound_parent(world):
    registry = WorkspaceRegistry(world["store"])
    expected = registry.bound_worker_profile(world["parent"], OWNER)
    coder, verifier = pair(world)
    assert registry.bound_worker_profile(coder, OWNER) == expected
    assert registry.bound_worker_profile(verifier, OWNER) == expected
    with world["store"]._tx() as db:
        db.execute(
            "UPDATE workspace_task_snapshots SET worker_binding_version=0,"
            "worker_profile_sha256=NULL WHERE task_id=?", (world["parent"],),
        )
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_UNBOUND"):
        pair(world)


@pytest.mark.parametrize("verifier", [False, True])
def test_child_workspace_refuses_changed_worker_before_transport(
    world, monkeypatch, verifier
):
    from dataclasses import replace

    from openjarvis.tasks import remote_dev_worker

    if verifier:
        _, child, _, _ = code(world)
    else:
        child, _ = pair(world)
    claim(world["store"], child)
    changed = replace(world["worker_config"], host="replacement.example.invalid")
    monkeypatch.setenv("JARVIS_DEV_EXECUTION_MODE", "vm")
    monkeypatch.setattr(
        remote_dev_worker.RemoteWorkerConfig, "load", lambda _path: changed
    )
    monkeypatch.setattr(
        remote_dev_worker, "RemoteMcpWorkerClient",
        lambda *args, **kwargs: pytest.fail("changed worker must not receive source"),
    )
    with pytest.raises(CapabilityError, match="WORKER_PROFILE_MISMATCH"):
        world["broker"].workspace(child)


def code(world):
    coder, verifier = pair(world)
    claim(world["store"], coder)
    worker = FakeRemote({"calc.py": SOURCE, "tests/test_calc.py": TEST})
    world["broker"].write_file(coder, "calc.py", FIXED, worker)
    sealed = world["broker"].seal_candidate(coder, worker)
    assert world["broker"].completion_missing(coder) == []
    finish(world["store"], coder)
    return coder, verifier, worker, sealed["candidate_sha256"]


def test_real_supervisor_dependencies_sealed_handoff_and_parent_import(world):
    coder, verifier = pair(world)
    store, broker = world["store"], world["broker"]
    assert [row["task_id"] for row in store.queued_link_tasks()] == [coder]
    with pytest.raises(PermissionError, match="not ready"):
        claim(store, verifier)
    assert [
        item["task_id"]
        for item in broker.delegate(
            world["parent"], world["capability"], "Fix add so 2 + 3 returns 5"
        )["children"]
    ] == [item["task_id"] for item in broker.status(world["parent"], OWNER)["children"]]
    claim(store, coder)
    worker = FakeRemote({"calc.py": SOURCE, "tests/test_calc.py": TEST})
    broker.write_file(coder, "calc.py", FIXED, worker)
    sealed = broker.seal_candidate(coder, worker)
    assert (world["root"] / "calc.py").read_bytes() == SOURCE
    assert store.queued_link_tasks() == []
    finish(store, coder)
    assert [row["task_id"] for row in store.queued_link_tasks()] == [verifier]
    claim(store, verifier)
    files, digest = broker._files(broker.validate_child(verifier))
    assert files == worker.files and digest == sealed["candidate_sha256"]
    independent = FakeRemote(files)
    independent.receipt = receipt(digest)
    broker.run_tests(verifier, independent)
    assert independent.test_calls == 1
    assert broker.completion_missing(verifier) == []
    finish(store, verifier)
    store.transition(world["parent"], "VERIFYING")
    assert store.begin_link_task_synthesis(
        world["parent"],
        provisional_result_text="Work queued",
        conversation_user_text="Fix addition",
    )
    checkpoint = store.claim_link_task_synthesis(world["parent"])
    assert {child["task_id"] for child in checkpoint["children"]} == {coder, verifier}
    delivered = broker.deliver(world["parent"])
    assert delivered["verified"] is True, delivered
    assert delivered["status"] == "imported_with_task_scope"
    assert delivered["tests_ran"] == 1
    assert (world["root"] / "calc.py").read_text() == FIXED
    assert (world["root"] / "tests/test_calc.py").read_bytes() == TEST
    assert broker.deliver(world["parent"]) == delivered
    assert store.pending_approvals() == []
    assert world["capabilities"].usage(world["capability"])["writes"] == 1


def test_coder_cannot_write_unselected_files_tests_or_after_sealing(world):
    coder, _ = pair(world)
    claim(world["store"], coder)
    worker = FakeRemote({"calc.py": SOURCE, "tests/test_calc.py": TEST})
    for name in ("../outside.py", "extra.py", "tests/test_calc.py"):
        with pytest.raises(CapabilityError, match="WRITE_DENIED"):
            world["broker"].write_file(coder, name, "pass", worker)
    world["broker"].write_file(coder, "calc.py", FIXED, worker)
    world["broker"].seal_candidate(coder, worker)
    with pytest.raises(CapabilityError, match="CHILD_QUOTA"):
        world["broker"].write_file(coder, "calc.py", SOURCE.decode(), worker)
    assert worker.write_calls == 1


@pytest.mark.parametrize(
    "path,data",
    [("tests/test_calc.py", b"pass\n"), ("calc.py", b"def add(a,b): return 0\n")],
)
def test_test_process_or_transport_cannot_smuggle_unauthorized_changes(
    world, path, data
):
    coder, _ = pair(world)
    claim(world["store"], coder)
    worker = FakeRemote({"calc.py": SOURCE, "tests/test_calc.py": TEST})
    worker.files[path] = data
    with pytest.raises(CapabilityError, match="UNAUTHORIZED_CANDIDATE"):
        world["broker"].seal_candidate(coder, worker)
    assert world["broker"].completion_missing(coder) == ["sealed_candidate"]


def test_missing_candidate_file_is_fatal_not_a_partial_patch(world):
    coder, _ = pair(world)
    claim(world["store"], coder)
    worker = FakeRemote({"calc.py": SOURCE})
    with pytest.raises(KeyError):
        world["broker"].seal_candidate(coder, worker)
    assert world["broker"].completion_missing(coder)


@pytest.mark.parametrize(
    "key,value",
    [
        ("returncode", 1),
        ("returncode", False),
        ("tests_ran", 0),
        ("timed_out", True),
        ("source_read_only", False),
        ("task_namespace_isolated", False),
        ("runner_completed", False),
        ("runner_protocol", "stdout-regex"),
        ("proc_access_denied", False),
        ("source_unchanged", False),
        ("source_digest_after", "f" * 64),
        ("verification_profile", False),
        ("passed", False),
    ],
)
def test_verification_requires_actual_zero_exit_nonempty_read_only_matching_receipt(
    world, key, value
):
    _, verifier, worker, digest = code(world)
    claim(world["store"], verifier)
    worker.receipt = {**receipt(digest), key: value}
    result = world["broker"].run_tests(verifier, worker)
    assert result["passed"] is False
    assert world["broker"].completion_missing(verifier) == [
        "independent_read_only_test_receipt"
    ]
    assert world["broker"].deliver(world["parent"])["verified"] is False
    assert (world["root"] / "calc.py").read_bytes() == SOURCE


def test_verifier_cannot_write_seal_or_spend_another_test(world):
    _, verifier, worker, digest = code(world)
    claim(world["store"], verifier)
    with pytest.raises(CapabilityError, match="WRITE_DENIED"):
        world["broker"].write_file(verifier, "calc.py", FIXED, worker)
    with pytest.raises(CapabilityError, match="ROLE_DENIED"):
        world["broker"].seal_candidate(verifier, worker)
    worker.receipt = receipt(digest)
    world["broker"].run_tests(verifier, worker)
    with pytest.raises(CapabilityError, match="CHILD_QUOTA"):
        world["broker"].run_tests(verifier, worker)


def test_concurrent_child_writes_cannot_multiply_parent_budget(world):
    coder, _ = pair(world)
    claim(world["store"], coder)
    worker = FakeRemote({"calc.py": SOURCE, "tests/test_calc.py": TEST})

    def attempt(index):
        try:
            world["broker"].write_file(coder, "calc.py", FIXED + f"# {index}\n", worker)
            return True
        except CapabilityError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(attempt, range(12)))
    assert sum(outcomes) == 4
    assert worker.write_calls == 4
    assert world["capabilities"].usage(world["capability"])["writes"] == 4


def test_failed_coder_fails_dependent_verifier_and_parent_cancel_propagates(world):
    coder, verifier = pair(world)
    claim(world["store"], coder)
    world["store"].finish_link_task(coder, error="test_failure")
    world["store"].transition(coder, "FAILED", error="test_failure")
    assert world["store"].queued_link_tasks() == []
    assert world["store"].get_task(verifier)["state"] == "FAILED"


def test_parent_cancellation_revokes_each_child_operation_before_transport(world):
    coder, verifier = pair(world)
    claim(world["store"], coder)
    worker = FakeRemote({"calc.py": SOURCE, "tests/test_calc.py": TEST})
    world["store"].cancel_link_task(world["parent"], actor=OWNER)
    assert world["store"].get_task(coder)["state"] == "CANCELLED"
    assert world["store"].get_task(verifier)["state"] == "CANCELLED"
    with pytest.raises(CapabilityError):
        world["broker"].write_file(coder, "calc.py", FIXED, worker)
    assert worker.write_calls == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_actor", "device:" + "c" * 32),
        ("role", "development"),
        ("source_digest", "0" * 64),
    ],
)
def test_tampered_durable_grants_fail_closed(world, field, value):
    coder, _ = pair(world)
    claim(world["store"], coder)
    with world["store"]._tx() as db:
        db.execute(
            f"UPDATE development_child_grants SET {field}=? WHERE task_id=?",
            (value, coder),
        )
    with pytest.raises(CapabilityError):
        world["broker"].validate_child(coder)


def test_child_scope_created_without_broker_grant_never_dispatches(world):
    child = world["store"].create_link_task(
        "Attempt to claim internal scope",
        capability_scope=["coding_child"],
        idempotency_key="orphan-coding-child-0001",
        owner_actor=OWNER,
        parent_task_id=world["parent"],
        authorization_digest="0" * 64,
    )["task_id"]
    assert world["store"].queued_link_tasks() == []
    with pytest.raises(PermissionError, match="not ready"):
        claim(world["store"], child)


def test_expired_capability_and_missing_worker_never_fall_back_to_host(
    world, monkeypatch
):
    coder, _ = pair(world)
    claim(world["store"], coder)
    monkeypatch.delenv("JARVIS_DEV_WORKER_CONFIG", raising=False)
    monkeypatch.delenv("JARVIS_DEV_EXECUTION_MODE", raising=False)
    with pytest.raises(CapabilityError, match="WORKER_REQUIRED"):
        world["broker"].workspace(coder)
    world["capabilities"]._db.execute(
        "UPDATE dev_capabilities SET expires_at=0 WHERE capability_id=?",
        (world["capability"],),
    )
    with pytest.raises(CapabilityError, match="EXPIRED"):
        world["broker"].validate_child(coder)


def test_mcp_cannot_accept_parent_capability_or_import_tools(world, monkeypatch):
    from openjarvis.tasks import jarvis_dev_child_mcp as mcp

    coder, _ = pair(world)
    claim(world["store"], coder)
    monkeypatch.setattr(mcp, "_BROKER", world["broker"])
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_ID", coder)
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link")
    monkeypatch.setenv("JARVIS_SUPERVISOR_TASK_SCOPE", "coding_child")
    for name, args in (
        ("import_project_patch", {}),
        ("approve_plan", {}),
        ("run_project_tests", {"capability_id": world["capability"]}),
        ("agent_spawn", {}),
    ):
        assert mcp.call_tool(name, args)["isError"] is True
    listing = mcp.call_tool("list_project_files", {})
    assert listing["isError"] is False
    assert world["capability"] not in str(listing)
    assert str(world["root"]) not in str(listing)


def test_cancellation_reports_started_child_work_and_cleans_every_guest(
    world, monkeypatch
):
    from openjarvis.engine import codex_sdk
    from openjarvis.server.supervisor_routes import _post_cancel_link_task_cleanup
    from openjarvis.tasks import remote_dev_worker

    coder, verifier = pair(world)
    claim(world["store"], coder)
    worker = FakeRemote({"calc.py": SOURCE, "tests/test_calc.py": TEST})
    world["broker"].write_file(coder, "calc.py", FIXED, worker)
    result = world["store"].cancel_link_task(world["parent"], actor=OWNER)
    assert result["action_may_have_started"] is True
    event = next(
        event
        for event in world["store"].events(coder)
        if event["event_type"] == "task.cancelled"
    )
    assert event["payload"]["action_may_have_started"] is True
    pending = WorkspaceRegistry(world["store"]).pending_cleanup_workspaces()
    assert {item["task_id"] for item in pending} == {world["parent"], coder, verifier}
    assert set(world["store"].pending_model_process_cleanup_tasks()) == {
        world["parent"], coder, verifier
    }
    stopped = []

    class Client:
        def __init__(self, config, *, task_id, profile_guard):
            self.task_id = task_id
            self.guard = profile_guard
            self.config = config

        def cancel_task(self):
            self.guard(worker_profile_fingerprint(self.config), True)
            stopped.append(self.task_id)

    monkeypatch.setattr(
        codex_sdk,
        "cancel_active_codex_task",
        lambda task_id: {"active": False, "confirmed": True},
    )
    monkeypatch.setattr(remote_dev_worker, "RemoteMcpWorkerClient", Client)
    outcome = _post_cancel_link_task_cleanup(
        world["store"], world["parent"], OWNER, result
    )
    assert set(stopped) == {world["parent"], coder, verifier}
    assert outcome["cleanup_pending"] is False


def test_restart_fails_unpublished_internal_children_instead_of_hiding_them_forever(
    world,
):
    child = world["store"].create_link_task(
        "Interrupted delegation",
        capability_scope=["coding_child"],
        idempotency_key="interrupted-delegation-0001",
        owner_actor=OWNER,
        parent_task_id=world["parent"],
        authorization_digest="0" * 64,
    )["task_id"]
    world["store"].recover_after_restart()
    assert world["store"].get_task(child)["state"] == "FAILED"
    assert (
        world["store"].link_task_run(child)["last_error"]
        == "delegation_setup_interrupted"
    )


def test_model_prose_cannot_complete_unsealed_coding_child(world, monkeypatch):
    from types import SimpleNamespace

    from openjarvis.server import routes
    from openjarvis.tasks import supervisor

    coder, _ = pair(world)
    claim(world["store"], coder)
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", world["store"])
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="Implemented and tested successfully")
            )
        ]
    )
    monkeypatch.setattr(routes, "_handle_agent", lambda *args, **kwargs: response)
    routes._run_supervised_agent(
        coder, None, object(), "test-model", SimpleNamespace(messages=[])
    )
    assert world["store"].get_task(coder)["state"] == "FAILED"
    assert world["store"].link_task_run(coder)["status"] == "NEEDS_REVIEW"
