from __future__ import annotations

import hashlib
import json
import os
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier

import pytest

from openjarvis.security.private_files import (
    check_private_directory,
    check_private_file,
    ensure_private_directory,
)
from openjarvis.tasks.artifact_store import (
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactStore,
    ArtifactStoreError,
)

TASK = "a" * 32
DEVICE = "b" * 32
OTHER_DEVICE = "c" * 32


@pytest.fixture
def tmp_path(tmp_path):
    # The store's parent is private on both POSIX and actual Windows. Do not
    # repair the test runner's inherited ACL or treat chmod as a Windows ACL.
    root = tmp_path / "private-artifact-test"
    ensure_private_directory(root)
    return root


def make_export(files: dict[str, bytes]) -> dict:
    manifest = [
        {"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for name, data in sorted(files.items())
    ]
    encoded = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    return {
        "files": len(files),
        "bytes": sum(map(len, files.values())),
        "manifest_sha256": hashlib.sha256(encoded).hexdigest(),
        "file_manifest": manifest,
        "payloads": files,
    }


def test_retention_delete_is_exact_task_device_and_receipt_bound(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"api.py": b"value=1\n"})
        )
        assert store.retention_inventory(TASK, OTHER_DEVICE) == []
        assert store.delete_for_task(TASK, OTHER_DEVICE, expected_artifacts={}) == {
            "removed": [],
            "pending": [],
        }
        with pytest.raises(ArtifactIntegrityError):
            store.delete_for_task(TASK, DEVICE, expected_artifacts={})
        result = store.delete_for_task(
            TASK, DEVICE, expected_artifacts={item.artifact_id: item.archive_sha256}
        )
        assert result == {"removed": [item.artifact_id], "pending": []}
        assert store.delete_for_task(
            TASK, DEVICE, expected_artifacts={item.artifact_id: item.archive_sha256}
        ) == {"removed": [], "pending": []}


def test_retention_delete_preserves_changed_archive_and_index_for_retry(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"api.py": b"value=1\n"})
        )
        path = store.root / TASK / item.file_name
        original = path.read_bytes()
        path.write_bytes(b"owner changed this archive")
        result = store.delete_for_task(
            TASK, DEVICE, expected_artifacts={item.artifact_id: item.archive_sha256}
        )
        assert result == {"removed": [], "pending": [item.artifact_id]}
        assert len(store.retention_inventory(TASK, DEVICE)) == 1
        assert path.read_bytes() == b"owner changed this archive"
        path.write_bytes(original)
        assert store.delete_for_task(
            TASK, DEVICE, expected_artifacts={item.artifact_id: item.archive_sha256}
        )["removed"] == [item.artifact_id]


def test_retention_inventory_preserves_expired_receipt_until_explicit_delete(tmp_path):
    clock = [1_800_000_000.0]
    with ArtifactStore(
        tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: clock[0]
    ) as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"api.py": b"value=1\n"})
        )
        clock[0] += 8 * 86400
        assert store.retention_inventory(TASK, DEVICE) == [item]
        assert (store.root / TASK / item.file_name).exists()
        assert store.delete_for_task(
            TASK, DEVICE, expected_artifacts={item.artifact_id: item.archive_sha256}
        )["removed"] == [item.artifact_id]


def test_retention_delete_keeps_unindexed_owner_file(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"api.py": b"value=1\n"})
        )
        owner_file = store.root / TASK / "owner-note.txt"
        owner_file.write_bytes(b"keep")
        store.delete_for_task(
            TASK, DEVICE, expected_artifacts={item.artifact_id: item.archive_sha256}
        )
        assert owner_file.read_bytes() == b"keep"


def test_bundle_is_deterministic_and_download_integrity_verified(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        export = make_export(
            {"README.md": b"hello\n", "tests/test_app.py": b"assert True\n"}
        )
        first = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        second = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        assert first.artifact_id == second.artifact_id
        assert first.archive_sha256 == second.archive_sha256
        listed = store.list_for_task(TASK, DEVICE)
        assert len(listed) == 1
        item, data = store.download(TASK, DEVICE, first.artifact_id)
        assert item.archive_sha256 == hashlib.sha256(data).hexdigest()
        with zipfile.ZipFile(BytesIO(data)) as bundle:
            assert set(bundle.namelist()) == {
                "MANIFEST.json",
                "README.md",
                "tests/test_app.py",
            }
            manifest = json.loads(bundle.read("MANIFEST.json"))
            assert manifest["task_id"] == TASK
            assert manifest["manifest_sha256"] == export["manifest_sha256"]
            assert bundle.read("README.md") == b"hello\n"
        artifact_path = tmp_path / "artifacts" / TASK / first.file_name
        check_private_directory(tmp_path / "artifacts")
        check_private_file(artifact_path)
        if sys.platform != "win32":
            assert os.stat(tmp_path / "artifacts").st_mode & 0o777 == 0o700
            assert os.stat(artifact_path).st_mode & 0o777 == 0o600


def test_task_and_device_binding_prevents_cross_access(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        artifact = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"})
        )
        assert store.list_for_task(TASK, OTHER_DEVICE) == []
        with pytest.raises(ArtifactStoreError):
            store.download(TASK, OTHER_DEVICE, artifact.artifact_id)
        with pytest.raises(ArtifactStoreError):
            store.download("d" * 32, DEVICE, artifact.artifact_id)


def test_expired_archive_is_removed_and_not_downloadable(tmp_path):
    now = [1_000_000.0]
    with ArtifactStore(
        tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: now[0]
    ) as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"})
        )
        now[0] += 8 * 24 * 60 * 60
        assert store.list_for_task(TASK, DEVICE) == []
        with pytest.raises(ArtifactStoreError):
            store.download(TASK, DEVICE, item.artifact_id)


def test_expired_manifest_can_be_recreated_without_a_failed_retry(tmp_path):
    now = [1_000_000.0]
    export = make_export({"app.py": b"version one"})
    with ArtifactStore(
        tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: now[0]
    ) as store:
        first = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        first_path = tmp_path / "artifacts" / TASK / first.file_name
        assert first_path.is_file()
        now[0] += 8 * 24 * 60 * 60
        replacement = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        assert replacement.artifact_id == first.artifact_id
        assert replacement.archive_sha256 == first.archive_sha256
        assert store.download(TASK, DEVICE, replacement.artifact_id)[1]


def test_concurrent_idempotent_exports_do_not_delete_the_winning_archive(tmp_path):
    root = tmp_path / "artifacts"
    database = tmp_path / "store.db"
    first_store = ArtifactStore(root, database)
    second_store = ArtifactStore(root, database)
    export = make_export({"app.py": b"same authorized export"})
    start = Barrier(2)

    def create(store):
        start.wait(timeout=2)
        return store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(create, (first_store, second_store)))
        assert first.artifact_id == second.artifact_id
        artifact, data = first_store.download(TASK, DEVICE, first.artifact_id)
        assert artifact.archive_sha256 == hashlib.sha256(data).hexdigest()
        assert len(first_store.list_for_task(TASK, DEVICE)) == 1
    finally:
        first_store.close()
        second_store.close()


def test_store_startup_purges_expired_artifacts_for_unopened_tasks(tmp_path):
    now = [1_000_000.0]
    root = tmp_path / "artifacts"
    database = tmp_path / "store.db"
    with ArtifactStore(root, database, clock=lambda: now[0]) as store:
        expired = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"})
        )
        expired_path = root / TASK / expired.file_name
    now[0] += 8 * 24 * 60 * 60
    with ArtifactStore(root, database, clock=lambda: now[0]) as reopened:
        assert reopened.list_for_task(TASK, DEVICE) == []
        assert not expired_path.exists()


def test_invalid_paths_and_manifest_tampering_are_rejected(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        for bad in ("../escape", "/absolute", "a\\b", "", "dir//file"):
            with pytest.raises(ArtifactStoreError):
                store.create_bundle(
                    task_id=TASK, device_id=DEVICE, export=make_export({bad: b"x"})
                )
        invalid = make_export({"app.py": b"safe"})
        invalid["file_manifest"][0]["sha256"] = "0" * 64
        with pytest.raises(ArtifactStoreError):
            store.create_bundle(task_id=TASK, device_id=DEVICE, export=invalid)


def test_corrupted_archive_is_not_served(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"})
        )
        path = tmp_path / "artifacts" / TASK / item.file_name
        path.write_bytes(b"tampered")
        with pytest.raises(ArtifactStoreError):
            store.download(TASK, DEVICE, item.artifact_id)


def test_preexisting_task_directory_symlink_is_rejected_without_chmod(tmp_path):
    root = tmp_path / "artifacts"
    outside = tmp_path / "outside"
    outside.mkdir()
    os.chmod(outside, 0o755)
    with ArtifactStore(root, tmp_path / "store.db") as store:
        try:
            (root / TASK).symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if sys.platform == "win32" and exc.winerror == 1314:
                pytest.skip("this Windows account cannot create symbolic links")
            raise
        with pytest.raises(ArtifactStoreError):
            store.create_bundle(
                task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"})
            )
    if sys.platform != "win32":
        assert os.stat(outside).st_mode & 0o777 == 0o755


def test_store_default_honors_explicit_platform_state_root(tmp_path, monkeypatch):
    root = tmp_path / "state"
    monkeypatch.setenv("OPENJARVIS_HOME", str(root))
    with ArtifactStore() as store:
        assert store.root == root / "artifacts"
        assert store.db_path == root / "artifact_store.sqlite3"
        check_private_file(store.db_path, shared_write=True)


def test_complete_unindexed_archive_is_recovered_after_interrupted_publication(
    tmp_path,
):
    root, database = tmp_path / "artifacts", tmp_path / "store.db"
    export = make_export({"app.py": b"complete before commit"})
    with ArtifactStore(root, database) as store:
        first = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        path = root / TASK / first.file_name
        original_identity = path.stat().st_ino
        original_bytes = path.read_bytes()
        # Reproduce the durable state after flushing the ZIP but before the
        # publication transaction committed, then reopen an actual SQLite DB.
        store._db.execute("DELETE FROM task_artifacts")
    with ArtifactStore(root, database) as reopened:
        recovered = reopened.create_bundle(
            task_id=TASK, device_id=DEVICE, export=export
        )
        assert recovered.archive_sha256 == first.archive_sha256
        assert (
            reopened.download(TASK, DEVICE, recovered.artifact_id)[1] == original_bytes
        )
        assert path.stat().st_ino == original_identity


def test_incomplete_unindexed_archive_is_preserved_and_never_published(tmp_path):
    export = make_export({"app.py": b"authorized"})
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        item = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        path = store.root / TASK / item.file_name
        store._db.execute("DELETE FROM task_artifacts")
        path.write_bytes(b"partial archive")
        with pytest.raises(ArtifactIntegrityError, match="unindexed artifact"):
            store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        assert path.read_bytes() == b"partial archive"
        assert store.list_for_task(TASK, DEVICE) == []


def test_expiration_cleanup_failure_is_durable_and_never_served(tmp_path, monkeypatch):
    from openjarvis.tasks import artifact_store

    now = [1_000_000.0]
    export = make_export({"app.py": b"retry cleanup"})
    with ArtifactStore(
        tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: now[0]
    ) as store:
        item = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        path = store.root / TASK / item.file_name
        now[0] += 8 * 24 * 60 * 60
        original_delete = artifact_store.delete_private_file

        def unavailable(*args, **kwargs):
            raise PermissionError("file is held by another process")

        monkeypatch.setattr(artifact_store, "delete_private_file", unavailable)
        assert store.cleanup_expired() == 0
        assert store.list_for_task(TASK, DEVICE) == []
        assert path.is_file()
        assert (
            store._db.execute("SELECT COUNT(*) FROM task_artifacts").fetchone()[0] == 1
        )
        with pytest.raises(ArtifactNotFoundError):
            store.download(TASK, DEVICE, item.artifact_id)
        with pytest.raises(ArtifactStoreError, match="cleanup is pending"):
            store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        monkeypatch.setattr(artifact_store, "delete_private_file", original_delete)
        assert store.cleanup_expired() == 1
        assert not path.exists()
        assert (
            store._db.execute("SELECT COUNT(*) FROM task_artifacts").fetchone()[0] == 0
        )


def test_expiration_preserves_changed_file_for_review(tmp_path):
    now = [1_000_000.0]
    with ArtifactStore(
        tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: now[0]
    ) as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"x"})
        )
        path = store.root / TASK / item.file_name
        path.write_bytes(b"changed after export")
        now[0] += 8 * 24 * 60 * 60
        assert store.cleanup_expired() == 0
        assert path.read_bytes() == b"changed after export"
        assert store.list_for_task(TASK, DEVICE) == []
        assert (
            store._db.execute("SELECT COUNT(*) FROM task_artifacts").fetchone()[0] == 1
        )


def test_stored_file_name_cannot_escape_task_directory(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"x"})
        )
        store._db.execute("UPDATE task_artifacts SET file_name=?", ("../../store.db",))
        with pytest.raises(ArtifactIntegrityError, match="metadata"):
            store.download(TASK, DEVICE, item.artifact_id)


def test_hardlinked_artifact_is_not_served_or_deleted(tmp_path):
    now = [1_000_000.0]
    with ArtifactStore(
        tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: now[0]
    ) as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"x"})
        )
        path = store.root / TASK / item.file_name
        alias = tmp_path / "preserved.zip"
        os.link(path, alias)
        with pytest.raises(ArtifactIntegrityError):
            store.download(TASK, DEVICE, item.artifact_id)
        now[0] += 8 * 24 * 60 * 60
        assert store.cleanup_expired() == 0
        assert path.is_file() and alias.is_file()


def test_malformed_and_duplicate_manifest_entries_are_sanitized(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        for entries in ([42], [{"path": "app.py"}, {"path": "app.py"}]):
            export = make_export({"app.py": b"x"})
            if entries == [42]:
                export["file_manifest"] = entries
            else:
                export["file_manifest"] *= 2
            with pytest.raises(ArtifactStoreError):
                store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)


@pytest.mark.skipif(sys.platform != "win32", reason="actual Windows reparse rejection")
def test_windows_task_junction_is_refused_without_touching_target(tmp_path):
    import subprocess

    target = tmp_path / "outside"
    ensure_private_directory(target)
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        alias = store.root / TASK
        subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(alias), str(target)],
            check=True,
            capture_output=True,
        )
        try:
            with pytest.raises(ArtifactStoreError):
                store.create_bundle(
                    task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"x"})
                )
            assert list(target.iterdir()) == []
        finally:
            alias.rmdir()


@pytest.mark.skipif(
    sys.platform != "win32", reason="actual NTFS alternate stream preservation"
)
def test_windows_expiration_preserves_unaccounted_alternate_stream(tmp_path):
    now = [1_000_000.0]
    with ArtifactStore(
        tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: now[0]
    ) as store:
        item = store.create_bundle(
            task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"x"})
        )
        path = store.root / TASK / item.file_name
        with open(str(path) + ":notes", "wb") as stream:
            stream.write(b"preserve for review")
        now[0] += 8 * 24 * 60 * 60
        assert store.cleanup_expired() == 0
        assert store.list_for_task(TASK, DEVICE) == []
        with open(str(path) + ":notes", "rb") as stream:
            assert stream.read() == b"preserve for review"
