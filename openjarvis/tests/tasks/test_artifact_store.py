from __future__ import annotations

import hashlib
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier

import pytest

from openjarvis.tasks.artifact_store import ArtifactStore, ArtifactStoreError

TASK = "a" * 32
DEVICE = "b" * 32
OTHER_DEVICE = "c" * 32


def make_export(files: dict[str, bytes]) -> dict:
    manifest = [
        {"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for name, data in sorted(files.items())
    ]
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return {
        "files": len(files),
        "bytes": sum(map(len, files.values())),
        "manifest_sha256": hashlib.sha256(encoded).hexdigest(),
        "file_manifest": manifest,
        "payloads": files,
    }


def test_bundle_is_deterministic_and_download_integrity_verified(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        export = make_export({"README.md": b"hello\n", "tests/test_app.py": b"assert True\n"})
        first = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        second = store.create_bundle(task_id=TASK, device_id=DEVICE, export=export)
        assert first.artifact_id == second.artifact_id
        assert first.archive_sha256 == second.archive_sha256
        listed = store.list_for_task(TASK, DEVICE)
        assert len(listed) == 1
        item, data = store.download(TASK, DEVICE, first.artifact_id)
        assert item.archive_sha256 == hashlib.sha256(data).hexdigest()
        with zipfile.ZipFile(BytesIO(data)) as bundle:
            assert set(bundle.namelist()) == {"MANIFEST.json", "README.md", "tests/test_app.py"}
            manifest = json.loads(bundle.read("MANIFEST.json"))
            assert manifest["task_id"] == TASK
            assert manifest["manifest_sha256"] == export["manifest_sha256"]
            assert bundle.read("README.md") == b"hello\n"
        assert os.stat(tmp_path / "artifacts").st_mode & 0o777 == 0o700
        artifact_path = tmp_path / "artifacts" / TASK / first.file_name
        assert os.stat(artifact_path).st_mode & 0o777 == 0o600


def test_task_and_device_binding_prevents_cross_access(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        artifact = store.create_bundle(task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"}))
        assert store.list_for_task(TASK, OTHER_DEVICE) == []
        with pytest.raises(ArtifactStoreError):
            store.download(TASK, OTHER_DEVICE, artifact.artifact_id)
        with pytest.raises(ArtifactStoreError):
            store.download("d" * 32, DEVICE, artifact.artifact_id)


def test_expired_archive_is_removed_and_not_downloadable(tmp_path):
    now = [1_000_000.0]
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db", clock=lambda: now[0]) as store:
        item = store.create_bundle(task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"}))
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
                store.create_bundle(task_id=TASK, device_id=DEVICE, export=make_export({bad: b"x"}))
        invalid = make_export({"app.py": b"safe"})
        invalid["file_manifest"][0]["sha256"] = "0" * 64
        with pytest.raises(ArtifactStoreError):
            store.create_bundle(task_id=TASK, device_id=DEVICE, export=invalid)


def test_corrupted_archive_is_not_served(tmp_path):
    with ArtifactStore(tmp_path / "artifacts", tmp_path / "store.db") as store:
        item = store.create_bundle(task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"}))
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
        (root / TASK).symlink_to(outside, target_is_directory=True)
        with pytest.raises(ArtifactStoreError):
            store.create_bundle(task_id=TASK, device_id=DEVICE, export=make_export({"app.py": b"pass"}))
    assert os.stat(outside).st_mode & 0o777 == 0o755
