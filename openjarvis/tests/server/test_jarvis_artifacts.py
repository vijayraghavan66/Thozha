from __future__ import annotations

import hashlib
import json
import zipfile
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import supervisor_routes as routes
from openjarvis.tasks.artifact_store import ArtifactStore
from openjarvis.tasks.supervisor import SupervisorStore

DEVICE = "b" * 32


@pytest.fixture
def task_store(tmp_path):
    # Exercise the real canonical owner lookup, including matching task/run
    # ownership. This is disposable completed-state setup, not execution proof.
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    run = store.create_link_task("Disposable artifact route fixture", capability_scope=["development"],
        idempotency_key="artifact-fixture-123456", owner_actor=f"device:{DEVICE}")
    task_id = run["task_id"]
    with store._tx() as db:
        db.execute("UPDATE tasks SET state='COMPLETED' WHERE id=?", (task_id,))
        db.execute("UPDATE link_task_runs SET status='COMPLETED' WHERE task_id=?", (task_id,))
    yield store, task_id
    store.close()


def export(files):
    manifest = [{"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()} for path, data in sorted(files.items())]
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return {"files": len(files), "bytes": sum(map(len, files.values())), "manifest_sha256": hashlib.sha256(encoded).hexdigest(), "file_manifest": manifest, "payloads": files}


def test_artifact_api_requires_task_owner_and_delivers_verified_zip(tmp_path, monkeypatch, task_store):
    supervisor, task_id = task_store
    store = ArtifactStore(tmp_path / "archives", tmp_path / "archives.db")
    files = {"README.md": b"hello", "src/app.py": b"print('ok')"}
    artifact = store.create_bundle(task_id=task_id, device_id=DEVICE, export=export(files))
    monkeypatch.setattr(routes, "_device_actor", lambda request: DEVICE)
    monkeypatch.setattr(routes, "get_supervisor_store", lambda: supervisor)
    monkeypatch.setattr(routes, "_artifact_store", lambda: store)
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    listed = client.get(f"/v1/jarvis/tasks/{task_id}/artifacts")
    assert listed.status_code == 200
    assert listed.json()["artifacts"][0]["archive_sha256"] == artifact.archive_sha256
    response = client.get(f"/v1/jarvis/tasks/{task_id}/artifacts/{artifact.artifact_id}/download")
    assert response.status_code == 200
    assert response.headers["x-content-sha256"] == hashlib.sha256(response.content).hexdigest()
    with zipfile.ZipFile(BytesIO(response.content)) as bundle:
        assert bundle.read("src/app.py") == files["src/app.py"]
    store.close()


def test_artifact_api_hides_other_device_tasks_and_incomplete_tasks(tmp_path, monkeypatch, task_store):
    supervisor, task_id = task_store
    store = ArtifactStore(tmp_path / "archives", tmp_path / "archives.db")
    monkeypatch.setattr(routes, "_device_actor", lambda request: "c" * 32)
    monkeypatch.setattr(routes, "get_supervisor_store", lambda: supervisor)
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    assert client.get(f"/v1/jarvis/tasks/{task_id}/artifacts").status_code == 404
    monkeypatch.setattr(routes, "_device_actor", lambda request: DEVICE)
    with supervisor._tx() as db:
        db.execute("UPDATE tasks SET state='RUNNING' WHERE id=?", (task_id,))
    assert client.get(f"/v1/jarvis/tasks/{task_id}/artifacts").status_code == 409
    store.close()


def test_artifact_api_refuses_disagreeing_task_and_run_owners(monkeypatch, task_store):
    supervisor, task_id = task_store
    monkeypatch.setattr(routes, "_device_actor", lambda request: DEVICE)
    monkeypatch.setattr(routes, "get_supervisor_store", lambda: supervisor)
    with supervisor._tx() as db:
        db.execute("UPDATE link_task_runs SET owner_actor=? WHERE task_id=?", ("device:" + "c" * 32, task_id))
    app = FastAPI()
    app.include_router(routes.router)
    assert TestClient(app).get(f"/v1/jarvis/tasks/{task_id}/artifacts").status_code == 404
