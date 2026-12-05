from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from openjarvis import mac_desktop_mcp, windows_desktop
from openjarvis.security.authorization_policy import PolicyDecision
from openjarvis.tasks.supervisor import SupervisorStore

APP = "org.thozha.fixture"
EXE = r"C:\Thozha\Thozha.WindowsFixture.exe"
TASK = "a" * 32
PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
    "/x8AAusB9Y9Zl1sAAAAASUVORK5CYII="
)


@pytest.fixture
def windows_bridge(monkeypatch, tmp_path):
    helper = tmp_path / "native.exe"
    helper.touch()
    monkeypatch.setattr(windows_desktop.sys, "platform", "win32")
    monkeypatch.setenv("THOZHA_WINDOWS_CONTROL_APPS", json.dumps({APP: EXE}))
    monkeypatch.setenv("THOZHA_WINDOWS_NATIVE", str(helper))
    monkeypatch.delenv("THOZHA_BACKGROUND_ONLY", raising=False)
    windows_desktop._close()
    created = []

    class Bridge:
        def __init__(self, **kwargs):
            self.signature = kwargs["signature"]
            self.command = kwargs["command"]
            self.environment = kwargs["env"]
            self.process = SimpleNamespace(poll=lambda: None)
            self.calls = []
            self.closed = False
            self.reply = {"ok": True, "result": {"platform": "windows"}}
            created.append(self)

        def request(self, request):
            self.calls.append(request)
            return self.reply

        def close(self):
            self.closed = True

    yield Bridge, created
    windows_desktop._close()


def test_windows_allowlist_accepts_exact_executable_mapping(monkeypatch):
    monkeypatch.setenv("THOZHA_WINDOWS_CONTROL_APPS", json.dumps({APP: EXE}))
    assert windows_desktop.configured_apps() == {APP: EXE}


@pytest.mark.parametrize(
    "configuration",
    [
        "not-json",
        "[]",
        json.dumps({APP: "notepad.exe"}),
        json.dumps({APP: r"\\server\share\app.exe"}),
        json.dumps({APP: r"C:\safe\..\app.exe"}),
        json.dumps({APP: r"C:\safe\*.exe"}),
        json.dumps({APP: r"C:\safe\app.exe --profile something"}),
        json.dumps({APP: r"C:\safe\app.exe:stream.exe"}),
        json.dumps({APP: r"C:\safe.\app.exe"}),
        json.dumps({APP: r"C:\safe\CON.exe"}),
        '{"org.thozha.fixture":"C:\\\\safe\\\\first.exe",'
        '"org.thozha.fixture":"C:\\\\safe\\\\second.exe"}',
        json.dumps({APP: r"C:\safe\app.exe", "org.thozha.other": r"c:\SAFE\APP.EXE"}),
        json.dumps({"*": EXE}),
        json.dumps({"fixture": EXE}),
        json.dumps({APP: True}),
    ],
)
def test_windows_allowlist_rejects_whole_ambiguous_configuration(
    monkeypatch, configuration
):
    monkeypatch.setenv("THOZHA_WINDOWS_CONTROL_APPS", configuration)
    assert windows_desktop.configured_apps() == {}


def test_transport_reuses_one_task_helper_and_sanitizes_environment(
    windows_bridge, monkeypatch
):
    factory, created = windows_bridge
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-desktop")
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-reach-desktop")
    monkeypatch.setenv("PYTHONPATH", "/untrusted")
    first = windows_desktop.run_windows(
        "status", {}, task_id=TASK, bridge_factory=factory
    )
    second = windows_desktop.run_windows(
        "observe", {"app": APP}, task_id=TASK, bridge_factory=factory
    )
    assert first == second == {"platform": "windows"}
    assert len(created) == 1
    bridge = created[0]
    assert len(bridge.command) == 1
    assert bridge.environment["THOZHA_WINDOWS_TASK_ID"] == TASK
    assert bridge.environment["THOZHA_WINDOWS_PARENT_PID"] == str(os.getpid())
    assert json.loads(bridge.environment["THOZHA_WINDOWS_CONTROL_APPS"]) == {APP: EXE}
    assert (
        not {"OPENAI_API_KEY", "GITHUB_TOKEN", "PYTHONPATH"} & bridge.environment.keys()
    )
    assert bridge.calls[-1] == {
        "operation": "observe",
        "args": {"app": APP},
        "task_id": TASK,
    }
    windows_desktop.run_windows("status", {}, task_id="b" * 32, bridge_factory=factory)
    assert len(created) == 2 and bridge.closed


@pytest.mark.parametrize(
    ("operation", "args", "task", "error"),
    [
        ("status", {}, "", "SUPERVISOR_TASK_REQUIRED"),
        ("shell", {}, TASK, "WINDOWS_OPERATION_UNSUPPORTED"),
        ("status", {"url": "https://example.com"}, TASK, "WINDOWS_REQUEST_INVALID"),
        ("observe", {"app": "org.other.app"}, TASK, "APP_NOT_AUTHORIZED"),
        ("observe", {"app": APP, "shell": "ignored"}, TASK, "WINDOWS_REQUEST_INVALID"),
        ("visual_observe", {"app": APP}, TASK, "EXACT_WINDOW_REQUIRED"),
        (
            "action",
            {"app": APP, "action": "click", "interactionMode": "non_interrupting"},
            TASK,
            "WINDOWS_ACTION_UNSUPPORTED",
        ),
        (
            "action",
            {
                "app": APP,
                "action": "launch",
                "interactionMode": "foreground",
                "url": "https://example.com",
            },
            TASK,
            "WINDOWS_ACTION_UNSUPPORTED",
        ),
    ],
)
def test_transport_denies_before_spawning(windows_bridge, operation, args, task, error):
    factory, created = windows_bridge
    with pytest.raises((ValueError, PermissionError), match=error):
        windows_desktop.run_windows(
            operation, args, task_id=task, bridge_factory=factory
        )
    assert created == []


def test_background_mode_and_missing_helper_fail_closed(windows_bridge, monkeypatch):
    factory, created = windows_bridge
    monkeypatch.setenv("THOZHA_BACKGROUND_ONLY", "1")
    with pytest.raises(PermissionError, match="INTERACTIVE_DESKTOP_REQUIRED"):
        windows_desktop.run_windows("status", {}, task_id=TASK, bridge_factory=factory)
    monkeypatch.delenv("THOZHA_BACKGROUND_ONLY")
    monkeypatch.setenv("THOZHA_WINDOWS_NATIVE", "relative-helper.exe")
    with pytest.raises(RuntimeError, match="NATIVE_HELPER_MISSING"):
        windows_desktop.run_windows("status", {}, task_id=TASK, bridge_factory=factory)
    assert created == []


def test_drive_letter_network_mapping_is_rejected_before_helper_start(
    windows_bridge, monkeypatch
):
    factory, created = windows_bridge
    monkeypatch.setenv(
        "THOZHA_WINDOWS_CONTROL_APPS", json.dumps({APP: r"Z:\remote\app.exe"})
    )
    monkeypatch.setattr(
        windows_desktop,
        "os",
        SimpleNamespace(name="nt", environ=os.environ, getpid=os.getpid),
    )
    monkeypatch.setattr(
        windows_desktop,
        "_fixed_windows_drive",
        lambda path: not path.startswith("Z:"),
    )
    with pytest.raises(PermissionError, match="LOCAL_FIXED_DRIVE_REQUIRED"):
        windows_desktop.run_windows("status", {}, task_id=TASK, bridge_factory=factory)
    assert created == []


def test_computer_child_helper_receives_only_its_inherited_executable(
    windows_bridge, monkeypatch
):
    from openjarvis.tasks import computer_children

    factory, created = windows_bridge
    monkeypatch.setenv(
        "THOZHA_WINDOWS_CONTROL_APPS",
        json.dumps(
            {
                APP: EXE,
                "org.thozha.other": r"C:\Thozha\Other.exe",
            }
        ),
    )
    monkeypatch.setattr(
        computer_children,
        "validate_computer_child",
        lambda *_: {"recovery_json": json.dumps({"computer_app": APP})},
    )
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "computer_child")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", TASK)
    monkeypatch.setattr(mac_desktop_mcp, "_supervisor_store", lambda: object())
    monkeypatch.setattr(mac_desktop_mcp, "_PersistentComputerBridge", factory)
    assert mac_desktop_mcp._mac_control_allowed_apps() == {APP}
    mac_desktop_mcp._run_opencomputer("status")
    assert json.loads(created[0].environment["THOZHA_WINDOWS_CONTROL_APPS"]) == {
        APP: EXE,
    }


def test_mac_computer_child_helper_configuration_does_not_add_another_app(
    windows_bridge, monkeypatch, tmp_path
):
    from openjarvis.tasks import computer_children

    factory, created = windows_bridge
    helper = tmp_path / "mac-native-helper"
    helper.touch()
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setenv("THOZHA_OPENCOMPUTER_NATIVE", str(helper))
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", f"{APP},org.thozha.other")
    monkeypatch.setenv("THOZHA_MAC_BACKGROUND_AX_APPS", f"{APP},org.thozha.other")
    monkeypatch.setattr(
        computer_children,
        "validate_computer_child",
        lambda *_: {"recovery_json": json.dumps({"computer_app": APP})},
    )
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "computer_child")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", TASK)
    monkeypatch.setattr(mac_desktop_mcp, "_supervisor_store", lambda: object())
    monkeypatch.setattr(mac_desktop_mcp, "_PersistentComputerBridge", factory)
    monkeypatch.setattr(mac_desktop_mcp, "_NATIVE_OVERLAY_PERSISTENT", True)
    monkeypatch.setattr(mac_desktop_mcp, "_PERSISTENT_COMPUTER_BRIDGE", None)
    monkeypatch.setattr(mac_desktop_mcp.shutil, "which", lambda _: "node")
    try:
        mac_desktop_mcp._run_opencomputer("status")
        assert created[0].environment["THOZHA_MAC_CONTROL_ALLOWED_APPS"] == APP
        assert created[0].environment["OPENCOMPUTER_APPS"] == APP
        assert created[0].environment["OPENCOMPUTER_BACKGROUND_APPS"] == APP
        assert created[0].environment["THOZHA_NATIVE_COMPUTER_CHILD"] == "1"
    finally:
        mac_desktop_mcp._close_persistent_computer_bridge()


def test_helper_failure_is_bounded_without_exposing_native_exception(windows_bridge):
    factory, created = windows_bridge
    windows_desktop.run_windows("status", {}, task_id=TASK, bridge_factory=factory)
    created[0].reply = {
        "ok": False,
        "error": {"code": "DESKTOP_BUSY", "message": "private window title"},
    }
    with pytest.raises(RuntimeError, match="DESKTOP_BUSY") as failure:
        windows_desktop.run_windows("status", {}, task_id=TASK, bridge_factory=factory)
    assert "private window title" not in str(failure.value)
    created[0].reply = {"ok": False, "error": {"code": "not a bounded code: secret"}}
    with pytest.raises(RuntimeError, match="NATIVE_WINDOWS_FAILED") as failure:
        windows_desktop.run_windows("status", {}, task_id=TASK, bridge_factory=factory)
    assert "secret" not in str(failure.value)


def test_native_dispatch_selects_windows_adapter(windows_bridge, monkeypatch):
    factory, created = windows_bridge
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", TASK)
    monkeypatch.setattr(mac_desktop_mcp, "_PersistentComputerBridge", factory)
    assert mac_desktop_mcp._run_opencomputer("status") == {"platform": "windows"}
    assert len(created) == 1
    assert mac_desktop_mcp._mac_control_allowed_apps() == {APP}


def test_screenshot_geometry_uses_physical_pixels_and_negative_monitor_origin():
    assert windows_desktop.screenshot_point_to_screen(
        100,
        50,
        width=800,
        height=600,
        scale=0.5,
        left=-1920,
        top=-200,
    ) == (-1720, -100)
    assert windows_desktop.screenshot_point_to_screen(
        799,
        599,
        width=800,
        height=600,
        scale=0.5,
        left=-1920,
        top=-200,
    ) == (-322, 998)
    for changes in (
        {"x": 800},
        {"x": True},
        {"scale": float("nan")},
        {"scale": 0},
        {"width": 0},
    ):
        values = {
            "x": 0,
            "y": 0,
            "width": 800,
            "height": 600,
            "scale": 0.5,
            "left": -1920,
            "top": 0,
        }
        with pytest.raises(ValueError, match="COORDINATE_OUTSIDE"):
            windows_desktop.screenshot_point_to_screen(**{**values, **changes})


def test_windows_tool_schema_matches_implemented_foreground_controls(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "win32")
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    definitions = {tool["name"]: tool for tool in mac_desktop_mcp.tool_list()}
    assert {
        "desktop_observe",
        "computer_use_observe",
        "desktop_action",
        "computer_use_action",
    } <= definitions.keys()
    assert (
        not {
            "open_app",
            "capture_screen",
            "get_active_app",
            "safari_youtube_search",
            "finder_open_file",
            "open_browser_workspace",
        }
        & definitions.keys()
    )
    action = definitions["desktop_action"]["inputSchema"]["properties"]
    assert action["interactionMode"]["enum"] == ["foreground"]
    assert "ctrl+l" in action["key"]["enum"] and "cmd+l" not in action["key"]["enum"]
    assert "url" not in action and "restartExisting" not in action
    assert definitions["computer_use_action"]["inputSchema"]["properties"]["direction"][
        "enum"
    ] == ["up", "down"]
    denied = mac_desktop_mcp.call_tool("open_app", {"name": "Notepad"})
    assert (
        denied["isError"] is True and "not implemented" in denied["content"][0]["text"]
    )


def _running_owner_task(tmp_path, objective=None):
    store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
    task = store.create_link_task(
        objective
        or (
            "Visually inspect the screenshot of org.thozha.fixture "
            "for this computer-use task."
        ),
        capability_scope=["assistant"],
        idempotency_key="windows-visual-observation",
        owner_actor="device:" + "b" * 32,
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    return store, task


def test_visual_observe_accepts_required_arguments_and_persists_scoped_evidence(
    monkeypatch, tmp_path
):
    store, task = _running_owner_task(tmp_path)
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "private-state"))
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", APP)
    monkeypatch.setenv("THOZHA_WINDOWS_CONTROL_APPS", json.dumps({APP: EXE}))
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_STORE", store)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", task["task_id"])
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_AUTO_AUTHORIZED", True)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", False)
    calls = []

    def native(operation, args):
        calls.append((operation, args))
        return {
            "state": {
                "pid": 100,
                "nodes": [{"id": 1, "role": "AXStaticText", "label": "Counter: 0"}],
                "windows": [],
            },
            "picture": {
                "data": PNG,
                "windowId": 2,
                "windowTitle": "Fixture",
                "displayId": 3,
                "width": 1,
                "height": 1,
                "scale": 1.0,
            },
        }

    monkeypatch.setattr(mac_desktop_mcp, "_run_opencomputer", native)
    try:
        result = mac_desktop_mcp.call_tool(
            "computer_use_observe", {"app": APP, "windowTitle": "Fixture"}
        )
        assert result["isError"] is False, result
        assert calls == [("visual_observe", {"app": APP, "windowTitle": "Fixture"})]
        data = json.loads(result["content"][0]["text"])
        assert result["content"][1]["data"] == PNG
        from pathlib import Path

        assert Path(data["screenshot_artifact"]).read_bytes() == base64.b64decode(PNG)
        event = next(
            event
            for event in store.events(task["task_id"])
            if event["event_type"] == "mac.desktop.visual_observed"
        )
        assert event["payload"]["app"] == APP
        assert event["payload"]["accessibility_node_count"] == 1
        assert event["payload"]["screenshot_sha256"]
        observation = mac_desktop_mcp._consume_computer_use_observation(
            data["observation_id"], APP
        )
        assert observation["task_id"] == task["task_id"]
        with pytest.raises(FileNotFoundError):
            mac_desktop_mcp._consume_computer_use_observation(
                data["observation_id"], APP
            )
    finally:
        store.close()


def test_computer_child_exposes_only_six_native_tools_and_rechecks_lifecycle(
    monkeypatch,
):
    from openjarvis.tasks import computer_children

    marker = object()
    checks = []
    active = True

    def validate(store, task_id):
        checks.append((store, task_id))
        if not active:
            raise PermissionError("parent cancelled")
        return {"recovery_json": json.dumps({"computer_app": APP})}

    monkeypatch.setattr(computer_children, "validate_computer_child", validate)
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "computer_child")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", TASK)
    monkeypatch.setattr(mac_desktop_mcp, "_supervisor_store", lambda: marker)
    assert {
        tool["name"] for tool in mac_desktop_mcp.tool_list()
    } == mac_desktop_mcp.COMPUTER_CHILD_TOOLS
    rejected = mac_desktop_mcp.call_tool(
        "background_research_read_repository", {"url": "https://github.com/owner/repo"}
    )
    assert (
        rejected["isError"] is True and "six scoped" in rejected["content"][0]["text"]
    )
    active = False
    assert mac_desktop_mcp.tool_list() == []
    assert mac_desktop_mcp.call_tool("desktop_status", {})["isError"] is True
    assert (
        mac_desktop_mcp._authorization_decision(
            "desktop_status", {}, stage="test"
        ).outcome
        == "DENIED"
    )
    with pytest.raises(PermissionError, match="COMPUTER_CHILD_CONTEXT_INVALID"):
        mac_desktop_mcp._run_opencomputer("status")
    assert len(checks) >= 5 and all(check == (marker, TASK) for check in checks)


def test_computer_child_preserves_exact_pending_approval_route(monkeypatch):
    from openjarvis.tasks import computer_children

    monkeypatch.setattr(
        computer_children,
        "validate_computer_child",
        lambda *_: {"recovery_json": json.dumps({"computer_app": APP})},
    )
    monkeypatch.setattr(mac_desktop_mcp, "_supervisor_store", lambda: object())
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "computer_child")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", TASK)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", False)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", APP)
    monkeypatch.setenv("THOZHA_WINDOWS_CONTROL_APPS", json.dumps({APP: EXE}))
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_authorization_decision",
        lambda *_args, **_kwargs: PolicyDecision("APPROVAL_REQUIRED", "exact approval"),
    )
    approvals = []
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_request_supervisor_approval",
        lambda name, args: approvals.append((name, args)) or {"pending": True},
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args: pytest.fail("pending approval must not dispatch"),
    )
    arguments = {"app": APP, "action": "launch", "interactionMode": "foreground"}
    assert mac_desktop_mcp.call_tool("desktop_action", arguments) == {"pending": True}
    assert approvals == [("desktop_action", arguments)]


def test_computer_child_cannot_expand_to_another_parent_authorized_app(
    monkeypatch, tmp_path
):
    from openjarvis.tasks import supervisor
    from openjarvis.tasks.computer_children import delegate_computer_work

    other = "org.thozha.other"
    store, parent = _running_owner_task(
        tmp_path, f"Use computer-use to inspect {APP} and {other}."
    )
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    with supervisor.bind_task(
        parent["task_id"],
        source="jarvis_link",
        scope="assistant",
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES["assistant"],
    ):
        child = delegate_computer_work(
            store,
            supervisor.current_task_context(),
            app=APP,
            query="Launch and inspect the inherited fixture application.",
        )["task_id"]
    run = store.link_task_run(child)
    store.start_link_task(
        child,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=["computer_child"],
        idempotency_key=run["idempotency_key"],
    )
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "computer_child")
    monkeypatch.setattr(mac_desktop_mcp, "_STORE", store)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", child)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", f"{APP},{other}")
    monkeypatch.setenv(
        "THOZHA_WINDOWS_CONTROL_APPS",
        json.dumps(
            {
                APP: EXE,
                other: r"C:\Thozha\Other.exe",
            }
        ),
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_request_supervisor_approval",
        lambda *_: pytest.fail("a child must not mint another-app approval"),
    )
    try:
        for consumed in (False, True):
            monkeypatch.setattr(
                mac_desktop_mcp,
                "_SUPERVISOR_APPROVAL_CONSUMED",
                consumed,
            )
            arguments = {
                "app": other,
                "action": "launch",
                "interactionMode": "foreground",
            }
            result = mac_desktop_mcp.call_tool("desktop_action", arguments)
            assert result["isError"] is True
            assert "one inherited application" in result["content"][0]["text"]
            assert (
                mac_desktop_mcp._authorization_decision(
                    "desktop_action",
                    arguments,
                    stage="test",
                ).outcome
                == "DENIED"
            )
            with pytest.raises(PermissionError, match="COMPUTER_CHILD_CONTEXT_INVALID"):
                mac_desktop_mcp._run_opencomputer("action", arguments)
        assert store.pending_approvals() == []
        monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", False)
        monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_AUTO_AUTHORIZED", True)
        raw = {
            "platform": "fixture",
            "allowedApps": [APP, other],
            "frontmostApp": other,
            "privateOtherWindow": "must not be returned",
            "apps": [
                {"bundleId": APP, "pid": 10},
                {"bundleId": other, "pid": 20, "name": "Private other app"},
            ],
        }
        monkeypatch.setattr(mac_desktop_mcp, "_run_opencomputer", lambda *_: raw.copy())
        status = mac_desktop_mcp.call_tool("desktop_status", {})
        assert status["isError"] is False, status
        status_data = json.loads(status["content"][0]["text"])
        assert status_data["allowedApps"] == [APP]
        assert status_data["frontmostApp"] == "outside task scope"
        assert "privateOtherWindow" not in status_data
        listed = mac_desktop_mcp.call_tool("desktop_apps", {})
        assert listed["isError"] is False, listed
        listed_data = json.loads(listed["content"][0]["text"])
        assert listed_data["apps"] == [{"bundleId": APP, "pid": 10}]
        assert set(listed_data) == {"apps", "elapsedMs"}
        redacted = mac_desktop_mcp._native_result_for_task(
            {
                "frontmostApp": other,
                "state": {"frontmostApp": other},
                "beforeSnapshot": {"frontmostApp": other},
                "afterSnapshot": {"frontmostApp": APP},
            }
        )
        assert redacted["frontmostApp"] == "outside task scope"
        assert redacted["state"]["frontmostApp"] == "outside task scope"
        assert redacted["beforeSnapshot"]["frontmostApp"] == "outside task scope"
        assert redacted["afterSnapshot"]["frontmostApp"] == APP
    finally:
        store.close()


@pytest.mark.skipif(
    sys.platform != "win32", reason="Windows .NET helper compile/self-test lane"
)
def test_compiled_windows_helper_headless_contract():
    helper = windows_desktop.VENDOR / "build" / "Thozha.WindowsControl.exe"
    assert helper.is_file(), (
        "Run windows_control/build.ps1 before the Windows native CI gate"
    )
    environment = {
        name: os.environ[name]
        for name in ("SystemRoot", "WINDIR", "TEMP", "TMP")
        if name in os.environ
    }
    result = subprocess.run(
        [str(helper), "--self-test"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
        env=environment,
    )
    assert json.loads(result.stdout) == {
        "ok": True,
        "selfTest": "geometry_protocol_only",
    }
