"""Disposable retention contracts, not model/worker/customer acceptance evidence."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid

import pytest

from openjarvis.revenue.retention import RevenueRetention
from openjarvis.revenue.store import (
    RevenueConflict,
    RevenueError,
    RevenueNotFound,
    RevenueStore,
    digest,
)
from openjarvis.security.private_files import (
    ensure_private_directory,
    write_private_bytes,
)
from openjarvis.tasks.artifact_store import ArtifactStore
from openjarvis.tasks.supervisor import SupervisorStore, canonical_json
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
from tests.tasks.test_artifact_store import make_export

OWNER = "device:" + "a" * 32
OTHER = "device:" + "b" * 32


def key():
    return uuid.uuid4().hex


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "private-revenue"
    ensure_private_directory(home)
    monkeypatch.setenv("OPENJARVIS_HOME", str(home))
    supervisor = SupervisorStore(str(home / "supervisor.db"), run_recovery=False)
    store = RevenueStore(supervisor)
    clock = [1_800_000_000.0]
    artifacts = ArtifactStore(
        home / "artifacts", home / "artifacts.db", clock=lambda: clock[0]
    )
    retention = RevenueRetention(supervisor, artifacts, clock=lambda: clock[0])
    customer = store.create_customer(
        OWNER,
        key(),
        {
            "name": "Disposable retention fixture",
            "contact": "test.invalid",
            "record_mode": "test",
        },
    )
    calls = []

    def stopped(task_id):
        calls.append(task_id)
        return {"confirmed": True, "active": False}

    monkeypatch.setattr("openjarvis.engine.codex_sdk.cancel_active_codex_task", stopped)
    yield dict(
        home=home,
        supervisor=supervisor,
        store=store,
        retention=retention,
        artifacts=artifacts,
        clock=clock,
        customer=customer,
        calls=calls,
    )
    artifacts.close()
    supervisor.close()


def job(world, *, snapshot=None, frozen=True):
    retention, supervisor, store = (
        world[name] for name in ("retention", "supervisor", "store")
    )
    customer = world["customer"]["id"]
    with supervisor._tx() as db:
        policy = snapshot or retention.proposal_snapshot(db, OWNER, customer, "test")
        value = store._insert(
            db,
            OWNER,
            "job",
            "test",
            {"customer_id": customer, "attempts": 0, "task_id": None},
            status="accepted",
        )
        if frozen:
            retention.freeze_job_policy(
                db, OWNER, value["id"], customer, "test", policy
            )
    return value


def attempt(
    world, item, *, state="CANCELLED", files=None, register=True, has_task=True
):
    files = files or {"api.py": b"value = 1\n", "tests/test_api.py": b"assert True\n"}
    supervisor, retention = world["supervisor"], world["retention"]
    attempt_id = key()
    root = world["home"] / "revenue_workspaces" / item["id"] / attempt_id
    ensure_private_directory(root, parents=True)
    for name, data in files.items():
        path = root.joinpath(*name.split("/"))
        ensure_private_directory(path.parent, parents=True)
        write_private_bytes(path, data)
    manifest = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    task_id = None
    if has_task:
        run = supervisor.create_link_task(
            "Disposable retention fixture; do not execute.",
            capability_scope=["development"],
            idempotency_key="revenue-" + key(),
            owner_actor=OWNER,
        )
        task_id = run["task_id"]
        WorkspaceRegistry(supervisor).register_for_task(
            task_id, OWNER, str(root), list(files)
        )
    with supervisor._tx() as db:
        db.execute(
            "INSERT INTO revenue_attempts VALUES(?,?,?,?,?,?,?,NULL,?,?,?)",
            (
                attempt_id,
                OWNER,
                item["id"],
                task_id,
                digest(manifest),
                canonical_json(manifest),
                canonical_json(
                    {
                        name: sha
                        for name, sha in manifest.items()
                        if name.startswith("tests/")
                    }
                ),
                "RUNNING" if has_task else "STAGING",
                key(),
                "2027-01-01T00:00:00+00:00",
            ),
        )
    if register:
        retention.register_attempt(OWNER, item["id"], attempt_id, task_id=task_id)
    if has_task and state == "CANCELLED":
        supervisor.cancel_link_task(task_id, actor=OWNER)
    return dict(
        attempt_id=attempt_id,
        task_id=task_id,
        root=root,
        manifest=manifest,
        files=files,
    )


def cleanup(world, item, **kwargs):
    retention = world["retention"]
    return retention.cleanup(
        OWNER,
        item["id"],
        expected_policy_digest=retention.status(OWNER, item["id"])["policy_digest"],
        requested=True,
        key=key(),
        **kwargs,
    )


def test_policy_default_is_bounded_and_owner_customer_mode_scoped(world):
    retention, customer = world["retention"], world["customer"]["id"]
    policy = retention.customer_policy(OWNER, customer, "test")
    assert policy["source_retention_days"] == policy["artifact_retention_days"] == 7
    assert policy["revision"] == 0
    with pytest.raises(RevenueNotFound):
        retention.customer_policy(OTHER, customer, "test")
    with pytest.raises(RevenueNotFound):
        retention.customer_policy(OWNER, customer, "live")


@pytest.mark.parametrize("days", [0, 8, 90, True, 2.5, "3", None])
def test_policy_rejects_unbounded_or_noninteger_days(world, days):
    retention, customer = world["retention"], world["customer"]["id"]
    policy = retention.customer_policy(OWNER, customer, "test")
    with pytest.raises(RevenueError):
        retention.update_customer_policy(
            OWNER,
            customer,
            "test",
            key=key(),
            source_retention_days=days,
            expected_revision=0,
            expected_policy_digest=policy["policy_digest"],
        )


def test_policy_update_has_exact_cas_and_shared_request_idempotency(world):
    retention, customer = world["retention"], world["customer"]["id"]
    before = retention.customer_policy(OWNER, customer, "test")
    request_key = key()
    options = dict(
        key=request_key,
        source_retention_days=2,
        expected_revision=0,
        expected_policy_digest=before["policy_digest"],
    )
    after = retention.update_customer_policy(OWNER, customer, "test", **options)
    assert after["revision"] == 1 and after["source_retention_days"] == 2
    assert retention.update_customer_policy(OWNER, customer, "test", **options) == after
    with pytest.raises(RevenueConflict):
        retention.update_customer_policy(
            OWNER, customer, "test", **dict(options, source_retention_days=3)
        )
    with pytest.raises(RevenueConflict):
        retention.update_customer_policy(
            OWNER, customer, "test", **dict(options, key=key())
        )


def test_job_freezes_reviewed_policy_not_the_later_customer_preference(world):
    retention, supervisor, customer = (
        world["retention"],
        world["supervisor"],
        world["customer"]["id"],
    )
    with supervisor._tx() as db:
        approved = retention.proposal_snapshot(db, OWNER, customer, "test")
    retention.update_customer_policy(
        OWNER,
        customer,
        "test",
        key=key(),
        source_retention_days=1,
        expected_revision=0,
        expected_policy_digest=approved["policy_digest"],
    )
    item = job(world, snapshot=approved)
    assert retention.status(OWNER, item["id"])["policy"] == approved
    assert (
        retention.customer_policy(OWNER, customer, "test")["source_retention_days"] == 1
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("source_retention_days", 8),
        ("revision", 5),
        ("record_mode", "live"),
        ("customer_id", "f" * 32),
    ],
)
def test_forged_policy_cannot_be_frozen(world, field, value):
    retention = world["retention"]
    policy = retention.customer_policy(OWNER, world["customer"]["id"], "test")
    with pytest.raises(RevenueConflict):
        job(world, snapshot=dict(policy, **{field: value}))


def test_legacy_accepted_job_is_not_retroactively_assigned_a_policy(world):
    item = job(world, frozen=False)
    assert (
        world["retention"].status(OWNER, item["id"])["state"]
        == "legacy_policy_review_required"
    )
    with pytest.raises(RevenueConflict):
        world["retention"].cleanup(
            OWNER,
            item["id"],
            expected_policy_digest="0" * 64,
            requested=True,
            key=key(),
        )


def test_first_source_registration_starts_one_lifetime_retries_cannot_extend(world):
    item = job(world)
    retention = world["retention"]
    assert retention.status(OWNER, item["id"])["source_started_at"] is None
    first = attempt(world, item)
    before = retention.status(OWNER, item["id"])
    world["clock"][0] += 2 * 86400
    attempt(world, item)
    assert (
        retention.status(OWNER, item["id"])["source_expires_at"]
        == before["source_expires_at"]
    )
    world["clock"][0] += 6 * 86400
    assert not retention.status(OWNER, item["id"])["execution_allowed"]
    assert retention.due_jobs() == [
        {
            "owner_actor": OWNER,
            "job_id": item["id"],
            "expected_policy_digest": before["policy_digest"],
        }
    ]
    with pytest.raises(RevenueConflict):
        retention.register_attempt(OWNER, item["id"], first["attempt_id"])


def test_monitor_cannot_clean_before_expiry_without_owner_intent(world):
    item = job(world)
    copy = attempt(world, item)
    state = world["retention"].status(OWNER, item["id"])
    with pytest.raises(RevenueConflict):
        world["retention"].cleanup(
            OWNER, item["id"], expected_policy_digest=state["policy_digest"]
        )
    assert (copy["root"] / "api.py").exists()


def test_terminal_cleanup_removes_registered_copies_and_keeps_originals_hashes(world):
    item = job(world)
    copy = attempt(world, item)
    original = world["home"] / "customer-original.py"
    write_private_bytes(original, copy["files"]["api.py"])
    artifact = world["artifacts"].create_bundle(
        task_id=copy["task_id"],
        device_id=OWNER[7:],
        export=make_export({"api.py": copy["files"]["api.py"]}),
    )
    state = cleanup(world, item)
    assert state["cleanup_complete"] and state["state"] == "cleaned"
    assert original.read_bytes() == copy["files"]["api.py"]
    assert not (copy["root"] / "api.py").exists()
    assert world["calls"] == [copy["task_id"]]
    row = (
        world["supervisor"]
        ._db.execute(
            "SELECT snapshot_json,manifest_json FROM workspace_task_snapshots WHERE task_id=?",
            (copy["task_id"],),
        )
        .fetchone()
    )
    assert (
        row["snapshot_json"] == "{}"
        and json.loads(row["manifest_json"]) == copy["manifest"]
    )
    assert (
        state["receipts"]["artifacts"][copy["task_id"]][0]["archive_sha256"]
        == artifact.archive_sha256
    )
    assert world["artifacts"].retention_inventory(copy["task_id"], OWNER[7:]) == []
    assert world["store"].get(OWNER, "job", item["id"])["id"] == item["id"]


def test_active_task_blocks_cleanup_before_process_or_file_action(world):
    item = job(world)
    copy = attempt(world, item, state="CREATED")
    result = cleanup(world, item)
    assert result["state"] == "cleanup_pending" and not result["execution_allowed"]
    assert world["calls"] == [] and (copy["root"] / "api.py").exists()


def test_unknown_process_exit_is_pending_not_assumed_success(world, monkeypatch):
    item = job(world)
    copy = attempt(world, item)
    monkeypatch.setattr(
        "openjarvis.engine.codex_sdk.cancel_active_codex_task",
        lambda _task: {"active": False, "confirmed": False},
    )
    result = cleanup(world, item)
    assert result["blockers"] == ["model_process_cleanup_pending"]
    assert (copy["root"] / "api.py").exists()
    assert (
        world["supervisor"]
        ._db.execute(
            "SELECT state FROM task_process_cleanup WHERE task_id=?", (copy["task_id"],)
        )
        .fetchone()[0]
        == "PENDING"
    )


def test_contacted_worker_without_confirmed_cleanup_preserves_every_copy(world):
    item = job(world)
    copy = attempt(world, item)
    with world["supervisor"]._tx() as db:
        db.execute(
            "UPDATE workspace_task_snapshots SET worker_profile_sha256=? WHERE task_id=?",
            ("b" * 64, copy["task_id"]),
        )
    result = cleanup(world, item)
    assert "worker_cleanup_pending" in result["blockers"]
    assert (copy["root"] / "api.py").exists()


@pytest.mark.parametrize(
    "mutation", ["unknown_file", "content", "symlink", "hardlink", "directory_replaced"]
)
def test_changed_or_unregistered_paths_remain_untouched(world, mutation):
    item = job(world)
    copy = attempt(world, item)
    root = copy["root"]
    outside = world["home"] / "owner-file.py"
    write_private_bytes(outside, b"keep this owner file\n")
    if mutation == "unknown_file":
        write_private_bytes(root / "owner-note.txt", b"do not remove\n")
    elif mutation == "content":
        (root / "api.py").write_bytes(b"owner changed this source\n")
    elif mutation in {"symlink", "hardlink"}:
        (root / "api.py").unlink()
        try:
            (root / "api.py").symlink_to(outside) if mutation == "symlink" else os.link(
                outside, root / "api.py"
            )
        except OSError:
            pytest.skip("link creation is unavailable on this test platform")
    else:
        root.rename(root.with_name(root.name + "-saved"))
        ensure_private_directory(root)
        write_private_bytes(root / "api.py", copy["files"]["api.py"])
    result = cleanup(world, item)
    assert result["state"] == "cleanup_pending"
    assert outside.read_bytes() == b"keep this owner file\n"
    assert (root / "api.py").exists()


def test_unregistered_attempt_is_not_adopted_for_deletion(world):
    item = job(world)
    copy = attempt(world, item, register=False)
    result = cleanup(world, item)
    assert result["state"] == "cleanup_pending" and (copy["root"] / "api.py").exists()


def test_foreign_job_cannot_be_requested_or_cleaned(world):
    item = job(world)
    copy = attempt(world, item)
    policy = world["retention"].status(OWNER, item["id"])["policy_digest"]
    with pytest.raises(RevenueNotFound):
        world["retention"].cleanup(
            OTHER, item["id"], expected_policy_digest=policy, requested=True, key=key()
        )
    assert (copy["root"] / "api.py").exists()


def test_partial_delete_is_durable_and_retry_preserves_exact_receipts(
    world, monkeypatch
):
    import openjarvis.revenue.retention as module

    item = job(world)
    copy = attempt(world, item)
    real_delete = module.delete_private_file

    def fail_one(path, **kwargs):
        if path.name == "test_api.py":
            raise PermissionError("injected filesystem contention")
        return real_delete(path, **kwargs)

    monkeypatch.setattr(module, "delete_private_file", fail_one)
    first = cleanup(world, item)
    assert first["blockers"] == ["source_deletion_pending"]
    assert not (copy["root"] / "api.py").exists()
    assert (copy["root"] / "tests/test_api.py").exists()
    monkeypatch.setattr(module, "delete_private_file", real_delete)
    reopened = RevenueRetention(
        world["supervisor"], world["artifacts"], clock=lambda: world["clock"][0]
    )
    second = reopened.cleanup(
        OWNER, item["id"], expected_policy_digest=first["policy_digest"]
    )
    assert second["cleanup_complete"]
    assert (
        second["receipts"]["original_manifests"]
        == first["receipts"]["original_manifests"]
    )
    assert reopened.cleanup(
        OWNER, item["id"], expected_policy_digest=first["policy_digest"]
    )["cleanup_complete"]


def test_source_reappearing_after_a_partial_delete_is_preserved(world, monkeypatch):
    import openjarvis.revenue.retention as module

    item = job(world)
    copy = attempt(world, item)
    real_delete = module.delete_private_file

    def fail_one(path, **kwargs):
        if path.name == "test_api.py":
            raise PermissionError("injected filesystem contention")
        return real_delete(path, **kwargs)

    monkeypatch.setattr(module, "delete_private_file", fail_one)
    first = cleanup(world, item)
    write_private_bytes(copy["root"] / "api.py", copy["files"]["api.py"])
    monkeypatch.setattr(module, "delete_private_file", real_delete)
    result = world["retention"].cleanup(
        OWNER, item["id"], expected_policy_digest=first["policy_digest"]
    )
    assert result["blockers"] == ["removed_source_reappeared"]
    assert (copy["root"] / "api.py").exists()


def test_replacement_after_inventory_is_not_deleted(world, monkeypatch):
    import openjarvis.revenue.retention as module

    item = job(world)
    copy = attempt(world, item)
    root = copy["root"]
    real_delete = module.delete_private_file
    changed = False

    def replace_then_delete(path, **kwargs):
        nonlocal changed
        if not changed:
            changed = True
            root.rename(root.with_name(root.name + "-original"))
            for relative, data in copy["files"].items():
                replacement = root.joinpath(*relative.split("/"))
                ensure_private_directory(replacement.parent, parents=True)
                write_private_bytes(replacement, data)
        return real_delete(path, **kwargs)

    monkeypatch.setattr(module, "delete_private_file", replace_then_delete)
    result = cleanup(world, item)
    assert result["state"] == "cleanup_pending"
    assert (root / "api.py").read_bytes() == copy["files"]["api.py"]
    assert (root / "tests/test_api.py").read_bytes() == copy["files"][
        "tests/test_api.py"
    ]


def test_unresolved_patch_recovery_prevents_source_deletion(world):
    item = job(world)
    copy = attempt(world, item)
    supervisor = world["supervisor"]
    snapshot = supervisor._db.execute(
        "SELECT workspace_id FROM workspace_task_snapshots WHERE task_id=?",
        (copy["task_id"],),
    ).fetchone()
    with supervisor._tx() as db:
        db.execute(
            "INSERT INTO workspace_patches VALUES(?,?,?,?,?,?,?)",
            (
                key(),
                copy["task_id"],
                snapshot[0],
                "{}",
                "IMPORTING",
                "2027-01-01T00:00:00+00:00",
                "{}",
            ),
        )
    result = cleanup(world, item)
    assert result["blockers"] == ["patch_recovery_pending"]
    assert (copy["root"] / "api.py").exists()


def test_imported_patch_bytes_are_removed_while_immutable_patch_hash_is_retained(world):
    item = job(world)
    copy = attempt(world, item)
    supervisor = world["supervisor"]
    snapshot = supervisor._db.execute(
        "SELECT workspace_id FROM workspace_task_snapshots WHERE task_id=?",
        (copy["task_id"],),
    ).fetchone()
    after, patch_id = b"value = 2\n", key()
    (copy["root"] / "api.py").write_bytes(after)
    patch = {
        "patch_id": patch_id,
        "workspace_id": snapshot[0],
        "base_manifest": copy["manifest"],
        "patch": "disposable diff fixture",
        "patch_sha256": hashlib.sha256(b"disposable diff fixture").hexdigest(),
        "contents": {"api.py": base64.b64encode(after).decode()},
        "files": {
            "api.py": {"bytes": len(after), "sha256": hashlib.sha256(after).hexdigest()}
        },
    }
    with supervisor._tx() as db:
        db.execute(
            "INSERT INTO workspace_patches VALUES(?,?,?,?,?,?,NULL)",
            (
                patch_id,
                copy["task_id"],
                snapshot[0],
                canonical_json(patch),
                "IMPORTED",
                "2027-01-01T00:00:00+00:00",
            ),
        )
    result = cleanup(world, item)
    assert result["cleanup_complete"]
    retained = json.loads(
        supervisor._db.execute(
            "SELECT patch_json FROM workspace_patches WHERE patch_id=?", (patch_id,)
        ).fetchone()[0]
    )
    assert retained["patch_sha256"] == patch["patch_sha256"]
    assert (
        retained["retention_removed"] is True
        and "patch" not in retained
        and "contents" not in retained
    )


def test_staging_copy_with_no_task_can_be_cleaned_but_only_if_registered(world):
    item = job(world)
    copy = attempt(world, item, has_task=False)
    assert cleanup(world, item)["cleanup_complete"]
    assert not (copy["root"] / "api.py").exists() and world["calls"] == []


def test_empty_registration_precedes_copy_and_partial_staging_cleanup_is_safe(world):
    item = job(world)
    copy = attempt(world, item, has_task=False, register=False)
    for name in copy["files"]:
        copy["root"].joinpath(*name.split("/")).unlink()
    world["retention"].register_attempt(OWNER, item["id"], copy["attempt_id"])
    first_expiry = world["retention"].status(OWNER, item["id"])["source_expires_at"]
    write_private_bytes(copy["root"] / "api.py", copy["files"]["api.py"])
    world["clock"][0] += 60
    world["retention"].register_attempt(OWNER, item["id"], copy["attempt_id"])
    assert (
        world["retention"].status(OWNER, item["id"])["source_expires_at"]
        == first_expiry
    )
    assert cleanup(world, item)["cleanup_complete"]
    assert not (copy["root"] / "api.py").exists()


def test_incomplete_registered_staging_cannot_be_published_as_running(world):
    item = job(world)
    copy = attempt(world, item, has_task=False)
    (copy["root"] / "api.py").unlink()
    with world["supervisor"]._tx() as db:
        db.execute(
            "UPDATE revenue_attempts SET status='RUNNING' WHERE id=?",
            (copy["attempt_id"],),
        )
    with pytest.raises(RevenueConflict, match="incomplete"):
        world["retention"].register_attempt(OWNER, item["id"], copy["attempt_id"])


def execution_binding(world):
    item = job(world)
    copy = attempt(world, item, state="CREATED")
    world["store"].checkpoint_job(
        OWNER,
        item["id"],
        status="running",
        fields={
            "attempt_id": copy["attempt_id"],
            "task_id": copy["task_id"],
            "input_revision": digest(copy["manifest"]),
        },
        event="disposable_test_binding",
    )
    return item, copy


def test_execution_validation_is_read_only_inside_an_existing_transaction(world):
    item, copy = execution_binding(world)
    with world["supervisor"]._tx():
        result = world["retention"].assert_execution(
            OWNER, item["id"], copy["attempt_id"], copy["task_id"]
        )
    assert result["input_revision"] == digest(copy["manifest"])


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_actor", OTHER),
        ("customer_id", "f" * 32),
        ("record_mode", "live"),
        ("task_id", None),
    ],
)
def test_execution_rejects_registered_copy_scope_mismatch(world, field, value):
    item, copy = execution_binding(world)
    with world["supervisor"]._tx() as db:
        db.execute(
            f"UPDATE revenue_retention_copies SET {field}=? WHERE attempt_id=?",
            (value, copy["attempt_id"]),
        )
    with pytest.raises(RevenueConflict):
        world["retention"].assert_execution(
            OWNER, item["id"], copy["attempt_id"], copy["task_id"]
        )


def test_execution_rejects_missing_registration_and_expired_policy(world):
    item, copy = execution_binding(world)
    world["clock"][0] += 8 * 86400
    with pytest.raises(RevenueConflict, match="does not permit"):
        world["retention"].assert_execution(
            OWNER, item["id"], copy["attempt_id"], copy["task_id"]
        )
    world["clock"][0] -= 8 * 86400
    with world["supervisor"]._tx() as db:
        db.execute(
            "DELETE FROM revenue_retention_copies WHERE attempt_id=?",
            (copy["attempt_id"],),
        )
    with pytest.raises(RevenueConflict, match="not bound"):
        world["retention"].assert_execution(
            OWNER, item["id"], copy["attempt_id"], copy["task_id"]
        )


@pytest.mark.parametrize("mutation", ["root", "owner", "scope", "revoked", "state"])
def test_execution_rechecks_the_authorized_workspace_binding(world, mutation):
    item, copy = execution_binding(world)
    with world["supervisor"]._tx() as db:
        workspace_id = db.execute(
            "SELECT workspace_id FROM workspace_task_snapshots WHERE task_id=?",
            (copy["task_id"],),
        ).fetchone()[0]
        if mutation == "state":
            db.execute(
                "UPDATE workspace_task_snapshots SET state='CANCELLED' WHERE task_id=?",
                (copy["task_id"],),
            )
        else:
            field, value = {
                "root": ("canonical_root", str(world["home"] / "original-preset")),
                "owner": ("owner_actor", OTHER),
                "scope": ("scope", "foreign"),
                "revoked": ("revoked_at", "2027-01-01T00:00:00+00:00"),
            }[mutation]
            db.execute(
                f"UPDATE authorized_workspaces SET {field}=? WHERE workspace_id=?",
                (value, workspace_id),
            )
    with pytest.raises(RevenueConflict, match="authorized task workspace"):
        world["retention"].assert_execution(
            OWNER, item["id"], copy["attempt_id"], copy["task_id"]
        )
