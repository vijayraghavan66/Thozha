from __future__ import annotations

import json
import plistlib

import pytest

from openjarvis import mac_desktop_mcp
from openjarvis.security.mcp_supervisor_bridge import (
    CONTROL_MCP_TOOLS,
    claim_consumed_mcp_approval,
    create_mcp_approval,
)
from openjarvis.tasks.supervisor import SupervisorStore
from openjarvis.tasks.task_workspace import TaskWorkspace


def test_exact_mac_app_allowlist_rejects_wildcards_and_malformed_values(monkeypatch):
    monkeypatch.setenv(
        "THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.example.fixture, com.example.notes"
    )
    assert mac_desktop_mcp._mac_control_allowed_apps() == {
        "com.example.fixture",
        "com.example.notes",
    }
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "*")
    assert mac_desktop_mcp._mac_control_allowed_apps() == frozenset()
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.example.fixture,../tmp")
    assert mac_desktop_mcp._mac_control_allowed_apps() == frozenset()


def test_native_control_fails_closed_for_non_macos_and_unapproved_app(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="NATIVE_MACOS_REQUIRED"):
        mac_desktop_mcp._run_opencomputer("status")

    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.example.fixture")
    with pytest.raises(PermissionError, match="APP_NOT_AUTHORIZED"):
        mac_desktop_mcp._run_opencomputer("observe", {"app": "com.apple.finder"})


def test_desktop_actions_require_exact_target_and_postcondition(monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    base = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Thozha Native Control Fixture",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 0",
        },
        "expected": {"selector": {"field": "label", "value": "Counter: 1"}},
    }
    assert mac_desktop_mcp._desktop_action_validation_error(base) is None
    warning = mac_desktop_mcp._desktop_action_approval_reason(base)
    assert "Foreground interruption warning" in warning
    assert "may launch or bring com.thozha.fixture forward" in warning
    assert "change keyboard focus" in warning
    assert "identifier increment" in warning
    assert mac_desktop_mcp._desktop_action_validation_error(
        {key: value for key, value in base.items() if key != "interactionMode"}
    )
    assert mac_desktop_mcp._desktop_action_validation_error(
        {**base, "path": "/tmp/host"}
    )
    assert mac_desktop_mcp._desktop_action_validation_error(
        {**base, "app": "com.apple.finder"}
    )
    assert mac_desktop_mcp._desktop_action_validation_error(
        {key: value for key, value in base.items() if key != "expected"}
    )
    assert mac_desktop_mcp._desktop_action_validation_error({**base, "action": "shell"})


def test_desktop_action_preflight_binds_expected_values_to_observed_state_controls():
    nodes = [
        {
            "id": 1,
            "role": "AXButton",
            "label": "Increment counter",
            "identifier": "increment",
            "value": "",
        },
        {
            "id": 2,
            "role": "AXStaticText",
            "label": "Counter: 0",
            "identifier": "counter-value",
            "value": "Counter: 0",
        },
    ]
    malformed = {
        "action": "click",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "increment"},
        },
        "expected": {
            "selector": {"field": "identifier", "value": "increment"},
            "valueContains": "Counter: 0",
        },
    }
    error = mac_desktop_mcp._desktop_action_state_preflight_error(malformed, nodes)
    assert error is not None
    assert "different Accessibility control" in error
    assert "no approval or action" in error.lower()
    suffixed_nodes = [
        nodes[0],
        {**nodes[1], "value": "Counter: 0 items", "label": "Counter: 0 items"},
    ]
    assert "different Accessibility control" in (
        mac_desktop_mcp._desktop_action_state_preflight_error(
            malformed, suffixed_nodes
        )
        or ""
    )

    same_control_after_state = {
        **malformed,
        "expected": {
            "selector": {"field": "identifier", "value": "increment"},
            "valueContains": "Counter: 1",
        },
    }
    transition_error = mac_desktop_mcp._desktop_action_state_preflight_error(
        same_control_after_state, nodes
    )
    assert transition_error is not None
    assert "explicit before value" in transition_error

    correctly_bound = {
        **malformed,
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 0",
        },
        "expected": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 1",
        },
    }
    assert mac_desktop_mcp._desktop_action_state_preflight_error(
        correctly_bound, nodes
    ) is None


def test_desktop_action_preflight_uses_exact_matches_for_short_state_values():
    args = {
        "action": "click",
        "selector": {"field": "identifier", "value": "open-action"},
        "precondition": {
            "selector": {"field": "identifier", "value": "open-action"}
        },
        "expected": {
            "selector": {"field": "identifier", "value": "open-action"},
            "valueContains": "Done",
        },
    }
    nodes = [
        {"role": "AXButton", "label": "Open record", "identifier": "open-action"},
        {"role": "AXStaticText", "label": "Result", "value": "Done"},
    ]

    error = mac_desktop_mcp._desktop_action_state_preflight_error(args, nodes)

    assert error is not None
    assert "different Accessibility control" in error

    short_args = {
        **args,
        "precondition": {
            "selector": {"field": "identifier", "value": "ready-state"},
            "valueContains": "Ready",
        },
        "expected": {
            "selector": {"field": "identifier", "value": "result-state"},
            "valueContains": "Open",
        },
    }
    short_substring_only = [
        nodes[0],
        {"role": "AXStaticText", "identifier": "ready-state", "value": "Ready"},
        {"role": "AXStaticText", "identifier": "other-state", "value": "Opening record"},
    ]
    assert mac_desktop_mcp._desktop_action_state_preflight_error(
        short_args, short_substring_only
    ) is None
    short_token_on_other_control = [
        nodes[0],
        {"role": "AXStaticText", "identifier": "ready-state", "value": "Ready"},
        {"role": "AXStaticText", "identifier": "other-state", "value": "Open record"},
    ]
    assert "another Accessibility control" in (
        mac_desktop_mcp._desktop_action_state_preflight_error(
            short_args, short_token_on_other_control
        )
        or ""
    )

def test_desktop_action_preflight_refuses_an_already_satisfied_after_state():
    args = {
        "action": "click",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 1",
        },
        "expected": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 1",
        },
    }
    nodes = [
        {"role": "AXButton", "label": "Increment counter", "identifier": "increment"},
        {
            "role": "AXStaticText",
            "label": "Counter: 1",
            "identifier": "counter-value",
            "value": "Counter: 1",
        },
    ]

    error = mac_desktop_mcp._desktop_action_state_preflight_error(args, nodes)

    assert error is not None
    assert "already satisfied before the action" in error


def test_desktop_action_approval_reason_renders_exact_safe_state_transition():
    args = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Thozha Native Control Fixture",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 0",
        },
        "expected": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 1",
        },
    }

    reason = mac_desktop_mcp._desktop_action_approval_reason(args)

    assert "counter-value contains 'Counter: 0'" in reason
    assert "counter-value contains 'Counter: 1' afterward" in reason


def test_desktop_action_preflight_prevents_misbound_approval_request(
    monkeypatch,
):
    from openjarvis.security.authorization_policy import PolicyDecision

    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "a" * 32)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_AUTO_AUTHORIZED", True)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    decisions = []

    def decide(name, arguments, *, stage):
        decisions.append((name, stage))
        if name == "desktop_action":
            return PolicyDecision("APPROVAL_REQUIRED", "exact click needs approval")
        return PolicyDecision("ALLOWED_AUTOMATICALLY", "app is in task scope")

    monkeypatch.setattr(mac_desktop_mcp, "_authorization_decision", decide)
    monkeypatch.setattr(mac_desktop_mcp, "_record_desktop_event", lambda *a, **k: True)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args, **_kwargs: {
            "nodes": [
                {
                    "role": "AXButton",
                    "label": "Increment counter",
                    "identifier": "increment",
                },
                {
                    "role": "AXStaticText",
                    "label": "Counter: 0",
                    "identifier": "counter-value",
                    "value": "Counter: 0",
                },
            ]
        },
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_request_supervisor_approval",
        lambda *_args, **_kwargs: pytest.fail("approval must not be requested"),
    )
    malformed = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Thozha Native Control Fixture",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "increment"},
        },
        "expected": {
            "selector": {"field": "identifier", "value": "increment"},
            "valueContains": "Counter: 0",
        },
    }

    result = mac_desktop_mcp.call_tool("desktop_action", malformed)

    assert result["isError"] is True
    assert "different Accessibility control" in result["content"][0]["text"]
    assert decisions == [
        ("desktop_action", "enforcement"),
        ("desktop_observe", "preflight"),
    ]


def test_desktop_action_does_not_use_action_approval_to_expand_observation_scope(
    monkeypatch,
):
    from openjarvis.security.authorization_policy import PolicyDecision

    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "a" * 32)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_authorization_decision",
        lambda *_args, **_kwargs: PolicyDecision(
            "APPROVAL_REQUIRED", "read-only observation is outside task scope"
        ),
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args, **_kwargs: pytest.fail(
            "out-of-scope UI must not be observed before owner authorization"
        ),
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_request_supervisor_approval",
        lambda *_args, **_kwargs: pytest.fail(
            "an action approval must not silently expand observation scope"
        ),
    )
    args = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Fixture",
        "selector": {"field": "identifier", "value": "submit"},
        "precondition": {"selector": {"field": "identifier", "value": "state"}},
        "expected": {"selector": {"field": "identifier", "value": "state"}},
    }

    result = mac_desktop_mcp.call_tool("desktop_action", args)

    assert result["isError"] is True
    assert "does not authorize read-only observation" in result["content"][0]["text"]


def test_non_interrupting_mode_allows_only_bounded_accessibility_click(monkeypatch, tmp_path):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    monkeypatch.setenv("THOZHA_MAC_BACKGROUND_AX_APPS", "com.thozha.fixture")
    bundle_path = tmp_path / "ThozhaFixture.app"
    (bundle_path / "Contents").mkdir(parents=True)
    (bundle_path / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.thozha.fixture", "ThozhaBackgroundAXSafe": True})
    )
    monkeypatch.setenv(
        "THOZHA_MAC_BACKGROUND_AX_APP_PATHS",
        json.dumps({"com.thozha.fixture": str(bundle_path)}),
    )
    base = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "non_interrupting",
        "windowTitle": "Thozha Native Control Fixture",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {"selector": {"field": "identifier", "value": "counter-value"}, "valueContains": "Counter: 0"},
        "expected": {"selector": {"field": "label", "value": "Counter: 1"}},
    }
    assert mac_desktop_mcp._desktop_action_validation_error(base) is None
    assert "without pointer or keyboard events" in mac_desktop_mcp._desktop_action_approval_reason(base)
    monkeypatch.setenv("THOZHA_MAC_BACKGROUND_AX_APPS", "com.example.unreviewed")
    assert "background AX allowlist" in mac_desktop_mcp._desktop_action_validation_error(base)
    monkeypatch.setenv("THOZHA_MAC_BACKGROUND_AX_APPS", "com.thozha.fixture")
    launch = {
        "app": "com.thozha.fixture",
        "action": "launch",
        "interactionMode": "non_interrupting",
    }
    assert mac_desktop_mcp._desktop_action_validation_error(launch) is None
    foreground_launch = {"app": "com.thozha.fixture", "action": "launch", "interactionMode": "foreground"}
    foreground_warning = mac_desktop_mcp._desktop_action_approval_reason(foreground_launch)
    assert "Foreground interruption warning" in foreground_warning
    assert "bring it forward" in foreground_warning
    monkeypatch.setenv("THOZHA_MAC_BACKGROUND_AX_APP_PATHS", "{}")
    assert "LSUIElement test bundle path" in mac_desktop_mcp._desktop_action_validation_error(launch)
    monkeypatch.setenv(
        "THOZHA_MAC_BACKGROUND_AX_APP_PATHS",
        json.dumps({"com.thozha.fixture": str(bundle_path)}),
    )
    for action in ("type_text", "press_key"):
        candidate = {**base, "action": action}
        assert "Non-interrupting mode supports only" in mac_desktop_mcp._desktop_action_validation_error(candidate)


def test_existing_app_restart_requires_exact_foreground_launch_approval(monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    request = {
        "app": "com.thozha.fixture",
        "action": "launch",
        "interactionMode": "foreground",
        "restartExisting": True,
    }
    assert mac_desktop_mcp._desktop_action_validation_error(request) is None
    reason = mac_desktop_mcp._desktop_action_approval_reason(request)
    assert "close the existing com.thozha.fixture instance" in reason
    assert "relaunch the same allowlisted app" in reason
    assert mac_desktop_mcp._desktop_action_validation_error(
        {**request, "interactionMode": "non_interrupting"}
    )
    assert mac_desktop_mcp._desktop_action_validation_error(
        {**request, "action": "click"}
    )
    assert mac_desktop_mcp._desktop_action_validation_error(
        {**request, "restartExisting": "true"}
    )


def test_safari_url_launch_is_https_only_foreground_and_exactly_approved(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    request = {
        "app": "com.apple.Safari",
        "action": "launch",
        "interactionMode": "foreground",
        "url": "https://www.youtube.com/",
    }
    assert mac_desktop_mcp._desktop_action_validation_error(request) is None
    reason = mac_desktop_mcp._desktop_action_approval_reason(request)
    assert "https://www.youtube.com/" in reason
    assert "does not issue a close-tab action" in reason
    assert "Foreground interruption warning" in reason
    private_url_reason = mac_desktop_mcp._desktop_action_approval_reason(
        {**request, "url": "https://example.test/reset/account-123?token=secret-value#private"}
    )
    assert "https://example.test/[path hidden]?[query hidden]#[fragment hidden]" in private_url_reason
    assert "account-123" not in private_url_reason
    assert "secret-value" not in private_url_reason
    assert "private" not in private_url_reason

    for invalid in (
        {**request, "url": "http://www.youtube.com/"},
        {**request, "url": "https://user:secret@www.youtube.com/"},
        {**request, "url": "file:///Users/test/private"},
        {**request, "url": "https://www.youtube.com/\n"},
        {**request, "url": "https://www.youtube.com:bad/"},
        {**request, "app": "com.apple.finder"},
        {**request, "interactionMode": "non_interrupting"},
        {**request, "action": "click"},
    ):
        assert mac_desktop_mcp._desktop_action_validation_error(invalid)

    schema = next(
        tool["inputSchema"]
        for tool in mac_desktop_mcp.tool_list()
        if tool["name"] == "desktop_action"
    )
    assert schema["properties"]["url"]["maxLength"] == 2048


def test_safari_launch_url_is_forwarded_unchanged_to_native_adapter(monkeypatch, tmp_path):
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    helper = tmp_path / "native-helper"
    helper.touch()
    node = tmp_path / "node"
    invocation = tmp_path / "invocation.json"
    node.write_text(
        '#!/bin/sh\ncat > "$THOZHA_TEST_INVOCATION"\nprintf \'%s\\n\' \'{"ok":true,"result":{"verified":true}}\'\n'
    )
    node.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    monkeypatch.setenv("THOZHA_TEST_INVOCATION", str(invocation))
    monkeypatch.setenv("THOZHA_OPENCOMPUTER_NATIVE", str(helper))
    args = {
        "app": "com.apple.Safari",
        "action": "launch",
        "interactionMode": "foreground",
        "url": "https://www.youtube.com/",
    }

    result = mac_desktop_mcp._run_opencomputer("action", args)

    assert result["verified"] is True
    request = json.loads(invocation.read_text())
    assert request["args"] == args


def test_native_child_uses_fixed_helper_and_disables_duplicate_approval_and_logs(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.example.fixture")
    helper = tmp_path / "native-helper"
    helper.touch()
    node = tmp_path / "node"
    invocation = tmp_path / "invocation.json"
    node.write_text(
        '#!/bin/sh\ncat > "$THOZHA_TEST_INVOCATION"\nprintf \'%s\\n\' \'{"ok":true,"result":{"platform":"macOS","accessibility":false}}\'\n'
    )
    node.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    monkeypatch.setenv("THOZHA_TEST_INVOCATION", str(invocation))
    monkeypatch.setenv("THOZHA_OPENCOMPUTER_NATIVE", str(helper))

    result = mac_desktop_mcp._run_opencomputer("status")

    assert result["accessibility"] is False
    request = json.loads(invocation.read_text())
    assert request["nativePath"] == str(helper)
    assert request["operation"] == "status"
    assert request["args"] == {}


def test_supervisor_visual_actions_reuse_one_task_scoped_native_process(
    monkeypatch, tmp_path
):
    import sys

    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "a" * 32)
    monkeypatch.setattr(mac_desktop_mcp, "_NATIVE_OVERLAY_PERSISTENT", True)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    helper = tmp_path / "native-helper"
    helper.touch()
    node = tmp_path / "node"
    node.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "for line in sys.stdin:\n"
        " request=json.loads(line)\n"
        " print(json.dumps({'ok':True,'result':{'pid':os.getpid(),'operation':request['operation']}}), flush=True)\n"
    )
    node.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    monkeypatch.setenv("THOZHA_OPENCOMPUTER_NATIVE", str(helper))
    mac_desktop_mcp._close_persistent_computer_bridge()
    try:
        first = mac_desktop_mcp._run_opencomputer(
            "visual_action", {"app": "com.thozha.fixture", "action": "move"}
        )
        second = mac_desktop_mcp._run_opencomputer(
            "visual_action", {"app": "com.thozha.fixture", "action": "click"}
        )
        assert first["pid"] == second["pid"]
        assert second["operation"] == "visual_action"
        assert mac_desktop_mcp._PERSISTENT_COMPUTER_BRIDGE is not None
        assert mac_desktop_mcp._PERSISTENT_COMPUTER_BRIDGE.process.poll() is None
    finally:
        mac_desktop_mcp._close_persistent_computer_bridge()


def test_browser_native_child_uses_task_profile_and_internal_browser_only(monkeypatch, tmp_path):
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "a" * 32)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    helper = tmp_path / "native-helper"
    helper.touch()
    profile = tmp_path / "task" / "BrowserProfile"
    monkeypatch.setattr(
        TaskWorkspace,
        "ensure_browser_profile",
        lambda _self: profile,
    )
    node = tmp_path / "node"
    profile_capture = tmp_path / "profile.txt"
    node.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$OPENCOMPUTER_AGENT_PROFILE" > "$PROFILE_CAPTURE"\n'
        "printf '%s\\n' '{\"ok\":true,\"result\":{\"opened\":true}}'\n"
    )
    node.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    monkeypatch.setenv("PROFILE_CAPTURE", str(profile_capture))
    monkeypatch.setenv("THOZHA_OPENCOMPUTER_NATIVE", str(helper))

    result = mac_desktop_mcp._run_opencomputer(
        "browser", {"url": "https://example.test/research"}
    )

    assert result["opened"] is True
    assert profile_capture.read_text().strip() == str(profile)


def test_browser_native_child_rejects_credential_bearing_urls(monkeypatch, tmp_path):
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "a" * 32)
    monkeypatch.setattr(
        TaskWorkspace,
        "ensure_browser_profile",
        lambda _self: tmp_path / "profile",
    )
    with pytest.raises(ValueError, match="BROWSER_URL_UNSUPPORTED"):
        mac_desktop_mcp._run_opencomputer(
            "browser", {"url": "https://user:pass@example.test/"}
        )


def test_native_helper_timeout_is_reported_without_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(mac_desktop_mcp.sys, "platform", "darwin")
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.example.fixture")
    helper = tmp_path / "native-helper"
    helper.touch()
    node = tmp_path / "node"
    node.write_text("#!/bin/sh\nexit 0\n")
    node.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    monkeypatch.setenv("THOZHA_OPENCOMPUTER_NATIVE", str(helper))
    calls = 0

    def timeout(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise mac_desktop_mcp.subprocess.TimeoutExpired("node", 22)

    monkeypatch.setattr(mac_desktop_mcp.subprocess, "run", timeout)
    with pytest.raises(TimeoutError, match="no retry"):
        mac_desktop_mcp._run_opencomputer("status")
    assert calls == 1


def test_desktop_mutation_uses_existing_mcp_supervisor_approval_set():
    assert "desktop_action" in CONTROL_MCP_TOOLS
    assert "safari_youtube_search" in CONTROL_MCP_TOOLS


def test_safari_youtube_search_requires_exact_safari_allowlist_and_query(monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    args = {"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"}
    assert mac_desktop_mcp._safari_youtube_search_validation_error(args) is None
    approval_reason = mac_desktop_mcp._safari_youtube_search_approval_reason(args)
    assert "Avengers Doomsday trailer" in approval_reason
    assert "https://www.youtube.com/" in approval_reason
    assert "agent-owned Safari MCP window" in approval_reason
    assert "No existing Safari tab will be selected" in approval_reason
    assert "exact Safari app and query" in mac_desktop_mcp._safari_youtube_search_validation_error(
        {**args, "url": "https://example.com"}
    )
    assert "administrator's exact Mac allowlist" in mac_desktop_mcp._safari_youtube_search_validation_error(
        {**args, "app": "com.apple.finder"}
    )
    assert "printable characters" in mac_desktop_mcp._safari_youtube_search_validation_error(
        {**args, "query": " Avengers"}
    )
    assert "letters or numbers" in mac_desktop_mcp._safari_youtube_search_validation_error(
        {**args, "query": "---"}
    )

    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    schema = next(
        tool["inputSchema"]
        for tool in mac_desktop_mcp.tool_list()
        if tool["name"] == "safari_youtube_search"
    )
    assert schema["properties"]["app"]["enum"] == ["com.apple.Safari"]
    assert schema["properties"]["query"]["maxLength"] == 120


def test_research_child_exposes_only_fixed_public_github_reader(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "research")

    names = {tool["name"] for tool in mac_desktop_mcp.tool_list()}

    assert names == {"background_research_read_repository"}
    denied = mac_desktop_mcp.call_tool("desktop_action", {})
    assert denied["isError"] is True
    assert "fixed owner-scoped GitHub reader" in denied["content"][0]["text"]


def test_verification_child_exposes_only_fixed_public_github_reader(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "verification")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_SOURCE", "jarvis_link")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_SCOPE", "verification_child")

    names = {tool["name"] for tool in mac_desktop_mcp.tool_list()}

    assert names == {"background_research_read_repository"}
    denied = mac_desktop_mcp.call_tool("background_research_save_report", {})
    assert denied["isError"] is True


def test_safari_youtube_scope_expansion_requires_exact_one_use_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    task = store.create_link_task(
        "Open Safari and search YouTube for Avengers Doomsday teaser",
        capability_scope=["assistant"],
        idempotency_key="safari-youtube-search-20261130-1",
        owner_actor="device:" + "f" * 32,
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    args = {"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"}
    approval, operation, target, digest = create_mcp_approval(
        store,
        task_id=task["task_id"],
        source="jarvis_link",
        scope="assistant",
        tool="safari_youtube_search",
        arguments=args,
    )
    assert operation == "mcp:jarvis_mac:safari_youtube_search"
    assert target == "com.apple.Safari"
    assert store.decide_approval(
        approval,
        decision="approve",
        expected_digest=digest,
        task_id=task["task_id"],
        actor="test-phone",
        nonce="safari-youtube-approval-nonce1",
    )
    assert store.consume_approval(
        approval,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=args,
    )
    assert claim_consumed_mcp_approval(
        store,
        approval_id=approval,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=args,
        expected_digest=digest,
    )
    assert not claim_consumed_mcp_approval(
        store,
        approval_id=approval,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments={**args, "query": "another query"},
        expected_digest=digest,
    )
    store.close()


def test_safari_search_fails_closed_without_a_bound_supervisor_task(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", False)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    captured = {}
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_request_supervisor_approval",
        lambda name, args: captured.update(name=name, args=args) or {"isError": True},
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_record_desktop_event",
        lambda *_args, **_kwargs: pytest.fail("browser audit must not start before approval"),
    )

    args = {"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"}
    result = mac_desktop_mcp.call_tool("safari_youtube_search", args)

    assert result["isError"] is True
    assert captured == {}
    assert "no Supervisor task is bound" in result["content"][0]["text"]


def test_safari_search_runs_only_after_consumed_exact_approval(monkeypatch, tmp_path):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", True)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_USED", False)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_ID", "a" * 32)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "b" * 32)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_OPERATION", "mcp:jarvis_mac:safari_youtube_search")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TARGET", "com.apple.Safari")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_DIGEST", "c" * 64)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    monkeypatch.setattr(mac_desktop_mcp, "_authorize_consumed_supervisor_operation", lambda *_: True)
    events = []
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_record_desktop_event",
        lambda stage, **kwargs: events.append((stage, kwargs)) or True,
    )
    monkeypatch.setattr(
        TaskWorkspace,
        "ensure_safari_evidence_dir",
        lambda _self: tmp_path,
    )
    invoked = {}

    def run_search(**kwargs):
        invoked.update(kwargs)
        return {
            "final_url": "https://www.youtube.com/results?search_query=Avengers+Doomsday+trailer",
            "page_title": "Avengers Doomsday trailer - YouTube",
            "result_count": 1,
            "result_titles": ["Official trailer"],
            "result_urls": ["https://www.youtube.com/watch?v=abc"],
            "screenshot_artifact": str(tmp_path / "youtube-search-results.png"),
            "foreground_before": "not in authorized app list",
            "foreground_after": "com.apple.Safari",
            "foreground_changed": True,
        }

    monkeypatch.setattr("openjarvis.safari_mcp.run_youtube_search", run_search)
    args = {"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"}
    result = mac_desktop_mcp.call_tool("safari_youtube_search", args)

    assert result["isError"] is False
    assert "completed_and_verified" not in result["content"][0]["text"]
    assert "https://www.youtube.com/results?search_query=" in result["content"][0]["text"]
    assert invoked["query"] == args["query"]
    assert invoked["task_id"] == "b" * 32
    assert [stage for stage, _kwargs in events] == ["safari_search_started", "safari_search_completed"]


def test_vendored_native_helper_contains_no_second_approval_policy():
    vendor = mac_desktop_mcp.MAC_CONTROL_VENDOR
    assert not (vendor / "native" / "ApprovalPolicy.swift").exists()
    for relative in (
        "native/main.swift",
        "native/ActivityOverlay.swift",
        "native/ActivityViews.swift",
    ):
        source = (vendor / relative).read_text(encoding="utf-8")
        assert "ApprovalPolicy" not in source
        assert "ApprovalDesk" not in source
        assert "ApprovalRequest" not in source


def test_native_overlay_guidance_is_nonactivating_clickthrough_and_demand_driven():
    vendor = mac_desktop_mcp.MAC_CONTROL_VENDOR
    overlay = (vendor / "native" / "ActivityOverlay.swift").read_text(encoding="utf-8")
    views = (vendor / "native" / "ActivityViews.swift").read_text(encoding="utf-8")

    assert "var guidanceOnly = ProcessInfo.processInfo.environment" in overlay
    assert "guard enabled, timer == nil else { return }" in overlay
    assert "Timer.scheduledTimer(withTimeInterval:1.0/30.0" in overlay
    assert "panel.ignoresMouseEvents = guidanceOnly ||" in overlay
    assert "let offered = guidanceOnly ? []" in overlay
    assert "override var canBecomeKey: Bool { false }" in overlay
    assert "override var canBecomeMain: Bool { false }" in overlay
    assert "ignoresMouseEvents = true" in overlay
    assert "final class TargetHighlightPanel: AnnotationPanel" in overlay
    assert "guard guidanceOnly, let targetElement = targetElement" in overlay
    assert "targetPID == app.processIdentifier" in overlay
    assert "highlight.orderOut(nil)" in overlay
    assert "final class TargetHighlightView: NSView" in views
    assert "drawText(supervisorStatus ?? \"Working\"" in views
    assert "let compactWidth: CGFloat = guidanceOnly ? 196" in overlay
    assert "CGEventPost" not in overlay + views
    assert "CGWarpMouseCursorPosition" not in overlay + views
    init_body = overlay.split("init(pointer:", 1)[1].split("private func startTimer", 1)[0]
    assert "Timer.scheduledTimer" not in init_body


def test_desktop_action_approval_is_exact_and_one_use(tmp_path, monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    task = store.create_link_task(
        "Click the fixture counter",
        capability_scope=["assistant"],
        idempotency_key="desktop-action-approval-20261129-1",
        owner_actor="device:" + "d" * 32,
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    args = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Thozha Native Control Fixture",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 0",
        },
        "expected": {"selector": {"field": "label", "value": "Counter: 1"}},
    }
    approval, operation, target, digest = create_mcp_approval(
        store,
        task_id=task["task_id"],
        source="jarvis_link",
        scope="assistant",
        tool="desktop_action",
        arguments=args,
    )
    assert operation == "mcp:jarvis_mac:desktop_action"
    assert target == "com.thozha.fixture"
    assert store.decide_approval(
        approval,
        decision="approve",
        expected_digest=digest,
        task_id=task["task_id"],
        actor="test-phone",
        nonce="desktop-action-approval-nonce1",
    )
    assert store.consume_approval(
        approval,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=args,
    )
    assert claim_consumed_mcp_approval(
        store,
        approval_id=approval,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments=args,
        expected_digest=digest,
    )
    assert not claim_consumed_mcp_approval(
        store,
        approval_id=approval,
        task_id=task["task_id"],
        operation=operation,
        target=target,
        arguments={**args, "app": "com.apple.finder"},
        expected_digest=digest,
    )
    store.close()


def test_desktop_action_requires_persisted_audit_start_before_native_dispatch(
    monkeypatch,
):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", True)
    monkeypatch.setattr(
        mac_desktop_mcp, "_authorize_consumed_supervisor_operation", lambda *_: True
    )
    monkeypatch.setattr(
        mac_desktop_mcp, "_record_desktop_event", lambda *_args, **_kwargs: False
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args, **_kwargs: pytest.fail(
            "native dispatch must not happen without a durable audit start"
        ),
    )
    monkeypatch.setattr(mac_desktop_mcp, "_desktop_action_preflight_error", lambda _args: None)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    args = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Thozha Native Control Fixture",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 0",
        },
        "expected": {"selector": {"field": "label", "value": "Counter: 1"}},
    }
    result = mac_desktop_mcp.call_tool("desktop_action", args)
    assert result["isError"] is True
    assert "audit trail" in result["content"][0]["text"]


def test_verified_desktop_action_returns_success_without_reclaiming_approval(monkeypatch):
    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", True)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_USED", False)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_ID", "a" * 32)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", "b" * 32)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_OPERATION", "mcp:jarvis_mac:desktop_action")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TARGET", "com.thozha.fixture")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_DIGEST", "c" * 64)
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")

    authorization_calls = 0
    events = []

    def authorize(_name, _args):
        nonlocal authorization_calls
        authorization_calls += 1
        return authorization_calls == 1

    monkeypatch.setattr(mac_desktop_mcp, "_authorize_consumed_supervisor_operation", authorize)
    monkeypatch.setattr(mac_desktop_mcp, "_desktop_action_preflight_error", lambda _args: None)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_record_desktop_event",
        lambda stage, **kwargs: events.append((stage, kwargs)) or True,
    )
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args, **_kwargs: {
            "verified": True,
            "app": "com.thozha.fixture",
            "action": "click",
            "control": {"role": "AXButton", "identifier": "increment"},
            "preconditionEvidence": {"observedValue": "Counter: 0"},
            "verificationEvidence": {"observedValue": "Counter: 1"},
        },
    )
    args = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Thozha Native Control Fixture",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 0",
        },
        "expected": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 1",
        },
    }

    result = mac_desktop_mcp.call_tool("desktop_action", args)

    assert result["isError"] is False
    assert '"status": "completed_and_verified"' in result["content"][0]["text"]
    assert authorization_calls == 1
    assert [stage for stage, _ in events] == ["dispatch_started", "dispatch_completed"]


def test_desktop_action_creates_exact_pending_supervisor_approval_without_dispatch(
    monkeypatch, tmp_path
):
    db_path = tmp_path / "isolated-supervisor.db"
    owner = "device:" + "e" * 32
    store = SupervisorStore(str(db_path))
    task = store.create_link_task(
        "Increment the disposable native fixture counter",
        capability_scope=["assistant"],
        idempotency_key="native-fixture-supervisor-approval-1",
        owner_actor=owner,
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    store.close()

    monkeypatch.setattr(mac_desktop_mcp, "MODE", "control")
    monkeypatch.setattr(mac_desktop_mcp, "_STORE", None)
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_TASK_ID", task["task_id"])
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_SOURCE", "jarvis_link")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_SCOPE", "assistant")
    monkeypatch.setattr(mac_desktop_mcp, "_SUPERVISOR_APPROVAL_CONSUMED", False)
    monkeypatch.setattr(mac_desktop_mcp, "_desktop_action_preflight_error", lambda _args: None)
    monkeypatch.setenv("JARVIS_SUPERVISOR_DB", str(db_path))
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args, **_kwargs: pytest.fail(
            "pending approval must not dispatch native input"
        ),
    )
    args = {
        "app": "com.thozha.fixture",
        "pid": 29013,
        "action": "click",
        "interactionMode": "foreground",
        "selector": {"field": "identifier", "value": "increment"},
        "precondition": {
            "selector": {"field": "identifier", "value": "counter-value"},
            "valueContains": "Counter: 0",
        },
        "expected": {"selector": {"field": "label", "value": "Counter: 1"}},
        "windowTitle": "Thozha Native Control Fixture",
    }
    result = mac_desktop_mcp.call_tool("desktop_action", args)
    text = result["content"][0]["text"]
    approval_id = text.split("approval_id=", 1)[1].split(")", 1)[0]

    check = SupervisorStore(str(db_path), run_recovery=False)
    approval = check.approval(approval_id)
    assert approval["status"] == "PENDING"
    assert approval["operation"] == "mcp:jarvis_mac:desktop_action"
    assert approval["target"] == "com.thozha.fixture"
    assert "Click identifier increment" in approval["reason"]
    assert "contains 'Counter: 0'" in approval["reason"]
    assert "Counter: 1" in approval["reason"]
    assert approval["safe_args"] == args
    assert any(
        event["event_type"] == "mac_control.authorization_required"
        for event in check.events(task["task_id"])
    )
    authorization = next(
        event for event in check.events(task["task_id"])
        if event["event_type"] == "mac_control.authorization_required"
    )
    assert authorization["payload"]["task_workspace_id"].startswith("tw_")
    assert authorization["payload"]["desktop_session_id"].startswith("mac_")
    check.close()


def test_type_text_approval_summary_hides_the_entered_contents(monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.thozha.fixture")
    args = {
        "app": "com.thozha.fixture",
        "action": "type_text",
        "interactionMode": "foreground",
        "windowTitle": "Fixture",
        "selector": {"field": "identifier", "value": "sample-input"},
        "precondition": {"selector": {"field": "identifier", "value": "sample-input"}},
        "text": "private sample text",
        "context": "enter a non-sensitive fixture value",
        "expected": {
            "selector": {"field": "identifier", "value": "sample-input"},
            "valueContains": "private sample text",
        },
    }
    summary = mac_desktop_mcp._desktop_action_approval_reason(args)
    assert f"Type {len('private sample text')} characters" in summary
    assert "private sample text" not in summary
    assert "[sensitive value omitted]" in summary
    assert "sample-input" not in summary
    assert "[control value omitted]" in summary


def test_desktop_action_approval_summary_hides_unreviewed_selector_values():
    args = {
        "app": "com.thozha.fixture",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "Fixture",
        "selector": {"field": "label", "value": "Vijay Raghavan medical records"},
        "precondition": {
            "selector": {"field": "identifier", "value": "profile-vijay-25589"}
        },
        "expected": {
            "selector": {"field": "identifier", "value": "profile-vijay-25589"}
        },
    }
    summary = mac_desktop_mcp._desktop_action_approval_reason(args)
    assert "Vijay Raghavan" not in summary
    assert "medical records" not in summary
    assert "profile-vijay-25589" not in summary
    assert summary.count("[control value omitted]") >= 3
