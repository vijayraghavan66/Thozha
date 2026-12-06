"""Computer-child SDK policy tests; no native device or model is exercised."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from openjarvis.engine import codex_sdk
from openjarvis.tasks import supervisor
from openjarvis.tasks.computer_children import delegate_computer_work

APP = "com.thozha.fixture"
OWNER = "device:" + "e" * 32


def _claim(store, task_id):
    run = store.link_task_run(task_id)
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=json.loads(run["scope"]),
        idempotency_key=run["idempotency_key"],
    )


def _bind(world, role="computer_child", *, caps=None):
    return supervisor.bind_task(
        world.parent if role == "assistant" else world.child,
        source="jarvis_link", scope=role,
        allowed_capabilities=(
            supervisor.LINK_SCOPE_CAPABILITIES[role] if caps is None else caps
        ),
    )


@pytest.fixture
def computer(tmp_path, monkeypatch):
    home = tmp_path / "private-home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENJARVIS_HOME", str(home / "openjarvis"))
    monkeypatch.setenv(
        "THOZHA_MAC_CONTROL_ALLOWED_APPS", APP + ",com.thozha.unrelated"
    )
    monkeypatch.setenv(
        "THOZHA_WINDOWS_CONTROL_APPS",
        json.dumps({APP: "C:\\Windows\\System32\\notepad.exe"}),
    )
    monkeypatch.delenv("THOZHA_BACKGROUND_ONLY", raising=False)
    monkeypatch.delenv("THOZHA_OVERLAY_GUIDANCE_ONLY", raising=False)
    monkeypatch.setenv("JARVIS_SUPERVISOR_DB", str(tmp_path / "wrong.db"))
    store = supervisor.SupervisorStore(
        str(tmp_path / "supervisor.db"), run_recovery=False
    )
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    parent = store.create_link_task(
        f"Use computer-use to observe {APP} in its Counter window and click Increment.",
        capability_scope=["assistant"],
        idempotency_key="computer-engine-parent-0001", owner_actor=OWNER,
    )["task_id"]
    _claim(store, parent)
    with supervisor.bind_task(
        parent, source="jarvis_link", scope="assistant",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["assistant"],
    ):
        child = delegate_computer_work(
            store, supervisor.current_task_context(), app=APP,
            query="Observe Counter and click Increment once",
        )["task_id"]
    _claim(store, child)
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        '[mcp_servers.unrelated]\ncommand="/usr/bin/false"\n', encoding="utf-8"
    )
    monkeypatch.setattr(codex_sdk, "CODEX_HOME", codex_home)
    yield SimpleNamespace(store=store, parent=parent, child=child)
    store.close()


def test_computer_child_configuration_has_only_native_surface_and_private_cwd(
    computer, monkeypatch
):
    windows = {
        "THOZHA_WINDOWS_CONTROL_APPS": '{"notepad":"C:\\\\Windows\\\\notepad.exe"}',
        "THOZHA_WINDOWS_NATIVE": "C:/runtime/ThozhaWindowsControl.exe",
        "THOZHA_WINDOWS_REDUCED_MOTION": "1",
    }
    for key, value in windows.items():
        monkeypatch.setenv(key, value)
    with _bind(computer):
        assert codex_sdk._desktop_mode_for_current_task() == "computer_child"
        overrides = set(codex_sdk._config_overrides("computer_child"))
        cwd = Path(codex_sdk._working_directory_for_current_task())
        instructions = codex_sdk._instructions_for_current_task()
    assert cwd.is_dir() and list(cwd.iterdir()) == []
    if os.name == "nt":
        from openjarvis.security.private_files import _Windows

        api = _Windows()
        handle = api.open(cwd, directory=True)
        try:
            api.check_acl(handle)
        finally:
            api.kernel.CloseHandle(handle)
    else:
        assert cwd.stat().st_mode & 0o077 == 0
    assert {
        "mcp_servers.jarvis_mac.enabled=true",
        "mcp_servers.jarvis_dev.enabled=false",
        "mcp_servers.jarvis_supervisor.enabled=false",
        "mcp_servers.unrelated.enabled=false",
        'mcp_servers.jarvis_mac.env.JARVIS_DESKTOP_MODE="computer_child"',
        'mcp_servers.jarvis_mac.env.JARVIS_MCP_OPEN_APP_ENABLED="0"',
        "mcp_servers.jarvis_mac.env={}",
        "mcp_servers.jarvis_mac.env_vars=[]",
        "features.shell_tool=false", "features.unified_exec=false",
        "features.unified_exec_tty=false", 'web_search="disabled"',
    } <= overrides
    for key, value in windows.items():
        assert f"mcp_servers.jarvis_mac.env.{key}={json.dumps(value)}" in overrides
    assert (
        "mcp_servers.jarvis_mac.env.JARVIS_SUPERVISOR_DB="
        + json.dumps(computer.store.db_path)
    ) in overrides
    assert instructions == codex_sdk._COMPUTER_CHILD_INSTRUCTIONS
    assert "unavailable controls accurately" in instructions


def test_assistant_parent_has_only_its_delegation_tools(computer, monkeypatch):
    calls = []

    def dispatch(tool, arguments, context):
        calls.append((tool, arguments, context.task_id))
        return {"content": [], "isError": False}

    monkeypatch.setattr(codex_sdk, "_call_local_supervisor_mcp", dispatch)
    with _bind(computer, "assistant"):
        overrides = set(codex_sdk._config_overrides("control"))
        handler = codex_sdk._approval_handler("control")
    assert {
        "mcp_servers.jarvis_mac.enabled=true",
        "mcp_servers.jarvis_supervisor.enabled=true",
        "mcp_servers.jarvis_dev.enabled=false",
        "mcp_servers.unrelated.enabled=false",
        "features.shell_tool=false",
    } <= overrides
    for tool in ("delegate_computer_work", "agent_list"):
        request = {"server": "jarvis_supervisor", "tool": tool, "arguments": {}}
        assert handler("mcpServer/tool/call", request)["isError"] is False
        decision = handler("mcpServer/tool/requestApproval", request)["decision"]
        assert decision == "accept"
    request = {"server": "jarvis_supervisor", "tool": "agent_spawn"}
    assert handler("mcpServer/tool/call", request)["isError"] is True
    assert handler("mcpServer/tool/requestApproval", request)["decision"] == "decline"
    assert len(calls) == 2


def test_real_supervisor_stdio_uses_authoritative_db_without_native_execution(computer):
    with _bind(computer, "assistant"):
        result = codex_sdk._call_local_supervisor_mcp(
            "agent_list", {}, supervisor.current_task_context()
        )
    assert result["isError"] is False
    assert computer.child in result["content"][0]["text"]


def test_child_native_observation_routes_but_other_app_never_requests_approval(
    computer, monkeypatch
):
    calls = []

    def native(tool, arguments, mode, **context):
        calls.append((tool, arguments, mode, context))
        return {"content": [], "isError": False}

    monkeypatch.setattr(codex_sdk, "_call_local_mcp", native)
    with _bind(computer):
        handler = codex_sdk._approval_handler("computer_child")
    request = {
        "server": "jarvis_mac", "tool": "desktop_observe",
        "arguments": {"app": APP, "windowTitle": "Counter"},
    }
    assert handler("mcpServer/tool/call", request)["isError"] is False
    request["arguments"]["app"] = "com.thozha.unrelated"
    assert handler("mcpServer/tool/call", request)["isError"] is True
    assert len(calls) == 1 and calls[0][2] == "computer_child"
    assert calls[0][3]["supervisor_task_scope"] == "computer_child"
    assert computer.store.pending_approvals() == []


def test_child_state_change_uses_exact_owner_approval(computer, monkeypatch):
    monkeypatch.setattr(
        codex_sdk, "_call_local_mcp",
        lambda *a, **k: pytest.fail("unapproved click must not reach native transport"),
    )
    arguments = {
        "app": APP, "observation_id": "a" * 48, "action": "click",
        "x": 20, "y": 30, "target_id": 1,
        "target_role": "AXButton", "target_label": "Increment",
    }
    with _bind(computer):
        handler = codex_sdk._approval_handler("computer_child")
        response = handler("mcpServer/tool/call", {
            "server": "jarvis_mac", "tool": "computer_use_action",
            "arguments": arguments,
        })
    assert response["isError"] is True
    approvals = computer.store.pending_approvals()
    assert len(approvals) == 1 and approvals[0]["task_id"] == computer.child
    assert approvals[0]["operation"] == "mcp:jarvis_mac:computer_use_action"
    assert json.loads(approvals[0]["arguments_json"]) == arguments
    assert computer.store.get_task(computer.child)["state"] == "WAITING_APPROVAL"


@pytest.mark.parametrize("server,tool", [
    ("jarvis_mac", "open_app"), ("jarvis_mac", "get_disk_usage"),
    ("jarvis_mac", "finder_list_directory"),
    ("jarvis_mac", "background_research_read_repository"),
    ("jarvis_mac", "open_browser_workspace"),
    ("jarvis_dev", "read_project_file"),
    ("jarvis_supervisor", "delegate_computer_work"),
    ("unrelated", "anything"),
])
def test_child_cannot_discover_or_dispatch_other_tools(computer, server, tool):
    with _bind(computer):
        handler = codex_sdk._approval_handler("computer_child")
    request = {"server": server, "tool": tool, "arguments": {}}
    assert handler("mcpServer/tool/call", request)["isError"] is True
    assert handler("mcpServer/tool/requestApproval", request)["decision"] == "decline"
    assert computer.store.pending_approvals() == []


def test_cancelled_parent_and_expanded_caps_block_child_configuration(computer):
    with _bind(computer, caps=frozenset({"file:read", "tool:invoke"})):
        with pytest.raises(codex_sdk.EngineConnectionError, match="not active"):
            codex_sdk._config_overrides("computer_child")
    with _bind(computer):
        handler = codex_sdk._approval_handler("computer_child")
    computer.store.cancel_link_task(computer.parent, actor=OWNER)
    assert handler("mcpServer/tool/call", {
        "server": "jarvis_mac", "tool": "desktop_status"
    })["isError"] is True
    with _bind(computer):
        with pytest.raises(codex_sdk.EngineConnectionError, match="not active"):
            codex_sdk._config_overrides("computer_child")


def test_tool_disabled_turn_cannot_reuse_live_child_authority(computer):
    with _bind(computer):
        handler = codex_sdk._approval_handler("none")
        overrides = set(codex_sdk._config_overrides("none", disable_tools=True))
    assert "mcp_servers.jarvis_mac.enabled=false" in overrides
    request = {"server": "jarvis_mac", "tool": "desktop_status"}
    assert handler("mcpServer/tool/call", request)["isError"] is True
    assert handler("mcpServer/tool/requestApproval", request)["decision"] == "decline"


def test_child_stdio_enforces_exact_mode_and_forwards_native_policy(
    computer, monkeypatch
):
    launched = []
    monkeypatch.setenv("THOZHA_WINDOWS_NATIVE", "C:/runtime/native.exe")
    monkeypatch.setenv("THOZHA_WINDOWS_REDUCED_MOTION", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-secret")

    class FakeProcess:
        def __init__(self):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO(
                '{"result":{}}\n{"result":{"content":[]}}\n'
            )
            self.returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, **kwargs):
            self.returncode = 0
            return 0

    def launch(argv, **kwargs):
        launched.append((argv, kwargs))
        return FakeProcess()

    monkeypatch.setattr(codex_sdk.subprocess, "Popen", launch)
    bound = {
        "supervisor_task_id": computer.child,
        "supervisor_task_source": "jarvis_link",
        "supervisor_task_scope": "computer_child",
    }
    assert codex_sdk._call_local_mcp(
        "desktop_status", {}, "control", **bound
    )["isError"] is True
    assert launched == []
    assert codex_sdk._call_local_mcp(
        "desktop_status", {}, "computer_child", **bound
    )["isError"] is False
    assert len(launched) == 1
    env = launched[0][1]["env"]
    assert env["JARVIS_SUPERVISOR_DB"] == computer.store.db_path
    assert env["JARVIS_DESKTOP_MODE"] == "computer_child"
    assert env["THOZHA_WINDOWS_NATIVE"] == "C:/runtime/native.exe"
    assert env["THOZHA_WINDOWS_REDUCED_MOTION"] == "1"
    assert "OPENAI_API_KEY" not in env
