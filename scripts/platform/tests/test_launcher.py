"""Process ownership and private-state regression tests for the source launcher."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "thozha.py"
SPEC = importlib.util.spec_from_file_location("thozha_source_launcher", MODULE_PATH)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


def test_state_must_be_outside_checkout_and_not_home_or_symlink(tmp_path):
    for value in (
        launcher.ROOT,
        launcher.ROOT / "state",
        Path.home(),
        Path(launcher.ROOT.anchor),
        Path("relative"),
    ):
        with pytest.raises(launcher.LauncherError):
            launcher.validate_state_path(value)
    link = tmp_path / "linked"
    try:
        link.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("This Windows account cannot create symlinks.")
    with pytest.raises(launcher.LauncherError, match="symlink"):
        launcher.validate_state_path(link / "state")


def test_private_json_and_environment_do_not_leak_unrelated_credentials(
    tmp_path, monkeypatch
):
    state = tmp_path / "state"
    launcher.protect_directory(state)
    launcher.write_json(state / "config.json", {"format": 1, "not_a_secret": "fixture"})
    assert launcher.read_json(state / "config.json")["format"] == 1
    if os.name != "nt":
        assert state.stat().st_mode & 0o077 == 0
        assert (state / "config.json").stat().st_mode & 0o077 == 0
    monkeypatch.setenv("OPENAI_API_KEY", "nonfunctional-fixture")
    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", "/production/worker.json")
    monkeypatch.setenv("THOZHA_WEB_PASSWORD_HASH", "production-hash")
    assert not (
        {"OPENAI_API_KEY", "JARVIS_DEV_WORKER_CONFIG", "THOZHA_WEB_PASSWORD_HASH"}
        & launcher.environment().keys()
    )


def test_read_only_status_does_not_create_state(tmp_path, capsys):
    state = tmp_path / "absent"
    assert launcher.status(state) == 0
    assert capsys.readouterr().out.strip() == "STOPPED"
    assert not state.exists()


def test_doctor_reports_worker_profile_from_active_run_without_exposing_path(
    tmp_path, capsys, monkeypatch
):
    state = tmp_path / "state"
    launcher.protect_directory(state)
    launcher.write_json(
        state / "config.json",
        {
            "format": launcher.FORMAT,
            "checkout": str(launcher.ROOT),
            "owner_id": "fixture-owner",
            "password_hash": "pbkdf2_sha256$fixture",
            "codex_home": str(tmp_path / "codex-home"),
            "api_port": 18000,
            "web_port": 15174,
        },
    )
    launcher.write_json(
        state / "run.json",
        {
            "checkout": str(launcher.ROOT),
            "manager": launcher.process_identity(os.getpid()),
            "worker_profile_loaded": True,
            "worker_config": str(tmp_path / "private-worker-profile.json"),
        },
    )
    monkeypatch.setattr(launcher.shutil, "which", lambda _: "node")

    # This fixture isolates worker-profile reporting; doctor may correctly return
    # non-zero when unrelated platform prerequisites (for example web/dist on
    # Linux CI) are absent.
    launcher.doctor(state)

    output = capsys.readouterr().out
    checks = json.loads(output)
    assert checks["worker_profile_loaded"] is True
    assert checks["worker"] == "loaded_by_launcher"
    assert str(tmp_path / "private-worker-profile.json") not in output


def test_setup_installs_the_local_voice_extra(monkeypatch):
    commands = []
    monkeypatch.setattr(launcher.shutil, "which", lambda name: f"/{name}")
    monkeypatch.setattr(launcher.subprocess, "check_output", lambda *a, **k: "v22.12.0")
    monkeypatch.setattr(
        launcher.subprocess,
        "run",
        lambda command, **kwargs: commands.append((command, kwargs)),
    )
    args = SimpleNamespace(without_web=False, build_rust=False)

    assert launcher.setup(args) == 0

    uv_command, uv_kwargs = commands[0]
    assert uv_command[:2] == ["/uv", "sync"]
    assert "--extra" in uv_command
    assert uv_command[uv_command.index("--extra") + 1:][0] == "dev"
    assert any(
        uv_command[index:index + 2] == ["--extra", "voice"]
        for index in range(len(uv_command) - 1)
    )
    assert uv_kwargs["cwd"] == launcher.BACKEND


def test_pid_reuse_is_not_treated_as_the_owned_process():
    record = launcher.process_identity(os.getpid())
    record["created"] -= 10
    assert launcher.matching_process(record) is None


def test_changed_process_identity_is_refused():
    record = launcher.process_identity(os.getpid())
    record["argv"] = ["unrelated-program"]
    with pytest.raises(launcher.LauncherError, match="changed identity"):
        launcher.matching_process(record)


def test_stop_refuses_a_record_for_an_unrelated_launcher(tmp_path):
    state = tmp_path / "state"
    launcher.protect_directory(state)
    launcher.write_json(
        state / "run.json",
        {
            "checkout": str(launcher.ROOT),
            "manager": launcher.process_identity(os.getpid()),
        },
    )
    with pytest.raises(launcher.LauncherError, match="not for this launcher"):
        launcher.stop(state)
    assert not (state / "stop.json").exists()


def test_manager_script_identity_accepts_checkout_relative_launch_path():
    assert launcher.manager_is_this_launcher(
        {"argv": [sys.executable, ".\\scripts\\platform\\thozha.py", "start"]}
    )
    assert launcher.manager_is_this_launcher(
        {"argv": [sys.executable, str(launcher.SCRIPT), "start"]}
    )
    assert not launcher.manager_is_this_launcher(
        {"argv": [sys.executable, ".\\scripts\\platform\\other.py", "start"]}
    )


def test_owned_child_tree_is_stopped_without_touching_another_process(tmp_path):
    psutil = launcher.psutil_module()
    child_pid_file = tmp_path / "grandchild.json"
    code = (
        "import subprocess,sys,time,pathlib; "
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)"
    )
    owned = subprocess.Popen([sys.executable, "-c", code, str(child_pid_file)])
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        deadline = time.monotonic() + 5
        while not child_pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert child_pid_file.exists()
        grandchild = psutil.Process(int(child_pid_file.read_text()))
        launcher.stop_children([owned])
        assert owned.poll() is not None
        assert (
            not grandchild.is_running() or grandchild.status() == psutil.STATUS_ZOMBIE
        )
        assert unrelated.poll() is None
    finally:
        if owned.poll() is None:
            launcher.stop_children([owned])
        unrelated.terminate()
        unrelated.wait(timeout=5)


def test_port_check_does_not_accept_an_existing_listener():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        assert not launcher.port_available(listener.getsockname()[1])


def test_stopping_automation_preserves_configured_app_and_its_children(monkeypatch):
    """An app launched beneath a helper must outlive the automation instance."""
    terminated, waited = [], []

    class Process:
        def __init__(self, pid, executable, descendants=()):
            self.pid, self.executable, self.descendants = pid, executable, descendants

        def exe(self):
            return self.executable

        def children(self, recursive=False):
            assert not recursive
            return self.descendants

        def terminate(self):
            terminated.append(self.pid)

    app_child = Process(4, "/apps/app-renderer.exe")
    app = Process(3, "/apps/owner-editor.exe", [app_child])
    helper = Process(2, "/runtime/Thozha.WindowsControl.exe", [app])
    root = Process(1, "/runtime/python.exe", [helper])

    def wait_procs(processes, timeout):
        waited.extend(process.pid for process in processes)
        return processes, []

    monkeypatch.setattr(
        launcher,
        "psutil_module",
        lambda: SimpleNamespace(
            Process=lambda pid: root,
            wait_procs=wait_procs,
            NoSuchProcess=ProcessLookupError,
            AccessDenied=PermissionError,
        ),
    )
    handle = SimpleNamespace(pid=1, poll=lambda: None, wait=lambda timeout: None)
    launcher.stop_children([handle], preserved_app_paths=(app.executable,))
    assert terminated == [2, 1]
    assert waited == [2, 1]


def test_backend_and_web_envs_use_only_isolated_loopback_configuration(tmp_path):
    config = {
        "codex_home": str(tmp_path / "codex"),
        "owner_id": "owner",
        "password_hash": "not-a-real-hash",
        "web_port": 15174,
    }
    env = launcher.runtime_environment(tmp_path, config)
    assert env["OPENJARVIS_HOME"] == str(tmp_path / "openjarvis")
    assert env["THOZHA_WEB_ORIGIN"] == "http://127.0.0.1:15174"
    assert env["JARVIS_COMPANION_WIFI_ENABLED"] == "0"
    assert env["THOZHA_NATIVE_OVERLAY_IPC_ENABLED"] == "0"
    assert env["THOZHA_BACKGROUND_ONLY"] == "1"
    assert "JARVIS_DEV_WORKER_CONFIG" not in env


def test_local_web_owner_identity_is_windows_only(tmp_path, monkeypatch):
    config = {
        "codex_home": str(tmp_path / "codex"),
        "owner_id": "owner",
        "password_hash": "not-a-real-hash",
        "web_port": 15174,
    }
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    assert launcher.runtime_environment(tmp_path, config)[
        "THOZHA_WEB_LOCAL_OWNER_DEVICE"
    ] == "1"
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    assert "THOZHA_WEB_LOCAL_OWNER_DEVICE" not in launcher.runtime_environment(
        tmp_path, config
    )


def test_worker_start_requires_private_profile_and_explicit_selected_files(
    tmp_path, monkeypatch
):
    from openjarvis.security.private_files import (
        ensure_private_directory,
        write_private_bytes,
    )

    private = tmp_path / "worker-config"
    project = tmp_path / "project"
    ensure_private_directory(private)
    project.mkdir()
    key, hosts, profile = (
        private / name for name in ("key", "known_hosts", "worker.json")
    )
    write_private_bytes(key, b"inert SSH fixture; never used for a connection")
    write_private_bytes(hosts, b"[192.0.2.11]:22 ssh-ed25519 fixture\n")
    contents = {
        "profile_version": 1,
        "host": "192.0.2.11",
        "port": 22,
        "ssh_user": "vmadmin",
        "worker_user": "codex",
        "architecture": "x86_64",
        "worker_path": "/usr/local/libexec/thozha-worker.py",
        "guest_workspace_root": "/workspace/taskflow",
        "host_only_sentinel_path": "/root/thozha-host-sentinel",
        "expected_marker_sha256": "a" * 64,
        "identity_file": str(key),
        "known_hosts_file": str(hosts),
        "workspace_root": str(project),
    }
    write_private_bytes(profile, json.dumps(contents).encode())
    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", "/unrelated/production.json")
    config = {
        "codex_home": str(tmp_path / "codex"),
        "owner_id": "owner",
        "password_hash": "fixture",
        "web_port": 15174,
    }
    with pytest.raises(launcher.LauncherError, match="Select unique"):
        launcher.runtime_environment(tmp_path, config, worker_config=profile)
    with pytest.raises(launcher.LauncherError):
        launcher.runtime_environment(
            tmp_path,
            config,
            worker_config=profile,
            workspace_files=["../secret.py"],
        )
    selected = ["calc.py", "tests/test_calc.py"]
    enabled = launcher.runtime_environment(
        tmp_path,
        config,
        worker_config=profile,
        workspace_files=selected,
    )
    assert enabled["JARVIS_DEV_EXECUTION_MODE"] == "vm"
    assert enabled["JARVIS_DEV_WORKER_CONFIG"] == str(profile)
    assert enabled["JARVIS_DEV_WORKSPACE"] == str(project)
    assert json.loads(enabled["JARVIS_DEV_WORKSPACE_PATHS"]) == selected
    assert json.loads(enabled["THOZHA_WEB_WORKSPACE_PRESETS_JSON"]) == {
        "selected-development": {
            "name": "Selected development workspace",
            "root": str(project),
            "paths": selected,
        }
    }
    assert "JARVIS_SUPERVISOR_TASK_ID" not in enabled
    assert "JARVIS_SUPERVISOR_AUTO_AUTHORIZED" not in enabled
    assert "JARVIS_DEV_WORKER_CONFIG" not in launcher.environment()


def test_native_windows_start_requires_explicit_policy_and_filters_task_authority(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(launcher.sys, "platform", "win32")
    monkeypatch.delenv("THOZHA_WINDOWS_CONTROL_APPS", raising=False)
    with pytest.raises(launcher.LauncherError, match="nonempty"):
        launcher.native_desktop_environment()
    monkeypatch.setenv(
        "THOZHA_WINDOWS_CONTROL_APPS",
        '{"org.thozha.fixture":"C:\\\\Tools\\\\Fixture.exe --unsafe"}',
    )
    with pytest.raises(launcher.LauncherError, match="nonempty"):
        launcher.native_desktop_environment()
    monkeypatch.setenv(
        "THOZHA_WINDOWS_CONTROL_APPS",
        json.dumps({"org.thozha.fixture": "C:\\Tools\\Fixture.exe"}),
    )
    helper = tmp_path / "Thozha.WindowsControl.exe"
    monkeypatch.setenv("THOZHA_WINDOWS_NATIVE", str(helper))
    with pytest.raises(launcher.LauncherError, match="helper"):
        launcher.native_desktop_environment()
    helper.write_bytes(b"inert test fixture; never executed")
    monkeypatch.setenv("THOZHA_WINDOWS_REDUCED_MOTION", "1")
    monkeypatch.setenv("THOZHA_WINDOWS_TASK_ID", "untrusted-task")
    monkeypatch.setenv("JARVIS_SUPERVISOR_AUTO_AUTHORIZED", "1")
    monkeypatch.setenv("THOZHA_WINDOWS_PARENT_PID", "123")
    monkeypatch.setenv("OPENAI_API_KEY", "nonfunctional-fixture")
    config = {
        "codex_home": str(tmp_path / "codex"),
        "owner_id": "owner",
        "password_hash": "fixture",
        "web_port": 15174,
    }
    background = launcher.runtime_environment(tmp_path, config)
    assert background["THOZHA_BACKGROUND_ONLY"] == "1"
    assert "THOZHA_WINDOWS_CONTROL_APPS" not in background
    enabled = launcher.runtime_environment(tmp_path, config, native_desktop=True)
    assert enabled["THOZHA_BACKGROUND_ONLY"] == "0"
    assert json.loads(enabled["THOZHA_WINDOWS_CONTROL_APPS"]) == {
        "org.thozha.fixture": "C:\\Tools\\Fixture.exe"
    }
    assert enabled["THOZHA_WINDOWS_REDUCED_MOTION"] == "1"
    assert enabled["JARVIS_MCP_OPEN_APP_ENABLED"] == "0"
    assert not (
        {
            "THOZHA_WINDOWS_TASK_ID",
            "THOZHA_WINDOWS_PARENT_PID",
            "JARVIS_SUPERVISOR_AUTO_AUTHORIZED",
            "OPENAI_API_KEY",
        }
        & enabled.keys()
    )
    monkeypatch.setenv("THOZHA_WINDOWS_REDUCED_MOTION", "invalid")
    with pytest.raises(launcher.LauncherError, match="0 or 1"):
        launcher.native_desktop_environment()
