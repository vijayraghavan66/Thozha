from __future__ import annotations

import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from openjarvis.engine import codex_sdk
from openjarvis.engine import windows_process_cleanup as cleanup


@pytest.fixture
def processes(monkeypatch):
    states = {}
    calls = []
    owner = "machine\\owner"

    class Missing(RuntimeError):
        pass

    class Denied(RuntimeError):
        pass

    def add(pid, parent=None, executable=None, **changes):
        states[pid] = {
            "parent": os.getpid() if parent is None else parent,
            "executable": executable or sys.executable,
            "created": float(pid),
            "owner": owner,
            "command": [executable or sys.executable, "trusted-fixture"],
            "alive": True,
            **changes,
        }
        return Handle(pid)

    class Process:
        def __init__(self, pid):
            if pid not in states or not states[pid]["alive"]:
                raise Missing(pid)
            self.pid = pid
            self.birth = states[pid]["created"]

        def create_time(self):
            return states[self.pid]["created"]

        def username(self):
            return states[self.pid]["owner"]

        def exe(self):
            return states[self.pid]["executable"]

        def cmdline(self):
            return states[self.pid]["command"]

        def ppid(self):
            return states[self.pid]["parent"]

        def children(self, recursive=False):
            assert recursive is False
            if states[self.pid].get("denied"):
                raise Denied(self.pid)
            return [
                Process(pid)
                for pid, value in states.items()
                if value["alive"] and value["parent"] == self.pid
            ]

        def terminate(self):
            if self.birth != states[self.pid]["created"]:
                raise Missing(self.pid)
            calls.append(("terminate", self.pid))
            if not states[self.pid].get("ignore_terminate"):
                states[self.pid]["alive"] = False

        def kill(self):
            if self.birth != states[self.pid]["created"]:
                raise Missing(self.pid)
            calls.append(("kill", self.pid))
            if not states[self.pid].get("ignore_kill"):
                states[self.pid]["alive"] = False

    class Handle:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None if states[self.pid]["alive"] else 0

        def terminate(self):
            Process(self.pid).terminate()

        def kill(self):
            Process(self.pid).kill()

    def wait_procs(items, timeout):
        assert timeout == 2
        return (
            [process for process in items if not states[process.pid]["alive"]],
            [process for process in items if states[process.pid]["alive"]],
        )

    backend = SimpleNamespace(
        Process=Process,
        wait_procs=wait_procs,
        Error=RuntimeError,
        NoSuchProcess=Missing,
        AccessDenied=Denied,
    )
    monkeypatch.setattr(cleanup, "psutil", backend)
    add(os.getpid(), parent=0)
    return SimpleNamespace(add=add, states=states, calls=calls, backend=backend)


def test_registered_windows_tree_preserves_user_apps_and_unrelated_siblings(processes):
    root = processes.add(100)
    processes.add(101, parent=100)
    processes.add(102, parent=101)
    processes.add(103, parent=101, executable="C:\\Apps\\Editor.exe")
    processes.add(104, parent=103, executable="C:\\Apps\\EditorHelper.exe")
    processes.add(105, parent=999)
    binding = cleanup.capture_registered_process(root)
    assert binding is not None
    assert (
        cleanup.stop_registered_processes(
            [binding],
            runtime_paths={sys.executable},
            preserved_app_paths={"C:\\Apps\\Editor.exe"},
        )
        is True
    )
    assert processes.calls == [
        ("terminate", 102),
        ("terminate", 101),
        ("terminate", 100),
    ]
    assert all(processes.states[pid]["alive"] for pid in (103, 104, 105))


@pytest.mark.parametrize(
    "change",
    [
        {"created": 999.0},
        {"owner": "machine\\other"},
        {"executable": "C:\\Apps\\Other.exe"},
        {"command": ["different", "arguments"]},
        {"parent": 999},
    ],
)
def test_windows_reused_or_changed_root_identity_is_never_signalled(processes, change):
    root = processes.add(100)
    binding = cleanup.capture_registered_process(root)
    processes.states[100].update(change)
    assert (
        cleanup.stop_registered_processes(
            [binding], runtime_paths={sys.executable}, preserved_app_paths=set()
        )
        is False
    )
    assert processes.calls == []


@pytest.mark.parametrize(
    "child_changes",
    [{"owner": "machine\\other"}, {"executable": "C:\\Unknown\\unbound.exe"}],
)
def test_windows_unverified_descendant_is_preserved_and_cleanup_pending(
    processes, child_changes
):
    root = processes.add(100)
    processes.add(101, parent=100, **child_changes)
    binding = cleanup.capture_registered_process(root)
    assert (
        cleanup.stop_registered_processes(
            [binding], runtime_paths={sys.executable}, preserved_app_paths=set()
        )
        is False
    )
    assert processes.calls == [("terminate", 100)]
    assert processes.states[101]["alive"] is True


def test_windows_registration_refuses_foreign_or_non_child_processes(processes):
    other_owner = processes.add(100, owner="machine\\other")
    other_parent = processes.add(101, parent=999)
    assert cleanup.capture_registered_process(other_owner) is None
    assert cleanup.capture_registered_process(other_parent) is None
    assert processes.calls == []


def test_windows_inaccessible_tree_is_cleanup_pending_without_pid_guessing(processes):
    root = processes.add(100, denied=True)
    binding = cleanup.capture_registered_process(root)
    assert (
        cleanup.stop_registered_processes(
            [binding], runtime_paths={sys.executable}, preserved_app_paths=set()
        )
        is False
    )
    assert processes.calls == []


@pytest.mark.parametrize("ignore_kill, confirmed", [(False, True), (True, False)])
def test_windows_cleanup_waits_for_force_termination(processes, ignore_kill, confirmed):
    root = processes.add(100, ignore_terminate=True, ignore_kill=ignore_kill)
    binding = cleanup.capture_registered_process(root)
    assert (
        cleanup.stop_registered_processes(
            [binding], runtime_paths={sys.executable}, preserved_app_paths=set()
        )
        is confirmed
    )
    assert processes.calls == [("terminate", 100), ("kill", 100)]


def _windows_sdk_context(monkeypatch):
    from openjarvis.tasks import remote_dev_worker

    monkeypatch.setattr(codex_sdk.sys, "platform", "win32")
    monkeypatch.setattr(codex_sdk, "_ACTIVE_CODEX_CLIENTS", {})
    monkeypatch.setattr(codex_sdk, "_ACTIVE_DEVELOPMENT_MCP_PROCESSES", {})
    monkeypatch.setattr(codex_sdk, "_WINDOWS_TASK_PROCESS_BINDINGS", {})
    monkeypatch.setattr(codex_sdk, "_CODEX_TASK_CANCEL_EVENTS", {})
    monkeypatch.setattr(
        codex_sdk, "_process_table", lambda: pytest.fail("Windows must not scan ps")
    )
    monkeypatch.setattr(
        codex_sdk.os,
        "getuid",
        lambda: pytest.fail("Windows must not call getuid"),
        raising=False,
    )
    monkeypatch.setattr(
        remote_dev_worker,
        "_ssh_executable",
        lambda: "C:\\Windows\\System32\\OpenSSH\\ssh.exe",
    )


def test_windows_sdk_cancels_registered_client_and_mcp_without_posix_calls(
    processes, monkeypatch
):
    _windows_sdk_context(monkeypatch)
    task_id = "a" * 32
    codex_process = processes.add(100)
    mcp = processes.add(200)
    processes.add(101, parent=100)
    closed = []
    codex = SimpleNamespace(
        _client=SimpleNamespace(_proc=codex_process, close=lambda: closed.append(True))
    )
    codex_sdk._register_codex_client(task_id, codex)
    codex_sdk._register_development_mcp_process(task_id, mcp)
    result = codex_sdk.cancel_active_codex_task(task_id)
    assert result == {
        "active": True,
        "confirmed": True,
        "mcp_processes_stopped": 1,
        "orphan_scan_supported": False,
    }
    assert closed == [True]
    assert task_id not in codex_sdk._ACTIVE_CODEX_CLIENTS
    assert task_id not in codex_sdk._ACTIVE_DEVELOPMENT_MCP_PROCESSES


def test_windows_sdk_cannot_confirm_orphan_cleanup_after_registry_loss(
    processes, monkeypatch
):
    _windows_sdk_context(monkeypatch)
    processes.add(100)  # A similarly owned process is never adopted by PID/name.
    result = codex_sdk.cancel_active_codex_task("b" * 32)
    assert result["confirmed"] is False
    assert result["orphan_scan_supported"] is False
    assert processes.calls == []


def test_windows_sdk_retains_live_handle_when_cleanup_cannot_be_confirmed(
    processes, monkeypatch
):
    _windows_sdk_context(monkeypatch)
    task_id = "c" * 32
    process = processes.add(100, ignore_terminate=True, ignore_kill=True)
    codex_sdk._register_development_mcp_process(task_id, process)
    result = codex_sdk.cancel_active_codex_task(task_id)
    assert result["confirmed"] is False
    assert process in codex_sdk._ACTIVE_DEVELOPMENT_MCP_PROCESSES[task_id]


def test_windows_sdk_stops_late_mcp_registration_after_cancellation(
    processes, monkeypatch
):
    _windows_sdk_context(monkeypatch)
    task_id = "d" * 32
    codex_sdk._codex_task_cancel_event(task_id).set()
    process = processes.add(100)
    codex_sdk._register_development_mcp_process(task_id, process)
    assert process.poll() is not None
    assert task_id not in codex_sdk._ACTIVE_DEVELOPMENT_MCP_PROCESSES


@pytest.mark.skipif(sys.platform != "win32", reason="actual Windows process handles")
def test_windows_native_registered_fixture_and_child_are_stopped(tmp_path):
    # Bounded, authored process-lifecycle fixture; no model/project code or UI.
    child_file = tmp_path / "child.pid"
    fixture = (
        "import pathlib,subprocess,sys,time\n"
        "child=subprocess.Popen([sys.executable,'-I','-c',"
        "'import time;time.sleep(30)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        "time.sleep(30)\n"
    )
    handle = subprocess.Popen(
        [sys.executable, "-I", "-c", fixture, str(child_file)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={
            key: os.environ[key]
            for key in ("SystemRoot", "TEMP", "TMP")
            if key in os.environ
        },
    )
    child = None
    try:
        deadline = time.monotonic() + 5
        child_pid = ""
        while time.monotonic() < deadline:
            try:
                child_pid = child_file.read_text()
            except FileNotFoundError:
                pass
            if child_pid.isdigit():
                break
            time.sleep(0.02)
        assert child_pid.isdigit()
        child = cleanup.psutil.Process(int(child_pid))
        binding = cleanup.capture_registered_process(handle)
        assert binding is not None
        assert (
            cleanup.stop_registered_processes(
                [binding],
                runtime_paths={sys.executable, sys._base_executable},
                preserved_app_paths=set(),
            )
            is True
        )
        assert handle.poll() is not None
        assert not child.is_running()
    finally:
        if handle.poll() is None:
            handle.kill()
            handle.wait(timeout=2)
        if child is not None and child.is_running():
            child.kill()
            child.wait(timeout=2)
