"""Disposable owner-controlled SSH profiles for transport-double tests only."""

from __future__ import annotations

import hashlib
import json

from openjarvis.security.private_files import (
    delete_private_file,
    ensure_private_directory,
    read_private_bytes,
    write_private_bytes,
)
from openjarvis.tasks.remote_dev_worker import RemoteWorkerConfig


def make_worker_profile(directory, **overrides):
    """Return a real validated profile; synthetic keys never contact a worker."""
    ensure_private_directory(directory, parents=True)
    identity = directory / "fixture-key"
    pins = directory / "fixture-known-hosts"
    write_private_bytes(identity, b"synthetic private key; never authenticate\n")
    write_private_bytes(
        pins, b"worker.example.invalid ssh-ed25519 synthetic-test-pin\n"
    )
    values = {
        "identity_file": str(identity),
        "known_hosts_file": str(pins),
        "workspace_root": str(directory),
        "profile_version": 1,
        "host": "worker.example.invalid",
        "port": 2202,
        "ssh_user": "thozha_admin",
        "worker_path": "/usr/local/libexec/jarvis-dev-worker.py",
        "guest_workspace_root": "/workspace/thozha",
        "architecture": "x86_64",
        "worker_user": "codex",
        "expected_marker_sha256": hashlib.sha256(b"fixture-marker\n").hexdigest(),
        "host_only_sentinel_path": "/root/thozha-fixture-canary",
        **overrides,
    }
    path = directory / "worker-profile.json"
    write_private_bytes(path, json.dumps(values).encode("utf-8"))
    return path, RemoteWorkerConfig.load(path)


def replace_worker_fixture_bytes(path, data):
    """Rotate one disposable fixture file while retaining the private-file policy."""
    before = read_private_bytes(path, max_bytes=262144)
    assert delete_private_file(
        path, expected_sha256=hashlib.sha256(before).hexdigest(), max_bytes=262144
    )
    write_private_bytes(path, data)
