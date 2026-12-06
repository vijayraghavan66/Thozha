"""Real Windows filesystem acceptance; these cases are not emulated on Linux."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import subprocess
import sys
import time

import pytest

from openjarvis.tasks import windows_workspace_io as native
from openjarvis.tasks.dev_capability import CapabilityError, _read_regular_file_nofollow
from openjarvis.tasks.workspace_snapshot import snapshot_files

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="real Windows handles, DACLs and rename semantics"
)
PATCH = "a" * 32
BEFORE, AFTER = b"original owner bytes\n", b"approved patch bytes\n"


class SimulatedCrash(BaseException):
    pass


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    target = root / "source.py"
    # Hosted Windows runners may create tmp_path files with a token owner or
    # inherited null DACL that does not satisfy the workspace-import contract.
    # Give this controlled fixture an explicit current-owner DACL so the tests
    # exercise journal recovery and ACL preservation rather than runner policy.
    api = native._api()
    with (
        api.parents(target) as parent,
        api.creation_attributes(directory=False) as attributes,
    ):
        handle = api.open_relative(
            parent,
            target.name,
            write=True,
            attributes=attributes,
            disposition=2,
        )
    try:
        data = ctypes.create_string_buffer(BEFORE)
        written = ctypes.c_uint32()
        api._require(
            api.kernel.WriteFile(
                handle, data, len(BEFORE), ctypes.byref(written), None
            )
        )
        if written.value != len(BEFORE):
            raise OSError("fixture source file write was incomplete")
    finally:
        api.kernel.CloseHandle(handle)
    return root, target


def pending(root):
    matches = list(root.glob(".thozha-journal-*/pending.json"))
    assert len(matches) == 1
    record = json.loads(matches[0].read_bytes())
    return matches[0], record


def recover(root):
    native.recover_file(str(root), "source.py", BEFORE, AFTER, patch_id=PATCH)


def install(root):
    native.replace_file(str(root), "source.py", BEFORE, AFTER, patch_id=PATCH)


def test_windows_snapshot_and_artifact_reads_are_bounded(workspace):
    root, target = workspace
    assert snapshot_files(str(root), ["source.py"]) == {"source.py": BEFORE}
    assert _read_regular_file_nofollow(str(root), "source.py", 100) == BEFORE
    with pytest.raises(CapabilityError, match="SNAPSHOT_LIMIT"):
        snapshot_files(str(root), ["source.py"], max_bytes=3)
    with pytest.raises(CapabilityError, match="QUOTA_FILE_SIZE"):
        _read_regular_file_nofollow(str(root), "source.py", 3)
    with pytest.raises(CapabilityError, match="INVALID_SNAPSHOT"):
        snapshot_files(str(root), ["source.py", "SOURCE.py"])
    assert target.read_bytes() == BEFORE


def test_windows_journal_install_and_rollback_preserve_identity_and_acl(workspace):
    root, target = workspace
    identity = target.stat().st_ino
    with native._Journal(str(root), "source.py", PATCH, BEFORE, AFTER) as journal:
        original_policy = journal.security(journal.open(target))
    install(root)
    assert target.read_bytes() == AFTER
    assert target.stat().st_ino != identity
    record_path, record = pending(root)
    assert (record_path.parent / record["backup"]).read_bytes() == BEFORE
    with native._Journal(str(root), "source.py", PATCH, BEFORE, AFTER) as journal:
        assert journal.security(journal.open(target)) == original_policy
    recover(root)
    recover(root)
    assert target.read_bytes() == BEFORE
    assert target.stat().st_ino == identity
    assert not record_path.exists()


@pytest.mark.parametrize(
    "point",
    [
        "after_original_acl_hardening",
        "before_original_rename",
        "after_original_rename",
        "before_stage_rename",
        "after_stage_rename",
    ],
)
def test_windows_crash_on_either_side_of_each_import_rename(
    workspace, monkeypatch, point
):
    root, target = workspace
    identity = target.stat().st_ino

    def crash(name):
        if name == point:
            raise SimulatedCrash(name)

    monkeypatch.setattr(native, "_checkpoint", crash)
    with pytest.raises(SimulatedCrash):
        install(root)
    record_path, _ = pending(root)
    monkeypatch.setattr(native, "_checkpoint", lambda name: None)
    native.recover_file(
        str(root), "source.py", BEFORE, AFTER, patch_id=PATCH, check_only=True
    )
    recover(root)
    recover(root)
    assert target.read_bytes() == BEFORE
    assert target.stat().st_ino == identity
    assert not record_path.exists()


@pytest.mark.parametrize(
    "point",
    [
        "before_rollback_stage_rename",
        "after_rollback_stage_rename",
        "before_restore_original",
        "after_restore_original",
    ],
)
def test_windows_recovery_itself_is_restartable(workspace, monkeypatch, point):
    root, target = workspace
    identity = target.stat().st_ino
    install(root)

    def crash(name):
        if name == point:
            raise SimulatedCrash(name)

    monkeypatch.setattr(native, "_checkpoint", crash)
    with pytest.raises(SimulatedCrash):
        recover(root)
    monkeypatch.setattr(native, "_checkpoint", lambda name: None)
    recover(root)
    recover(root)
    assert target.read_bytes() == BEFORE
    assert target.stat().st_ino == identity


def test_windows_concurrent_target_insertion_preserves_every_owner_byte(
    workspace, monkeypatch
):
    root, target = workspace

    def insert(name):
        if name == "after_original_rename":
            target.write_bytes(b"concurrent owner edit")

    monkeypatch.setattr(native, "_checkpoint", insert)
    with pytest.raises(CapabilityError):
        install(root)
    record_path, record = pending(root)
    with pytest.raises(CapabilityError, match="PATCH_RECOVERY_CONFLICT"):
        recover(root)
    assert target.read_bytes() == b"concurrent owner edit"
    assert (record_path.parent / record["backup"]).read_bytes() == BEFORE
    assert (record_path.parent / record["stage"]).read_bytes() == AFTER
    assert record_path.is_file()


def test_windows_same_bytes_on_different_owner_object_are_not_rolled_back(workspace):
    root, target = workspace
    install(root)
    record_path, record = pending(root)
    replacement = root / "owner-copy.tmp"
    replacement.write_bytes(AFTER)
    assert replacement.stat().st_ino != target.stat().st_ino
    os.replace(replacement, target)
    with pytest.raises(CapabilityError, match="PATCH_RECOVERY_CONFLICT"):
        recover(root)
    assert target.read_bytes() == AFTER
    assert (record_path.parent / record["backup"]).read_bytes() == BEFORE


def test_windows_changed_backup_is_preserved_even_after_commit(workspace):
    root, target = workspace
    install(root)
    record_path, record = pending(root)
    backup = record_path.parent / record["backup"]
    backup.write_bytes(b"owner changed recovery object")
    with pytest.raises(CapabilityError, match="PATCH_RECOVERY_CONFLICT"):
        native.finalize_file(str(root), "source.py", BEFORE, AFTER, patch_id=PATCH)
    assert target.read_bytes() == AFTER
    assert backup.read_bytes() == b"owner changed recovery object"
    assert record_path.exists()


def test_windows_owner_added_backup_stream_is_not_discarded(workspace):
    root, target = workspace
    install(root)
    record_path, record = pending(root)
    backup = record_path.parent / record["backup"]
    stream = str(backup) + ":owner-note"
    with open(stream, "wb") as output:
        output.write(b"owner metadata added after install")
    with pytest.raises(CapabilityError, match="PATCH_RECOVERY_CONFLICT"):
        native.finalize_file(str(root), "source.py", BEFORE, AFTER, patch_id=PATCH)
    assert target.read_bytes() == AFTER
    assert backup.read_bytes() == BEFORE
    with open(stream, "rb") as saved:
        assert saved.read() == b"owner metadata added after install"
    assert record_path.exists()


def test_windows_prejournal_ordinary_failure_discards_only_its_stage(
    workspace, monkeypatch
):
    root, target = workspace
    real_write = native._Journal.write

    def fail_after_write(journal, handle, data):
        real_write(journal, handle, data)
        raise OSError("disposable pre-journal failpoint")

    monkeypatch.setattr(native._Journal, "write", fail_after_write)
    with pytest.raises(CapabilityError):
        install(root)
    assert target.read_bytes() == BEFORE
    assert not list(root.glob(".thozha-journal-*/stage-*.bin"))
    assert not list(root.glob(".thozha-journal-*/pending.json"))


def test_windows_committed_cleanup_never_reopens_or_overwrites_owner_target(workspace):
    root, target = workspace
    install(root)
    record_path, _ = pending(root)
    target.write_bytes(b"later owner change")
    native.finalize_file(str(root), "source.py", BEFORE, AFTER, patch_id=PATCH)
    native.finalize_file(str(root), "source.py", BEFORE, AFTER, patch_id=PATCH)
    assert target.read_bytes() == b"later owner change"
    assert not record_path.exists()


def test_windows_hardlink_and_active_writer_refuse_before_replacement(workspace):
    root, target = workspace
    alias = root / "alias.py"
    os.link(target, alias)
    with pytest.raises(CapabilityError):
        install(root)
    with pytest.raises(CapabilityError):
        snapshot_files(str(root), ["source.py"])
    assert target.read_bytes() == BEFORE
    alias.unlink()
    with target.open("r+b"):
        with pytest.raises(CapabilityError):
            install(root)
    assert target.read_bytes() == BEFORE


def test_windows_junction_ancestor_does_not_read_or_mutate_outside(tmp_path):
    root, outside = tmp_path / "project", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "source.py").write_bytes(BEFORE)
    junction = root / "linked"
    subprocess.run(
        ["cmd", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
        check=True,
        capture_output=True,
    )
    try:
        with pytest.raises(CapabilityError):
            snapshot_files(str(root), ["linked/source.py"])
        with pytest.raises(CapabilityError):
            native.replace_file(
                str(root), "linked/source.py", BEFORE, AFTER, patch_id=PATCH
            )
        assert (outside / "source.py").read_bytes() == BEFORE
        assert sorted(path.name for path in outside.iterdir()) == ["source.py"]
    finally:
        junction.rmdir()


def test_windows_file_lock_serializes_real_processes(tmp_path):
    from openjarvis.security.private_files import ensure_private_directory

    root = tmp_path / "private"
    ensure_private_directory(root)
    lock, marker = root / "lock", tmp_path / "entered"
    script = (
        "import sys; from pathlib import Path; "
        "from openjarvis.tasks.windows_workspace_io import exclusive_lock; "
        "print('attempting', flush=True)\n"
        "with exclusive_lock(sys.argv[1]): Path(sys.argv[2]).write_text('acquired')\n"
    )
    process = None
    try:
        with native.exclusive_lock(str(lock)):
            process = subprocess.Popen(
                [sys.executable, "-c", script, str(lock), str(marker)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert process.stdout.readline().strip() == "attempting"
            time.sleep(0.1)
            assert not marker.exists()
            assert process.poll() is None
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, (stdout, stderr)
        assert marker.read_text() == "acquired"
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=10)


@pytest.mark.parametrize("cleanup_failure", [False, True])
def test_windows_registry_commits_before_native_cleanup(
    workspace, tmp_path, monkeypatch, cleanup_failure
):
    from openjarvis.tasks.supervisor import SupervisorStore
    from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

    root, target = workspace
    owner, objective = "device:" + "c" * 32, "Repair the explicitly selected file"
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    try:
        task = store.create_link_task(
            objective,
            capability_scope=["development"],
            idempotency_key="windows-journal-registry",
            owner_actor=owner,
        )
        task_id = task["task_id"]
        digest = hashlib.sha256(objective.encode()).hexdigest()
        store.start_link_task(
            task_id,
            objective_digest=digest,
            objective_text_digest=digest,
            capability_scope=["development"],
            idempotency_key=task["idempotency_key"],
        )
        registry = WorkspaceRegistry(store)
        registered = registry.register_for_task(
            task_id, owner, str(root), ["source.py"]
        )
        registry.mark_staged(task_id, registered["workspace_id"])
        patch = registry.build_patch(task_id, owner, lambda _path, **_kwargs: AFTER)
        approval_id, approval_digest = registry.request_patch_approval(
            task_id, owner, patch
        )
        store.mark_link_task_waiting_approval(task_id, approval_id)
        assert store.decide_approval(
            approval_id,
            decision="approve",
            expected_digest=approval_digest,
            task_id=task_id,
            actor=owner,
            nonce="native-windows-once",
        )
        approval = store.approval(approval_id)
        assert store.consume_approval(
            approval_id,
            task_id=task_id,
            operation=approval["operation"],
            target=approval["target"],
            arguments={
                "patch_id": patch["patch_id"],
                "workspace_id": patch["workspace_id"],
                "patch_sha256": patch["patch_sha256"],
            },
        )
        store.resume_link_task_after_approval(task_id, approval_id)
        original_recovery = registry._recover_incomplete_patch_import

        def cleanup(patch_id):
            row = store._db.execute(
                "SELECT state FROM workspace_patches WHERE patch_id=?", (patch_id,)
            ).fetchone()
            if cleanup_failure and row["state"] == "IMPORTED":
                raise OSError("disposable post-commit cleanup failpoint")
            return original_recovery(patch_id)

        monkeypatch.setattr(registry, "_recover_incomplete_patch_import", cleanup)
        result = registry.apply_approved_patch(
            task_id, owner, patch, approval_id=approval_id
        )
        assert result["patch_sha256"] == patch["patch_sha256"]
        assert target.read_bytes() == AFTER
        row = store._db.execute(
            "SELECT state,import_journal_json FROM workspace_patches WHERE patch_id=?",
            (patch["patch_id"],),
        ).fetchone()
        assert row["state"] == "IMPORTED"
        assert bool(row["import_journal_json"]) is cleanup_failure
        assert original_recovery(patch["patch_id"]) == "recovered"
        assert not list(root.glob(".thozha-journal-*/pending.json"))
        assert target.read_bytes() == AFTER
        assert any(
            event["event_type"] == "workspace.patch_applied"
            for event in store.events(task_id)
        )
    finally:
        store.close()
