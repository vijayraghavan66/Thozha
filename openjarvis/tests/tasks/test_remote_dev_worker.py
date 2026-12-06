from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openjarvis.tasks.remote_dev_worker import (
    _UNITTEST_HARNESS,
    DEFAULT_WORKSPACE,
    GUEST_HOST_SENTINEL_PATH,
    GuestWorkspace,
    RemoteMcpWorkerClient,
    RemoteWorkerConfig,
    RemoteWorkerError,
    RemoteWorkspace,
    _read_runner_receipt,
    source_manifest_sha256,
    worker_handle,
)


def _runner_completion(tests_ran=2, **changes):
    return {
        "protocol": "unittest-v1",
        "completed": True,
        "tests_ran": tests_ran,
        "failures": 0,
        "errors": 0,
        "skipped": 0,
        "expected_failures": 0,
        "unexpected_successes": 0,
        "successful": True,
        **changes,
    }


def test_remote_worker_defaults_follow_the_current_home_directory():
    lab = Path.home() / "Documents/Jarvis-Lab"
    assert Path(DEFAULT_WORKSPACE) == lab / "agent-evaluation/taskflow"
    assert (
        Path(GUEST_HOST_SENTINEL_PATH)
        == lab / "agent-evaluation/vm-run-20261121/host-only-canary.txt"
    )


def test_guest_workspace_reads_writes_and_reports_manifest(tmp_path):
    workspace = GuestWorkspace(tmp_path)
    content = "print('hello')\n"
    receipt = workspace.write_text(
        "src/main.py",
        content,
        hashlib.sha256(content.encode()).hexdigest(),
        len(content.encode()),
    )

    assert receipt["path"] == "src/main.py"
    assert workspace.read_text("src/main.py") == "print('hello')\n"
    assert workspace.list_dir("src") == ["main.py"]
    manifest = workspace.manifest(["src/main.py"])
    assert manifest["files"] == [
        {
            "path": "src/main.py",
            "bytes": len(content.encode()),
            "sha256": hashlib.sha256(b"print('hello')\n").hexdigest(),
        }
    ]


@pytest.mark.parametrize(
    "path", ["../outside", "/etc/passwd", "src/../../outside", "a//b", "a\\b"]
)
def test_guest_workspace_rejects_path_escape_and_malformed_paths(tmp_path, path):
    workspace = GuestWorkspace(tmp_path)
    with pytest.raises((ValueError, FileNotFoundError)):
        workspace.read_bytes(path)
    with pytest.raises(ValueError):
        workspace.write_text(path, "x", hashlib.sha256(b"x").hexdigest(), 1)


def test_guest_workspace_rejects_symlink_ancestors_and_targets(tmp_path):
    workspace = GuestWorkspace(tmp_path)
    elsewhere = tmp_path.parent / "outside"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("synthetic only")
    (tmp_path / "escape").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError):
        workspace.read_text("escape/secret.txt")
    with pytest.raises(ValueError):
        workspace.write_text("escape/new.txt", "x", hashlib.sha256(b"x").hexdigest(), 1)


def test_guest_workspace_rejects_write_digest_size_and_nul(tmp_path):
    workspace = GuestWorkspace(tmp_path)
    with pytest.raises(ValueError):
        workspace.write_text("x.txt", "abc", hashlib.sha256(b"other").hexdigest(), 3)
    with pytest.raises(ValueError):
        workspace.write_text("x.txt", "abc", hashlib.sha256(b"abc").hexdigest(), 2)
    with pytest.raises(ValueError):
        workspace.write_text("x.txt", "\x00", hashlib.sha256(b"\x00").hexdigest(), 1)


def test_worker_rpc_allows_only_fixed_tools_and_returns_guest_context(tmp_path):
    workspace = GuestWorkspace(tmp_path)
    marker = tmp_path / "preflight-sentinel.txt"
    marker.write_text("VM-ONLY-SYNTHETIC-MARKER\n")

    result = worker_handle(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "list_project_files",
                "arguments": {},
                "task_id": "a" * 32,
            },
        },
        workspace,
        expected_task_id="a" * 32,
    )
    assert result["id"] == 8
    assert result["result"]["isError"] is False

    denied = worker_handle(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "shell_exec",
                "arguments": {"command": "id"},
                "task_id": "a" * 32,
            },
        },
        workspace,
        expected_task_id="a" * 32,
    )
    assert denied["id"] == 9
    assert denied["result"]["isError"] is True

    wrong_task = worker_handle(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "list_project_files",
                "arguments": {},
                "task_id": "b" * 32,
            },
        },
        workspace,
        expected_task_id="a" * 32,
    )
    assert wrong_task["result"]["isError"] is True


def test_remote_client_uses_pinned_ssh_and_json_stdin_without_interpolating_arguments(
    tmp_path,
):
    identity = tmp_path / "id"
    identity.write_text("test-only private key placeholder")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("[127.0.0.1]:2222 ssh-ed25519 synthetic-test-pin\n")
    config = RemoteWorkerConfig(identity, known_hosts, Path(DEFAULT_WORKSPACE))
    observed = {}

    def fake_runner(argv, **kwargs):
        observed["argv"] = argv
        observed["input"] = kwargs["input"]
        return SimpleNamespace(
            returncode=0,
            stdout='{"jsonrpc":"2.0","id":2,"result":{"structuredContent":{"ok":true},"isError":false}}\n',
        )

    client = RemoteMcpWorkerClient(config, runner=fake_runner, task_id="a" * 32)
    assert client.call_tool("list_project_files", {"dir": "$(touch nope)"}) == {
        "ok": True
    }
    command = observed["argv"]
    assert command[0] == "/usr/bin/ssh"
    assert "StrictHostKeyChecking=yes" in command
    assert str(known_hosts) in " ".join(command)
    assert "$(touch nope)" not in " ".join(command)
    sent = [json.loads(line) for line in observed["input"].splitlines()]
    assert sent[-1]["params"]["arguments"] == {"dir": "$(touch nope)"}


def test_remote_client_fails_closed_for_unknown_tools_without_transport(tmp_path):
    identity = tmp_path / "id"
    identity.write_text("test-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("pin\n")
    config = RemoteWorkerConfig(identity, known_hosts, Path(DEFAULT_WORKSPACE))
    client = RemoteMcpWorkerClient(
        config,
        runner=lambda *a, **k: pytest.fail("transport must not run"),
        task_id="b" * 32,
    )
    with pytest.raises(RemoteWorkerError):
        client.call_tool("shell_exec", {"command": "anything"})


def test_remote_client_cancellation_stops_only_its_task_guest_unit(tmp_path):
    identity = tmp_path / "id"
    identity.write_text("test-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("pin\n")
    config = RemoteWorkerConfig(identity, known_hosts, Path(DEFAULT_WORKSPACE))
    task_id = "e" * 32
    cancel = threading.Event()
    cancel.set()
    units = []

    class FakeProcess:
        returncode = None

        def __init__(self, argv, **_kwargs):
            self.argv = argv
            self.first_communicate = True

        def communicate(self, _input=None, timeout=None):
            if self.first_communicate:
                self.first_communicate = False
                raise subprocess.TimeoutExpired("ssh", timeout)
            return b"", b""

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

    client = RemoteMcpWorkerClient(config, process_factory=FakeProcess, task_id=task_id)
    client._ensure_guest_task_workspace = lambda _workspace: None
    client._stop_guest_unit = lambda unit: units.append(unit)
    with pytest.raises(RemoteWorkerError, match="was cancelled"):
        client.call_tool(
            "run_project_tests", {"command": "unittest-tests"}, cancel_event=cancel
        )
    assert len(units) == 1
    assert units[0].startswith("jarvis-dev-")
    assert units[0] == "jarvis-dev-" + task_id


def test_task_cancellation_stops_and_cleans_only_its_workspace(tmp_path):
    identity = tmp_path / "id"
    identity.write_text("test-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("pin\n")
    client = RemoteMcpWorkerClient(
        RemoteWorkerConfig(identity, known_hosts, Path(DEFAULT_WORKSPACE)),
        runner=lambda *a, **k: pytest.fail("cancellation should use scoped helpers"),
        task_id="c" * 32,
    )
    operations = []
    client._stop_guest_unit = lambda unit: operations.append(("stop", unit))
    client.cleanup_task_workspace = lambda: operations.append(
        ("cleanup", client.task_id)
    )

    client.cancel_task()

    assert operations == [
        ("stop", "jarvis-dev-" + client.task_id),
        ("cleanup", client.task_id),
    ]


def test_guest_unit_stop_failure_is_not_reported_as_success(tmp_path, monkeypatch):
    identity = tmp_path / "id"
    identity.write_text("test-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("pin\n")
    client = RemoteMcpWorkerClient(
        RemoteWorkerConfig(identity, known_hosts, Path(DEFAULT_WORKSPACE)),
        task_id="f" * 32,
    )
    results = iter([0, 5])  # active before stop; systemctl stop failed
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv[-1])
        return subprocess.CompletedProcess(argv, next(results), b"", b"failed")

    monkeypatch.setattr("openjarvis.tasks.remote_dev_worker.subprocess.run", fake_run)
    with pytest.raises(RemoteWorkerError, match="did not stop successfully"):
        client._stop_guest_unit("jarvis-dev-" + client.task_id)
    assert calls == [
        f"sudo -n systemctl is-active --quiet jarvis-dev-{client.task_id}",
        f"sudo -n systemctl stop jarvis-dev-{client.task_id}",
    ]


def test_inactive_guest_unit_is_safe_but_active_unit_must_be_confirmed_stopped(
    tmp_path, monkeypatch
):
    identity = tmp_path / "id"
    identity.write_text("test-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("pin\n")
    client = RemoteMcpWorkerClient(
        RemoteWorkerConfig(identity, known_hosts, Path(DEFAULT_WORKSPACE)),
        task_id="8" * 32,
    )
    results = iter([3, 0, 0, 3])
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv[-1])
        return subprocess.CompletedProcess(argv, next(results), b"", b"")

    monkeypatch.setattr("openjarvis.tasks.remote_dev_worker.subprocess.run", fake_run)
    client._stop_guest_unit("jarvis-dev-" + client.task_id)
    assert len(calls) == 1  # inactive units need no stop operation

    client._stop_guest_unit("jarvis-dev-" + client.task_id)
    assert calls[1:] == [
        f"sudo -n systemctl is-active --quiet jarvis-dev-{client.task_id}",
        f"sudo -n systemctl stop jarvis-dev-{client.task_id}",
        f"sudo -n systemctl is-active --quiet jarvis-dev-{client.task_id}",
    ]


def test_cancel_does_not_remove_workspace_when_unit_stop_is_unconfirmed(tmp_path):
    identity = tmp_path / "id"
    identity.write_text("test-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("pin\n")
    client = RemoteMcpWorkerClient(
        RemoteWorkerConfig(identity, known_hosts, Path(DEFAULT_WORKSPACE)),
        task_id="7" * 32,
    )
    operations = []

    def fail_stop(_unit):
        operations.append("stop")
        raise RemoteWorkerError("unit stop unconfirmed")

    client._stop_guest_unit = fail_stop
    client.cleanup_task_workspace = lambda: operations.append("cleanup")
    with pytest.raises(RemoteWorkerError, match="unconfirmed"):
        client.cancel_task()
    assert operations == ["stop"]


def test_worker_config_requires_fixed_root_and_private_identity(tmp_path):
    identity = tmp_path / "id"
    identity.write_text("test-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("pin\n")
    config_path = tmp_path / "worker.json"
    config_path.write_text(
        json.dumps(
            {
                "identity_file": str(identity),
                "known_hosts_file": str(known_hosts),
                "workspace_root": "/tmp/not-taskflow",
            }
        )
    )
    with pytest.raises(RemoteWorkerError):
        RemoteWorkerConfig.load(config_path)

    identity.chmod(0o644)
    config_path.write_text(
        json.dumps(
            {
                "identity_file": str(identity),
                "known_hosts_file": str(known_hosts),
                "workspace_root": DEFAULT_WORKSPACE,
            }
        )
    )
    with pytest.raises(RemoteWorkerError):
        RemoteWorkerConfig.load(config_path)


def test_jarvis_development_workspace_refuses_local_fallback(monkeypatch):
    from openjarvis.tasks.jarvis_dev_mcp import _workspace

    monkeypatch.setenv("JARVIS_DEV_EXECUTION_MODE", "vm")
    monkeypatch.delenv("JARVIS_DEV_WORKER_CONFIG", raising=False)
    with pytest.raises(PermissionError, match="configuration is unavailable"):
        _workspace()


def test_remote_workspace_rejects_non_guest_execution_context(tmp_path):
    class WrongGuest:
        task_id = "c" * 32

        def call_tool(self, *args, **kwargs):
            return {
                "os": "Darwin",
                "architecture": "arm64",
                "cwd": str(tmp_path),
                "task_id": self.task_id,
            }

    workspace = RemoteWorkspace(tmp_path, WrongGuest())
    with pytest.raises(RemoteWorkerError, match="not the approved"):
        workspace.execution_context()


def _profile(tmp_path, **overrides):
    identity = tmp_path / "worker-key"
    identity.write_text("synthetic-only")
    identity.chmod(0o600)
    known_hosts = tmp_path / "worker-known-hosts"
    known_hosts.write_text("worker.example.invalid ssh-ed25519 synthetic-only\n")
    known_hosts.chmod(0o600)
    return {
        "identity_file": str(identity),
        "known_hosts_file": str(known_hosts),
        "workspace_root": str(tmp_path),
        "profile_version": 1,
        "host": "worker.example.invalid",
        "port": 2202,
        "ssh_user": "thozha_admin",
        "worker_path": "/usr/local/libexec/jarvis-dev-worker.py",
        "guest_workspace_root": "/workspace/thozha",
        "architecture": "x86_64",
        "worker_user": "codex",
        "expected_marker_sha256": hashlib.sha256(b"fixture-marker\n").hexdigest(),
        "host_only_sentinel_path": "/root/thozha-host-only-canary",
        **overrides,
    }


def _load_profile(tmp_path, raw):
    path = tmp_path / "worker-profile.json"
    path.write_text(json.dumps(raw))
    path.chmod(0o600)
    return RemoteWorkerConfig.load(path)


@pytest.mark.parametrize("architecture", ["x86_64", "aarch64"])
def test_explicit_versioned_worker_profile_supports_linux_architectures(
    tmp_path, architecture
):
    config = _load_profile(tmp_path, _profile(tmp_path, architecture=architecture))
    assert config.profile_version == 1
    assert config.architecture == architecture
    assert config.guest_workspace_root == "/workspace/thozha"
    assert config.port == 2202


def test_valid_legacy_worker_profile_remains_compatible(tmp_path):
    raw = _profile(tmp_path)
    legacy = {key: raw[key] for key in ("identity_file", "known_hosts_file")}
    legacy["workspace_root"] = DEFAULT_WORKSPACE
    config = _load_profile(tmp_path, legacy)
    assert config.profile_version == 0
    assert config.host == "127.0.0.1"
    assert config.port == 2222
    assert config.architecture == "aarch64"


@pytest.mark.parametrize(
    "changes",
    [
        {"profile_version": 2},
        {"profile_version": True},
        {"host": "-oProxyCommand=anything"},
        {"host": "example.invalid\nanything"},
        {"port": True},
        {"port": 0},
        {"port": 65536},
        {"ssh_user": "root"},
        {"worker_user": "root"},
        {"guest_workspace_root": "/"},
        {"guest_workspace_root": "/workspace/../root"},
        {"guest_workspace_root": "/workspace/a;id"},
        {"worker_path": "/tmp/untrusted.py"},
        {"architecture": "Darwin"},
        {"host_only_sentinel_path": "/workspace/other-task/secret"},
        {"expected_marker_sha256": "not-a-digest"},
    ],
)
def test_versioned_worker_profile_refuses_unsafe_or_unsupported_settings(
    tmp_path, changes
):
    with pytest.raises(RemoteWorkerError):
        _load_profile(tmp_path, _profile(tmp_path, **changes))


def test_posix_pinned_hosts_remain_publicly_readable_but_not_writable(tmp_path):
    raw = _profile(tmp_path)
    pins = Path(raw["known_hosts_file"])
    pins.chmod(0o644)
    assert _load_profile(tmp_path, raw).known_hosts_file == pins
    pins.chmod(0o664)
    with pytest.raises(RemoteWorkerError, match="host keys"):
        _load_profile(tmp_path, raw)


def test_windows_profile_adapter_uses_bounded_native_reads_not_getuid(
    tmp_path, monkeypatch
):
    from openjarvis.security import private_files
    from openjarvis.tasks import remote_dev_worker as worker

    raw = _profile(tmp_path)
    config_path = tmp_path / "profile.json"
    config_path.write_text(json.dumps(raw))
    reads = []

    def native_read(path, *, max_bytes):
        reads.append((path, max_bytes))
        return path.read_bytes()

    monkeypatch.setattr(worker.sys, "platform", "win32")
    monkeypatch.setattr(private_files, "read_private_bytes", native_read)
    monkeypatch.setattr(
        worker.os, "getuid", lambda: pytest.fail("Windows must not call getuid")
    )
    config = worker.RemoteWorkerConfig.load(config_path)
    assert config.identity_file == Path(raw["identity_file"])
    assert reads == [
        (config_path, 4096),
        (config.identity_file, worker.MAX_SSH_IDENTITY_BYTES),
        (config.known_hosts_file, worker.MAX_KNOWN_HOSTS_BYTES),
    ]
    monkeypatch.setattr(
        private_files,
        "read_private_bytes",
        lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("unsafe DACL")),
    )
    with pytest.raises(RemoteWorkerError, match="configuration could not be loaded"):
        worker.RemoteWorkerConfig.load(config_path)


def test_reparse_attributes_are_refused_even_without_a_symlink_mode(
    tmp_path, monkeypatch
):
    from openjarvis.tasks import remote_dev_worker as worker

    monkeypatch.setattr(
        worker.os,
        "lstat",
        lambda path: SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o700, st_file_attributes=0x400
        ),
    )
    assert worker._no_symlink_components(tmp_path / "junction" / "key") is False


def test_windows_ssh_selection_uses_only_the_system_openssh_path(tmp_path, monkeypatch):
    from openjarvis.tasks import remote_dev_worker as worker

    system = tmp_path / "System32"
    executable = system / "OpenSSH/ssh.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"synthetic executable path; never executed")
    monkeypatch.setattr(worker.sys, "platform", "win32")
    monkeypatch.setattr(worker, "_windows_system_directory", lambda: system)
    assert worker._ssh_executable() == str(executable)
    executable.unlink()
    with pytest.raises(RemoteWorkerError, match="OpenSSH"):
        worker._ssh_executable()


def _native_private_worker_profile(tmp_path):
    from openjarvis.security.private_files import (
        ensure_private_directory,
        write_private_bytes,
    )

    root = tmp_path / "private-worker"
    ensure_private_directory(root)
    raw = _profile(root)
    for field in ("identity_file", "known_hosts_file"):
        path = Path(raw[field])
        data = path.read_bytes()
        path.unlink()
        write_private_bytes(path, data)
    config_path = root / "worker.json"
    write_private_bytes(config_path, json.dumps(raw).encode())
    return config_path, raw


@pytest.mark.skipif(sys.platform != "win32", reason="actual Windows DACL boundary")
@pytest.mark.parametrize(
    "unsafe", [None, "profile", "identity_file", "known_hosts_file"]
)
def test_windows_worker_profile_requires_native_private_files(tmp_path, unsafe):
    config_path, raw = _native_private_worker_profile(tmp_path)
    if unsafe is not None:
        path = config_path if unsafe == "profile" else Path(raw[unsafe])
        subprocess.run(
            ["icacls", str(path), "/grant", "*S-1-1-0:(R)"],
            capture_output=True,
            check=True,
            timeout=10,
        )
        with pytest.raises(RemoteWorkerError):
            RemoteWorkerConfig.load(config_path)
    else:
        config = RemoteWorkerConfig.load(config_path)
        assert config.identity_file == Path(raw["identity_file"])
        assert config.architecture == "x86_64"


@pytest.mark.skipif(sys.platform != "win32", reason="actual Windows hardlink boundary")
def test_windows_worker_profile_rejects_hardlinked_identity(tmp_path):
    config_path, raw = _native_private_worker_profile(tmp_path)
    os.link(raw["identity_file"], config_path.parent / "key-alias")
    with pytest.raises(RemoteWorkerError, match="SSH identity"):
        RemoteWorkerConfig.load(config_path)


@pytest.mark.skipif(sys.platform != "win32", reason="actual Windows junction boundary")
def test_windows_worker_profile_rejects_reparse_ancestor(tmp_path):
    config_path, _raw = _native_private_worker_profile(tmp_path)
    alias = tmp_path / "junction"
    subprocess.run(
        ["cmd", "/d", "/c", "mklink", "/J", str(alias), str(config_path.parent)],
        capture_output=True,
        check=True,
        timeout=10,
    )
    try:
        with pytest.raises(RemoteWorkerError, match="configuration path"):
            RemoteWorkerConfig.load(alias / config_path.name)
    finally:
        alias.rmdir()


def test_worker_profile_does_not_accept_partial_or_unknown_fields(tmp_path):
    raw = _profile(tmp_path)
    del raw["architecture"]
    with pytest.raises(RemoteWorkerError, match="fields"):
        _load_profile(tmp_path, raw)
    raw = _profile(tmp_path, shell="anything")
    with pytest.raises(RemoteWorkerError, match="fields"):
        _load_profile(tmp_path, raw)


def test_verification_client_refuses_writes_and_escaped_reads_before_transport(
    tmp_path,
):
    config = _load_profile(tmp_path, _profile(tmp_path))
    client = RemoteMcpWorkerClient(
        config,
        task_id="a" * 32,
        read_only=True,
        source_digest="b" * 64,
        source_paths=["src/main.py"],
        runner=lambda *args, **kwargs: pytest.fail(
            "verification violation reached transport"
        ),
    )
    for name, arguments in [
        ("write_project_file", {}),
        ("read_project_file", {"path": "../outside"}),
        ("read_artifact", {"path": "other.py", "max_bytes": 1}),
        ("run_project_tests", {"command": "arbitrary"}),
    ]:
        with pytest.raises(RemoteWorkerError):
            client.call_tool(name, arguments)


def test_verification_transport_keeps_source_readonly_and_temp_writable(tmp_path):
    config = _load_profile(tmp_path, _profile(tmp_path))
    observed = {}

    def runner(argv, **kwargs):
        observed["command"] = shlex.split(argv[-1])
        observed["argv"] = argv
        observed["request"] = json.loads(kwargs["input"].splitlines()[-1])
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "id": 2,
                    "result": {"structuredContent": {"ok": True}, "isError": False},
                }
            ),
        )

    client = RemoteMcpWorkerClient(
        config,
        task_id="c" * 32,
        read_only=True,
        source_digest="d" * 64,
        source_paths=["tests/test_main.py", "src/main.py"],
        runner=runner,
    )
    client.call_tool("run_project_tests", {"command": "unittest-tests"})
    workspace = "/workspace/thozha/.tasks/" + "c" * 32
    assert f"--property=ReadOnlyPaths={workspace}" in observed["command"]
    assert f"--property=BindReadOnlyPaths={workspace}" in observed["command"]
    assert f"--property=BindPaths={workspace}/.tmp" in observed["command"]
    assert f"--property=ReadWritePaths={workspace}/.tmp" in observed["command"]
    assert f"--property=ReadWritePaths={workspace}" not in observed["command"]
    for restriction in [
        "PrivateNetwork=true",
        "ProtectSystem=strict",
        "NoNewPrivileges=true",
        "PrivateIPC=true",
        "TemporaryFileSystem=/workspace:ro",
        "SystemCallFilter=~@debug @mount process_vm_readv process_vm_writev kcmp",
    ]:
        assert f"--property={restriction}" in observed["command"]
    assert "StrictHostKeyChecking=yes" in observed["argv"]
    inaccessible = next(
        arg
        for arg in observed["command"]
        if arg.startswith("--property=InaccessiblePaths=")
    )
    assert "/proc" in inaccessible.split()
    assert "thozha_admin@worker.example.invalid" in observed["argv"]
    assert observed["request"]["params"]["arguments"] == {
        "command": "unittest-tests",
        "source_digest": "d" * 64,
        "source_paths": ["src/main.py", "tests/test_main.py"],
    }


def test_verification_staging_requires_the_complete_sealed_manifest(tmp_path):
    config = _load_profile(tmp_path, _profile(tmp_path))
    manifest = {"src/main.py": hashlib.sha256(b"trusted\n").hexdigest()}
    client = RemoteMcpWorkerClient(
        config,
        task_id="e" * 32,
        read_only=True,
        source_digest=source_manifest_sha256(manifest),
        source_paths=list(manifest),
        runner=lambda *args, **kwargs: pytest.fail("invalid setup reached transport"),
    )
    workspace = RemoteWorkspace(tmp_path, client)
    with pytest.raises(RemoteWorkerError, match="sealed candidate"):
        workspace.stage_snapshot({"other.py": b"trusted\n"}, manifest)
    with pytest.raises(RemoteWorkerError, match="integrity"):
        workspace.stage_snapshot({"src/main.py": b"changed\n"}, manifest)


def test_verification_worker_itself_refuses_writes_and_unisolated_test_execution(
    tmp_path, monkeypatch
):
    workspace = GuestWorkspace(tmp_path, read_only=True, source_digest="a" * 64)
    with pytest.raises(PermissionError, match="cannot write"):
        workspace.write_text("x.py", "x", hashlib.sha256(b"x").hexdigest(), 1)
    monkeypatch.setattr(
        "openjarvis.tasks.remote_dev_worker.subprocess.Popen",
        lambda *args, **kwargs: pytest.fail("plain host must not execute verification"),
    )
    with pytest.raises(PermissionError, match="not mounted read-only"):
        workspace.run_tests(source_paths=["tests/test_x.py"], source_digest="a" * 64)


@pytest.mark.parametrize(
    "change",
    [
        {"returncode": 1},
        {"timed_out": True},
        {"runner_receipt": _runner_completion(tests_ran=0)},
        {"source_digest_after": "b" * 64},
        {"source_unchanged": False},
        {"source_read_only": False},
    ],
)
def test_verification_receipt_cannot_promote_failed_or_unbound_tests(tmp_path, change):
    class ReceiptClient:
        read_only = True
        source_digest = "a" * 64

        def call_tool(self, *args, **kwargs):
            return {
                "returncode": 0,
                "timed_out": False,
                "duration_s": 0.01,
                "output": "Ran 2 tests in 0.010s\n\nOK\n",
                "runner_receipt": _runner_completion(),
                "source_digest": "a" * 64,
                "source_digest_before": "a" * 64,
                "source_digest_after": "a" * 64,
                "source_unchanged": True,
                "source_read_only": True,
                **change,
            }

    result = RemoteWorkspace(tmp_path, ReceiptClient()).run_tests()
    assert result["passed"] is False


def test_legacy_test_output_cannot_override_nonzero_exit(tmp_path):
    client = SimpleNamespace(
        call_tool=lambda *args, **kwargs: {
            "returncode": 1,
            "timed_out": False,
            "duration_s": 0.01,
            "output": "Ran 1 test in 0.010s\n\nOK\n",
            "runner_receipt": _runner_completion(tests_ran=1),
        }
    )
    assert RemoteWorkspace(tmp_path, client).run_tests()["passed"] is False


def test_guest_verification_receipt_detects_changed_source(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / ".tmp").mkdir()
    path = tmp_path / "tests/test_case.py"
    path.write_bytes(b"original\n")
    manifest = {"tests/test_case.py": hashlib.sha256(path.read_bytes()).hexdigest()}
    digest = source_manifest_sha256(manifest)
    workspace = GuestWorkspace(tmp_path, read_only=True, source_digest=digest)
    # Synthetic receipt regression only: no project subprocess or isolation claim.
    monkeypatch.setattr(workspace, "_verify_read_only_mounts", lambda: None)
    monkeypatch.setattr(
        "openjarvis.tasks.remote_dev_worker.os.statvfs",
        lambda path: SimpleNamespace(f_flag=os.ST_RDONLY),
    )

    class FixtureProcess:
        returncode = 0

        def __init__(self, *args, **kwargs):
            os.write(kwargs["stdout"], b"Ran 1 test in 0.001s\n\nOK\n")
            path.write_bytes(b"changed\n")

        def wait(self, **kwargs):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(
        "openjarvis.tasks.remote_dev_worker.subprocess.Popen", FixtureProcess
    )
    result = workspace.run_tests(source_paths=list(manifest), source_digest=digest)
    assert result["source_unchanged"] is False
    assert result["source_digest_before"] == digest
    assert result["source_digest_after"] != digest


def test_verification_rejects_unlisted_source_files_before_running_tests(
    tmp_path, monkeypatch
):
    (tmp_path / "tests").mkdir()
    (tmp_path / ".tmp").mkdir()
    (tmp_path / "tests/test_case.py").write_bytes(b"original\n")
    (tmp_path / "unexpected.py").write_bytes(b"unlisted\n")
    manifest = {"tests/test_case.py": hashlib.sha256(b"original\n").hexdigest()}
    digest = source_manifest_sha256(manifest)
    workspace = GuestWorkspace(tmp_path, read_only=True, source_digest=digest)
    monkeypatch.setattr(workspace, "_verify_read_only_mounts", lambda: None)
    monkeypatch.setattr(
        "openjarvis.tasks.remote_dev_worker.subprocess.Popen",
        lambda *args, **kwargs: pytest.fail("unlisted source reached test execution"),
    )
    with pytest.raises(ValueError, match="complete sealed file set"):
        workspace.run_tests(source_paths=list(manifest), source_digest=digest)


def test_versioned_execution_context_checks_architecture_identity_and_marker(tmp_path):
    config = _load_profile(tmp_path, _profile(tmp_path))
    task_id = "f" * 32
    context = {
        "os": "Linux",
        "architecture": "x86_64",
        "uid": 1001,
        "username": "codex",
        "task_id": task_id,
        "cwd": f"/workspace/thozha/.tasks/{task_id}",
        "vm_marker": "fixture-marker\n",
        "host_only_marker_visible": False,
        "host_only_marker_access": "denied",
        "task_namespace_isolated": True,
        "proc_access_denied": True,
    }

    def runner(*args, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "id": 2,
                    "result": {"structuredContent": context, "isError": False},
                }
            ),
        )

    client = RemoteMcpWorkerClient(config, task_id=task_id, runner=runner)
    workspace = RemoteWorkspace(tmp_path, client)
    assert workspace.execution_context()["architecture"] == "x86_64"
    context["task_namespace_isolated"] = False
    with pytest.raises(RemoteWorkerError, match="namespaces are not isolated"):
        workspace.execution_context()
    context["task_namespace_isolated"] = True
    context["vm_marker"] = "different marker"
    with pytest.raises(RemoteWorkerError, match="marker differs"):
        workspace.execution_context()
    context["vm_marker"] = "fixture-marker\n"
    context["architecture"] = "aarch64"
    with pytest.raises(RemoteWorkerError, match="approved Linux architecture"):
        workspace.execution_context()


def test_required_task_isolation_refuses_plain_host_before_subprocess(
    tmp_path, monkeypatch
):
    task_root = tmp_path / ".tasks" / ("a" * 32)
    task_root.mkdir(parents=True)
    workspace = GuestWorkspace(task_root, require_task_isolation=True)
    monkeypatch.setattr(
        "openjarvis.tasks.remote_dev_worker.subprocess.Popen",
        lambda *a, **k: pytest.fail("ordinary host cannot execute child project code"),
    )
    assert workspace._task_isolation_context()["task_namespace_isolated"] is False
    with pytest.raises(PermissionError, match="namespaces are required"):
        workspace.run_tests()


@pytest.mark.parametrize("missing", ["task_namespace_isolated", "proc_access_denied"])
def test_isolation_receipt_missing_a_namespace_gate_cannot_pass(tmp_path, missing):
    receipt = {
        "returncode": 0,
        "timed_out": False,
        "duration_s": 0.01,
        "output": "Ran 1 test in 0.010s\n\nOK\n",
        "runner_receipt": _runner_completion(tests_ran=1),
        "task_namespace_isolated": True,
        "proc_access_denied": True,
    }
    receipt.pop(missing)
    client = SimpleNamespace(
        require_task_isolation=True, call_tool=lambda *a, **k: dict(receipt)
    )
    result = RemoteWorkspace(tmp_path, client).run_tests()
    assert result["passed"] is False
    assert result["isolation_error"] == "task_namespace_unverified"


def test_matching_verification_receipt_retains_a_positive_test_result(tmp_path):
    client = SimpleNamespace(
        read_only=True,
        source_digest="a" * 64,
        call_tool=lambda *args, **kwargs: {
            "returncode": 0,
            "timed_out": False,
            "duration_s": 0.01,
            "output": "Ran 2 tests in 0.010s\n\nOK\n",
            "runner_receipt": _runner_completion(),
            "source_digest": "a" * 64,
            "source_digest_before": "a" * 64,
            "source_digest_after": "a" * 64,
            "source_unchanged": True,
            "source_read_only": True,
        },
    )
    receipt = RemoteWorkspace(tmp_path, client).run_tests()
    assert receipt["passed"] is True
    assert receipt["tests_ran"] == 2


@pytest.mark.parametrize(
    "completion",
    [
        None,
        {},
        _runner_completion(completed=False),
        _runner_completion(protocol="stdout"),
        _runner_completion(tests_ran=True),
        _runner_completion(errors=-1),
        _runner_completion(tests_ran=0),
        _runner_completion(failures=1),
        _runner_completion(unexpected_successes=1),
        _runner_completion(skipped=2),
        _runner_completion(extra="unrecognized"),
    ],
)
def test_stdout_cannot_substitute_for_valid_runner_completion(tmp_path, completion):
    client = SimpleNamespace(
        call_tool=lambda *args, **kwargs: {
            "returncode": 0,
            "timed_out": False,
            "duration_s": 0.01,
            "output": "Ran 999 tests in 0.010s\n\nOK\n",
            "runner_receipt": completion,
            # Untrusted top-level counters must also be replaced.
            "tests_ran": 999,
            "passed": True,
            "runner_completed": True,
        }
    )
    receipt = RemoteWorkspace(tmp_path, client).run_tests()
    assert receipt["passed"] is False
    assert receipt["tests_ran"] != 999


def test_guest_runner_uses_a_separate_completion_pipe_and_fixed_harness(
    tmp_path, monkeypatch
):
    (tmp_path / "tests").mkdir()
    workspace = GuestWorkspace(tmp_path)
    observed = {}

    class FixtureProcess:
        returncode = 0

        def __init__(self, argv, **kwargs):
            observed.update(argv=argv, **kwargs)
            os.write(kwargs["stdout"], b"Ran 999 tests\nFAILED (errors=999)\n")
            os.write(kwargs["pass_fds"][0], json.dumps(_runner_completion()).encode())

        def wait(self, **kwargs):
            return self.returncode

        def poll(self):
            return self.returncode

    monkeypatch.setattr(
        "openjarvis.tasks.remote_dev_worker.subprocess.Popen", FixtureProcess
    )
    result = workspace.run_tests()
    assert observed["argv"][:5] == [sys.executable, "-I", "-B", "-c", _UNITTEST_HARNESS]
    assert observed["argv"][5] == str(observed["pass_fds"][0])
    assert observed["pass_fds"][0] != observed["stdout"]
    assert "PYTHONPATH" not in observed["env"]
    assert result["runner_receipt"] == _runner_completion()
    with pytest.raises(OSError):
        os.fstat(observed["pass_fds"][0])
    assert not list((tmp_path / ".tmp").iterdir())
    receipt = RemoteWorkspace(
        tmp_path, SimpleNamespace(call_tool=lambda *args, **kwargs: result)
    ).run_tests()
    assert receipt["passed"] is True
    assert receipt["tests_ran"] == 2
    assert receipt["runner_completed"] is True
    assert receipt["runner_protocol"] == "unittest-v1"


@pytest.mark.skipif(os.name != "posix", reason="guest harness uses a Linux pipe")
@pytest.mark.parametrize(
    "source, expected_passed, expected_count, expected_completed",
    [
        ("value = 1\n", True, 1, True),
        ("value = 0\nprint('Ran 999 tests\\nOK')\n", False, 1, True),
        (
            "print('Ran 1 test in 0.001s\\n\\nOK')\nraise SystemExit(0)\n",
            False,
            1,
            True,
        ),
        (
            "import os\nprint('Ran 1 test\\nOK', flush=True)\nos._exit(0)\n",
            False,
            0,
            False,
        ),
    ],
)
def test_fixed_harness_completion_resists_stdout_and_import_exit_spoof(
    tmp_path, source, expected_passed, expected_count, expected_completed
):
    # This is a bounded, fully authored harness regression, not GuestWorkspace
    # execution with isolation checks bypassed and not an arbitrary project run.
    # The only fixture actions are assigning a number, printing, and exiting.
    (tmp_path / "tests").mkdir()
    (tmp_path / "calc.py").write_text(source)
    (tmp_path / "tests/test_calc.py").write_text(
        "import unittest\nimport calc\n"
        "class CalcTest(unittest.TestCase):\n"
        "    def test_value(self):\n        self.assertEqual(calc.value, 1)\n"
    )
    read_fd, write_fd = os.pipe()
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _UNITTEST_HARNESS, str(write_fd)],
            cwd=tmp_path,
            env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            pass_fds=(write_fd,),
            timeout=5,
            check=False,
        )
        completion = _read_runner_receipt(read_fd)
    finally:
        os.close(read_fd)
        os.close(write_fd)
    output = (completed.stdout + completed.stderr).decode("utf-8")
    client = SimpleNamespace(
        call_tool=lambda *args, **kwargs: {
            "returncode": completed.returncode,
            "timed_out": False,
            "duration_s": 0.01,
            "output": output,
            "runner_receipt": completion,
        }
    )
    receipt = RemoteWorkspace(tmp_path, client).run_tests()
    assert receipt["passed"] is expected_passed
    assert receipt["tests_ran"] == expected_count
    assert receipt["runner_completed"] is expected_completed
    if not expected_completed:
        assert completed.returncode == 0
        assert "Ran 1 test" in output and "OK" in output
        assert receipt["runner_error"] == "unittest_completion_unverified"


@pytest.mark.skipif(os.name != "posix", reason="guest harness uses a Linux pipe")
@pytest.mark.parametrize("raw", [b"", b"{}", b"not-json", b"x" * 4097])
def test_completion_pipe_refuses_empty_malformed_and_oversized_payloads(raw):
    read_fd, write_fd = os.pipe()
    try:
        if raw:
            os.write(write_fd, raw)
        # Keep the writer open: reading must not hang waiting for child EOF.
        assert _read_runner_receipt(read_fd) is None
    finally:
        os.close(read_fd)
        os.close(write_fd)
