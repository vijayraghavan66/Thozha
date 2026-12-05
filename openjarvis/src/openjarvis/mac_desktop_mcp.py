"""Local MCP bridge used by the OpenJarvis/Codex integration."""
from __future__ import annotations

import asyncio
import atexit
import base64
import hashlib
import json
import os
import platform
import plistlib
import queue
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import psutil

from openjarvis.security.authorization_policy import task_authorization_scope
from openjarvis.security.mac_mcp_policy import (
    open_app_mcp_enabled,
    record_open_app_event,
)
from openjarvis.security.private_files import (
    check_private_file,
    ensure_private_directory,
    read_private_bytes,
    write_private_bytes,
)
from openjarvis.tasks.task_workspace import TaskWorkspace

MODE = os.environ.get("JARVIS_DESKTOP_MODE", "basic").lower()
SENSITIVE = re.compile(r"\b(send|submit|delete|remove|purchase|buy|pay|transfer|publish|post|share|approve|confirm|place order)\b", re.I)
_SUPERVISOR_APPROVAL_CONSUMED = os.environ.get("JARVIS_SUPERVISOR_APPROVED_OPERATION") == "1"
_SUPERVISOR_APPROVAL_USED = False
_SUPERVISOR_OPERATION_VERIFIED = False
_SUPERVISOR_APPROVAL_ID = os.environ.get("JARVIS_SUPERVISOR_APPROVAL_ID", "")
_SUPERVISOR_TASK_ID = os.environ.get("JARVIS_SUPERVISOR_TASK_ID", "")
_SUPERVISOR_SOURCE = os.environ.get("JARVIS_SUPERVISOR_TASK_SOURCE", "")
_SUPERVISOR_SCOPE = os.environ.get("JARVIS_SUPERVISOR_TASK_SCOPE", "")
_SUPERVISOR_OPERATION = os.environ.get("JARVIS_SUPERVISOR_OPERATION", "")
_SUPERVISOR_TARGET = os.environ.get("JARVIS_SUPERVISOR_TARGET", "")
_SUPERVISOR_DIGEST = os.environ.get("JARVIS_SUPERVISOR_OPERATION_DIGEST", "")
_SUPERVISOR_AUTO_AUTHORIZED = os.environ.get("JARVIS_SUPERVISOR_AUTO_AUTHORIZED") == "1"
_STORE = None
_NATIVE_OVERLAY_PERSISTENT = False
_PERSISTENT_COMPUTER_BRIDGE = None
_PERSISTENT_COMPUTER_BRIDGE_LOCK = threading.Lock()
MAC_CONTROL_VENDOR = Path(__file__).resolve().parent / "mac_control_vendor" / "opencomputer"
MAC_CONTROL_BRIDGE = MAC_CONTROL_VENDOR / "thozha-bridge.mjs"
COMPUTER_CHILD_TOOLS = frozenset({
    "desktop_status", "desktop_apps", "desktop_observe", "computer_use_observe",
    "desktop_action", "computer_use_action",
})


class _PersistentComputerBridge:
    """Keep one task-scoped native helper alive so its overlay remains visible."""

    def __init__(self, *, command: list[str], env: dict[str, str], signature: tuple[str, ...]):
        self.signature = signature
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0),
        )
        self.responses: queue.Queue[str | None] = queue.Queue()
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read, name="thozha-native-overlay", daemon=True)
        self.reader.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.responses.put(line)
        finally:
            self.responses.put(None)

    def request(self, request: dict[str, Any], *, timeout: float = 22.0) -> dict[str, Any]:
        with self.lock:
            if self.process.poll() is not None or self.process.stdin is None:
                raise RuntimeError("Persistent native overlay helper exited")
            self.process.stdin.write(json.dumps(request, separators=(",", ":")) + "\n")
            self.process.stdin.flush()
            try:
                line = self.responses.get(timeout=timeout)
            except queue.Empty as exc:
                self.close()
                raise TimeoutError("Native computer request timed out; no retry was attempted") from exc
            if line is None:
                raise RuntimeError("Persistent native overlay helper exited without a result")
            try:
                response = json.loads(line)
            except json.JSONDecodeError as exc:
                self.close()
                raise RuntimeError("OpenComputer adapter returned an invalid response") from exc
            if not isinstance(response, dict):
                self.close()
                raise RuntimeError("OpenComputer adapter returned an invalid response")
            return response

    def close(self) -> None:
        process = self.process
        if process.poll() is not None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)


def _close_persistent_computer_bridge() -> None:
    global _PERSISTENT_COMPUTER_BRIDGE
    bridge, _PERSISTENT_COMPUTER_BRIDGE = _PERSISTENT_COMPUTER_BRIDGE, None
    if bridge is not None:
        bridge.close()


atexit.register(_close_persistent_computer_bridge)

def _mac_control_allowed_apps() -> frozenset[str]:
    """Return the administrator-configured exact bundle IDs; wildcard is never accepted."""
    if sys.platform == "win32":
        from openjarvis.windows_desktop import configured_apps

        allowed = frozenset(configured_apps())
    else:
        raw = os.environ.get("THOZHA_MAC_CONTROL_ALLOWED_APPS", "")
        values = [item.strip() for item in raw.split(",") if item.strip()]
        if any(not re.fullmatch(r"[A-Za-z0-9._-]{3,255}", item) for item in values):
            return frozenset()
        allowed = frozenset(values)
    if MODE == "computer_child":
        from openjarvis.tasks.computer_children import validate_computer_child

        try:
            task = validate_computer_child(_supervisor_store(), _SUPERVISOR_TASK_ID)
            app = json.loads(task.get("recovery_json") or "{}").get("computer_app")
        except (PermissionError, ValueError):
            return frozenset()
        allowed &= {app}
    return allowed

def _mac_control_background_apps() -> frozenset[str]:
    """Apps explicitly reviewed for background AXPress-only actions."""
    raw = os.environ.get("THOZHA_MAC_BACKGROUND_AX_APPS", "")
    values = [item.strip() for item in raw.split(",") if item.strip()]
    if any(not re.fullmatch(r"[A-Za-z0-9._-]{3,255}", item) for item in values):
        return frozenset()
    return frozenset(values)

def _mac_control_background_app_paths() -> dict[str, str]:
    """Validate exact admin-provided LSUIElement bundles for quiet test launches."""
    try:
        raw = json.loads(os.environ.get("THOZHA_MAC_BACKGROUND_AX_APP_PATHS", "{}"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(raw, dict):
        return {}
    allowed = _mac_control_background_apps()
    result: dict[str, str] = {}
    for bundle, candidate in raw.items():
        if not isinstance(bundle, str) or bundle not in allowed or not isinstance(candidate, str):
            continue
        path = Path(candidate).expanduser()
        if not path.is_absolute() or path.suffix != ".app":
            continue
        try:
            resolved = path.resolve(strict=True)
            info = plistlib.loads((resolved / "Contents" / "Info.plist").read_bytes())
        except (OSError, plistlib.InvalidFileException):
            continue
        if (
            resolved.is_dir()
            and info.get("CFBundleIdentifier") == bundle
            and info.get("ThozhaBackgroundAXSafe") is True
        ):
            result[bundle] = str(resolved)
    return result

def _desktop_action_validation_error(args: dict[str, Any]) -> str | None:
    allowed_keys = {"app", "pid", "action", "selector", "precondition", "text", "key", "context", "windowTitle", "expected", "interactionMode", "restartExisting", "url"}
    if set(args) - allowed_keys:
        return "Unexpected desktop action fields are not accepted."
    app = args.get("app")
    if not isinstance(app, str) or app not in _mac_control_allowed_apps():
        platform_name = "Windows" if sys.platform == "win32" else "Mac"
        return f"This exact application is not in the administrator's native {platform_name} allowlist."
    action = args.get("action")
    if action not in {"launch", "click", "type_text", "press_key"}:
        return "Unsupported native desktop action."
    if sys.platform == "win32":
        from openjarvis.windows_desktop import action_validation_error

        windows_error = action_validation_error(args)
        if windows_error:
            return windows_error
    interaction_mode = args.get("interactionMode")
    if interaction_mode not in {"foreground", "non_interrupting"}:
        return "Choose an explicit foreground or non-interrupting interaction mode."
    if "restartExisting" in args and not isinstance(args["restartExisting"], bool):
        return "restartExisting must be a boolean."
    if args.get("restartExisting") is True and (action != "launch" or interaction_mode != "foreground"):
        return "Restarting an app is available only as an explicitly approved foreground launch."
    if "url" in args:
        raw_url = args.get("url")
        if action != "launch" or interaction_mode != "foreground" or app != "com.apple.Safari":
            return "Opening a URL is available only through an explicitly approved foreground Safari launch."
        if not isinstance(raw_url, str) or not raw_url or len(raw_url) > 2048 or any(ord(char) < 0x20 for char in raw_url):
            return "Safari URL must be a bounded absolute HTTPS URL."
        try:
            parsed_url = urlsplit(raw_url)
            if parsed_url.scheme != "https" or not parsed_url.hostname or parsed_url.username is not None or parsed_url.password is not None:
                return "Safari URL must be a bounded absolute HTTPS URL without embedded credentials."
            _ = parsed_url.port
        except ValueError:
            return "Safari URL must be a valid absolute HTTPS URL without embedded credentials."
    if interaction_mode == "non_interrupting" and action not in {"click", "launch"}:
        return "Non-interrupting mode supports only an exact accessibility button press or an explicitly allowlisted LSUIElement app launch; keyboard and text actions are unsupported."
    if interaction_mode == "non_interrupting" and app not in _mac_control_background_apps():
        return "This app is not in the administrator's background AX allowlist."
    if interaction_mode == "non_interrupting" and action == "launch" and app not in _mac_control_background_app_paths():
        return "This background app has no valid administrator-configured LSUIElement test bundle path."
    if action == "launch":
        if set(args) - {"app", "action", "interactionMode", "restartExisting", "url"}:
            return "Launch accepts only the allowlisted app and launch action."
        return None
    if "pid" in args and (not isinstance(args["pid"], int) or isinstance(args["pid"], bool) or args["pid"] < 1):
        return "Process ID must be a positive integer from the allowlisted app list."
    if not isinstance(args.get("windowTitle"), str) or not args["windowTitle"].strip() or len(args["windowTitle"]) > 200:
        return "A target window title is required; application-root controls are never acted on."
    for key in ("selector",):
        selector = args.get(key)
        if not isinstance(selector, dict) or set(selector) != {"field", "value"}:
            return "A unique accessible role, label, or identifier is required."
        if selector.get("field") not in {"role", "label", "identifier"} or not isinstance(selector.get("value"), str) or not selector["value"].strip() or len(selector["value"]) > 200:
            return "Invalid exact accessibility selector."
    for name in ("precondition", "expected"):
        assertion = args.get(name)
        if not isinstance(assertion, dict) or set(assertion) - {"selector", "exists", "valueContains"} or "selector" not in assertion:
            return f"A bounded accessibility {name} is required before dispatch."
        selector = assertion["selector"]
        if not isinstance(selector, dict) or set(selector) != {"field", "value"} or selector.get("field") not in {"role", "label", "identifier"} or not isinstance(selector.get("value"), str) or not selector["value"].strip() or len(selector["value"]) > 200:
            return f"Invalid {name} accessibility selector."
        if "exists" in assertion and not isinstance(assertion["exists"], bool):
            return f"{name}.exists must be a boolean."
        if "valueContains" in assertion and (not isinstance(assertion["valueContains"], str) or len(assertion["valueContains"]) > 200):
            return f"Invalid {name} accessible value."
    if action == "click" and set(args) - {"app", "pid", "action", "selector", "precondition", "expected", "windowTitle", "interactionMode"}:
        return "Click accepts no text, key, or context fields."
    if action == "type_text":
        if set(args) - {"app", "pid", "action", "selector", "precondition", "expected", "windowTitle", "text", "context", "interactionMode"}:
            return "Text entry accepts only a text value and bounded context."
        if not isinstance(args.get("text"), str) or not args["text"] or len(args["text"]) > 1000:
            return "Text must contain 1 to 1000 characters."
        if not isinstance(args.get("context", ""), str) or len(args.get("context", "")) > 100:
            return "Invalid text-entry context."
        if re.search(r"password|passcode|one[- ]time|\bOTP\b|api[_ -]?key|upi|payment", args.get("context", ""), re.I):
            return "Credential and payment fields are not eligible for computer control."
    if action == "press_key":
        if set(args) - {"app", "pid", "action", "selector", "precondition", "expected", "windowTitle", "key", "interactionMode"}:
            return "Key press accepts only a bounded key and selector."
        keys = {"Return", "Tab", "Escape", "Space", "Delete", "Up", "Down", "Left", "Right", "PageDown", "PageUp", "Home", "End", "F12"}
        keys |= {"ctrl+shift+i", "ctrl+l", "ctrl+f"} if sys.platform == "win32" else {"cmd+alt+i", "cmd+l", "cmd+f"}
        if args.get("key") not in keys:
            return "Key is outside the supported bounded key set."
    return None


def _desktop_action_state_preflight_error(
    args: dict[str, Any], nodes: list[dict[str, Any]]
) -> str | None:
    """Reject a click request when its before/after state selectors are misbound.

    This is deliberately a pure check over one fresh Accessibility snapshot so
    the approval card is not created for a mismatched or already-satisfied
    postcondition. It never uses model-provided coordinates or text as UI state.
    """
    def matches(node: dict[str, Any], selector: dict[str, Any]) -> bool:
        observed = node.get(selector.get("field"))
        return isinstance(observed, str) and observed.casefold() == str(
            selector.get("value", "")
        ).casefold()

    def accessible_text(node: dict[str, Any]) -> str:
        value = node.get("value")
        return value.casefold() if isinstance(value, str) else ""

    def contains_state(value: str, expected_value: str) -> bool:
        """Match a state value without treating a short word as a substring."""
        value = value.strip()
        expected_value = expected_value.strip()
        if not value or not expected_value:
            return False
        if value == expected_value or (
            len(expected_value) >= 8 and value.startswith(expected_value)
        ):
            return True
        # For short values, require token boundaries ("Open" must not match
        # "Opening"). Longer, distinctive strings retain valueContains
        # semantics so labels such as "Counter: 1 item" can be recognized.
        if len(expected_value) < 8:
            return re.search(
                rf"(?<!\w){re.escape(expected_value)}(?!\w)", value, re.I
            ) is not None
        return expected_value in value

    selector = args.get("selector", {})
    target_matches = [node for node in nodes if matches(node, selector)]
    if len(target_matches) != 1:
        return "The action target is not unique in the fresh Accessibility state; no approval or action was issued."

    precondition = args.get("precondition", {})
    precondition_selector = precondition.get("selector", {})
    before_matches = [node for node in nodes if matches(node, precondition_selector)]
    if precondition.get("exists") is False:
        if before_matches:
            return "The required before-state is not satisfied in the fresh Accessibility state; no approval or action was issued."
    elif len(before_matches) != 1:
        return "The before-state selector is not unique in the fresh Accessibility state; no approval or action was issued."
    elif isinstance(precondition.get("valueContains"), str) and precondition["valueContains"].casefold() not in accessible_text(before_matches[0]):
        return "The required before-state value is not present on its selected Accessibility control; no approval or action was issued."

    expected = args.get("expected", {})
    expected_selector = expected.get("selector", {})
    expected_matches = [node for node in nodes if matches(node, expected_selector)]
    if expected.get("exists") is False and not expected_matches:
        return "The requested after-state is already satisfied before the action; no approval or action was issued."
    expected_value = expected.get("valueContains")
    if isinstance(expected_value, str):
        expected_value = expected_value.casefold()
        value_matches = [
            node
            for node in nodes
            if contains_state(accessible_text(node), expected_value)
        ]
        selected_value_matches = [
            node
            for node in expected_matches
            if contains_state(accessible_text(node), expected_value)
        ]
        if selected_value_matches:
            return "The requested after-state is already satisfied before the action; no approval or action was issued."
        if value_matches and not expected_matches:
            return "The expected state value is currently exposed by another Accessibility control; update expected.selector to that state indicator before requesting approval."
        if value_matches and expected_matches and not selected_value_matches:
            return "The expected state value belongs to a different Accessibility control than expected.selector; correct the state selector before requesting approval. No approval or action was issued."
        if (
            args.get("action") == "click"
            and not isinstance(precondition.get("valueContains"), str)
            and expected_selector == selector
            and precondition_selector == selector
        ):
            return "A value-changing click needs an explicit before value on the same state control or a separate state-indicator selector; no approval or action was issued."
    return None


def _safari_youtube_search_validation_error(args: dict[str, Any]) -> str | None:
    if set(args) != {"app", "query"}:
        return "Safari YouTube search accepts only the exact Safari app and query."
    if args.get("app") != "com.apple.Safari" or args["app"] not in _mac_control_allowed_apps():
        return "Safari must be explicitly included in the administrator's exact Mac allowlist."
    query = args.get("query")
    if (
        not isinstance(query, str)
        or not query
        or len(query) > 120
        or query != query.strip()
        or any(ord(char) < 0x20 or ord(char) == 0x7f for char in query)
    ):
        return "Search query must contain 1 to 120 printable characters without surrounding whitespace."
    if not re.search(r"[A-Za-z0-9]", query):
        return "Search query must contain letters or numbers."
    return None


def _safari_public_research_validation_error(args: dict[str, Any]) -> str | None:
    if set(args) != {"app", "query", "source_limit"}:
        return "Safari research accepts only an app, query, and bounded source count."
    if args.get("app") != "com.apple.Safari" or args["app"] not in _mac_control_allowed_apps():
        return "Safari must be explicitly included in the administrator's exact Mac allowlist."
    query = args.get("query")
    if (
        not isinstance(query, str)
        or not 4 <= len(query) <= 180
        or query != query.strip()
        or any(ord(char) < 0x20 or ord(char) == 0x7f for char in query)
    ):
        return "Research topic must contain 4 to 180 printable characters."
    limit = args.get("source_limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 2 <= limit <= 5:
        return "Source count must be between two and five."
    return None


def _safari_youtube_search_approval_reason(args: dict[str, Any]) -> str:
    query = re.sub(r"[\x00-\x1f\x7f]+", " ", str(args.get("query") or "")).strip()[:120]
    return (
        "Foreground browser action: create an agent-owned Safari MCP window, open only "
        "https://www.youtube.com/, and enter and submit the exact query "
        f"{query!r} in YouTube's search field. No existing Safari tab will be selected, "
        "listed, changed, or closed. Safari may change foreground focus."
    )

def _desktop_action_approval_reason(args: dict[str, Any]) -> str:
    """Give the owner a concise, safe rendering of the exact operation and postcondition."""
    def visible(value: Any, limit: int = 180) -> str:
        if not isinstance(value, str):
            return ""
        return re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()[:limit]

    def sensitive_ui_text(text: str) -> bool:
        return bool(
            re.search(
                r"password|passcode|secret|token|one[- ]time|\bOTP\b|api[_ -]?key|"
                r"upi|payment|credit card|\baccount\b|\bemail\b|\bphone\b|"
                r"\baddress\b|\bSSN\b|social security|tax id|birth date|\bDOB\b",
                text,
                re.I,
            )
            or re.search(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", text, re.I)
            or re.search(r"(?<!\d)\d{7,}(?!\d)", text)
            or re.search(r"(?<!\d)\+?\d[\d .()-]{7,}\d(?!\d)", text)
            or re.search(
                r"\b\d{1,6}\s+[A-Z0-9 .'-]{2,40}\s+"
                r"(?:street|st|road|rd|avenue|ave|drive|dr|lane|ln|boulevard|blvd|apt|apartment)\b",
                text,
                re.I,
            )
        )

    def visible_state_value(value: Any, *, redact: bool = False) -> str:
        text = visible(value, 120)
        if redact or sensitive_ui_text(text):
            return "[sensitive value omitted]"
        if re.fullmatch(r"counter:\s*\d{1,6}", text, re.I) or re.fullmatch(
            r"(?:ready|saved|open|closed|enabled|disabled|selected|checked|unchecked|completed|finished|connected|disconnected|on|off)",
            text,
            re.I,
        ):
            return repr(text)
        return "[state value omitted]"

    def safe_selector_value(field: Any, value: Any) -> str:
        text = visible(value)
        # Accessibility labels and identifiers can contain account names,
        # document titles, or app-specific data. Only disclose a small set of
        # generic fixture/UI identifiers in the approval prose.
        safe_static_selectors = {
            "back", "cancel", "close", "continue", "counter-value", "done",
            "increment", "increment counter", "next", "open", "save", "search",
            "submit", "ok",
        }
        if re.fullmatch(r"counter:\s*\d{1,6}", text, re.I):
            return text
        if sensitive_ui_text(text) or text.casefold() not in safe_static_selectors:
            return "[control value omitted]"
        return text

    def safe_url_summary(raw_url: str) -> str:
        try:
            parsed = urlsplit(raw_url)
            host = parsed.hostname or "unknown host"
            if parsed.port is not None:
                host = f"{host}:{parsed.port}"
            summary = f"https://{host}"
            if parsed.path:
                if parsed.path == "/":
                    summary += "/"
                else:
                    summary += "/[path hidden]"
            if parsed.query:
                summary += "?[query hidden]"
            if parsed.fragment:
                summary += "#[fragment hidden]"
            return summary
        except ValueError:
            return "an approved HTTPS destination"

    action = str(args.get("action") or "")
    app = visible(args.get("app"), 255)
    if action == "launch":
        if args.get("url"):
            return (
                f"Foreground interruption warning: Open {safe_url_summary(args['url'])} in {app}. "
                "Safari may choose a tab or window according to its settings; Thozha does not issue a close-tab action. "
                "This may change keyboard focus or the active Space."
            )
        if args.get("restartExisting") is True:
            return f"Foreground interruption warning: This approved action will close the existing {app} instance and relaunch the same allowlisted app. It may change keyboard focus or the active Space."
        if args.get("interactionMode") == "non_interrupting":
            return f"Launch the approved background-only Mac app {app}; preserve foreground and keyboard focus."
        return f"Foreground interruption warning: Launching {app} will bring it forward and may change keyboard focus or the active Space. This approval covers only launching the allowlisted app."
    selector = args.get("selector") if isinstance(args.get("selector"), dict) else {}
    precondition = args.get("precondition") if isinstance(args.get("precondition"), dict) else {}
    expected = args.get("expected") if isinstance(args.get("expected"), dict) else {}
    expected_selector = expected.get("selector") if isinstance(expected.get("selector"), dict) else {}
    control = (
        f"{visible(selector.get('field'), 24)} "
        f"{safe_selector_value(selector.get('field'), selector.get('value'))}"
    )
    window = "the selected authorized window"
    if action == "click":
        verb = f"Click {control}"
    elif action == "type_text":
        verb = f"Type {len(str(args.get('text') or ''))} characters into {control}"
    else:
        verb = f"Press {visible(args.get('key'), 24)} on {control}"
    expected_name = (
        f"{visible(expected_selector.get('field'), 24)} "
        f"{safe_selector_value(expected_selector.get('field'), expected_selector.get('value'))}"
    )
    precondition_selector = precondition.get("selector") if isinstance(precondition.get("selector"), dict) else {}
    precondition_name = (
        f"{visible(precondition_selector.get('field'), 24)} "
        f"{safe_selector_value(precondition_selector.get('field'), precondition_selector.get('value'))}"
    )
    if isinstance(precondition.get("valueContains"), str):
        before = (
            f"Proceed only if {precondition_name} contains "
            f"{visible_state_value(precondition['valueContains'], redact=action == 'type_text')}"
        )
    else:
        before = f"Proceed only if {precondition_name} is accessible"
    if expected.get("exists") is False:
        verification = f"Verify {expected_name} is absent afterward"
    elif isinstance(expected.get("valueContains"), str):
        verification = (
            f"Verify {expected_name} contains "
            f"{visible_state_value(expected['valueContains'], redact=action == 'type_text')} afterward"
        )
    else:
        verification = f"Verify {expected_name} is accessible afterward"
    if args.get("interactionMode") == "non_interrupting":
        return f"{before}. {verb} in {app}, window {window} using accessibility only without pointer or keyboard events. {verification}."
    return (
        f"Foreground interruption warning: This approved action may launch or bring {app} forward, change keyboard focus, and change the active Space. "
        f"{before}. {verb} in window {window}. {verification}."
    )

def _run_opencomputer(operation: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run the pinned local accessibility bridge with a fixed allowlist and no shell."""
    if MODE == "computer_child":
        tool = {
            "status": "desktop_status", "apps": "desktop_apps",
            "observe": "desktop_observe", "visual_observe": "computer_use_observe",
            "action": "desktop_action", "visual_action": "computer_use_action",
        }.get(operation)
        error = _computer_child_context_error(tool, args or {})
        if error or operation not in {"status", "apps", "observe", "visual_observe", "action", "visual_action"}:
            raise PermissionError("COMPUTER_CHILD_CONTEXT_INVALID")
    if sys.platform == "win32":
        from openjarvis.windows_desktop import run_windows

        result = run_windows(
            operation, args or {}, task_id=_SUPERVISOR_TASK_ID,
            bridge_factory=_PersistentComputerBridge,
            allowed_apps=_mac_control_allowed_apps() if MODE == "computer_child" else None,
        )
        return _native_result_for_task(result)
    if sys.platform != "darwin":
        raise RuntimeError("NATIVE_MACOS_REQUIRED")
    if operation not in {"status", "apps", "observe", "action", "browser", "visual_observe", "visual_action", "open_project", "finder_file"}:
        raise ValueError("Unsupported native computer operation")
    values = args or {}
    allowed = _mac_control_allowed_apps()
    bundle = values.get("app")
    if operation == "open_project":
        if set(values) != {"app", "url"} or not isinstance(bundle, str):
            raise ValueError("INTELLIJ_PROJECT_REQUEST_INVALID")
        project_url = values.get("url")
        if not isinstance(project_url, str) or not project_url.startswith("file://"):
            raise ValueError("INTELLIJ_PROJECT_URL_INVALID")
    if operation == "finder_file":
        if (
            set(values) != {"mode", "path", "authorizedRoots"}
            or values.get("mode") not in {"open", "reveal"}
            or not isinstance(values.get("path"), str)
            or not isinstance(values.get("authorizedRoots"), list)
            or not all(isinstance(item, str) for item in values["authorizedRoots"])
        ):
            raise ValueError("FINDER_FILE_REQUEST_INVALID")
    if operation == "browser":
        from urllib.parse import urlsplit

        if set(values) - {"url"} or not _SUPERVISOR_TASK_ID:
            raise PermissionError("TASK_WORKSPACE_REQUIRED")
        url = values.get("url", "about:blank")
        parsed_url = urlsplit(url) if isinstance(url, str) else None
        if parsed_url is not None and parsed_url.scheme == "file":
            url = _scoped_browser_fixture_url(url)
        elif (
            parsed_url is None
            or parsed_url.scheme not in {"http", "https"}
            or not parsed_url.hostname
            or parsed_url.username is not None
            or parsed_url.password is not None
        ):
            raise ValueError("BROWSER_URL_UNSUPPORTED")
        workspace = TaskWorkspace(_SUPERVISOR_TASK_ID)
        profile = workspace.ensure_browser_profile()
    elif operation not in {"status", "apps", "finder_file"}:
        if not isinstance(bundle, str) or bundle not in allowed:
            raise PermissionError("APP_NOT_AUTHORIZED: configure this exact app bundle ID in THOZHA_MAC_CONTROL_ALLOWED_APPS")
    if operation == "action" and values.get("interactionMode") == "non_interrupting":
        if values.get("action") not in {"click", "launch"} or bundle not in _mac_control_background_apps():
            raise PermissionError("BACKGROUND_AX_APP_NOT_AUTHORIZED")
        if values.get("action") == "launch" and bundle not in _mac_control_background_app_paths():
            raise PermissionError("BACKGROUND_APP_PATH_NOT_AUTHORIZED")
    node = shutil.which("node")
    if not node:
        raise RuntimeError("NODE_RUNTIME_MISSING: install Node.js 22 or newer")
    helper = Path(os.environ.get("THOZHA_OPENCOMPUTER_NATIVE", str(MAC_CONTROL_VENDOR / "build" / "opencomputer-native")))
    if not helper.is_absolute() or not helper.is_file():
        raise RuntimeError("NATIVE_HELPER_MISSING: build the pinned OpenComputer helper using its scripts/build.sh")
    child_env = os.environ.copy()
    child_env.update({
        "OPENCOMPUTER_NATIVE": str(helper),
            "OPENCOMPUTER_APPS": (
            "agent-browser" if operation == "browser" or bundle == "agent-browser" else bundle if isinstance(bundle, str) else ",".join(sorted(allowed))
        ),
        "OPENCOMPUTER_BACKGROUND_APPS": ",".join(sorted(_mac_control_background_apps())),
        "OPENCOMPUTER_BACKGROUND_APP_PATHS": json.dumps(_mac_control_background_app_paths(), separators=(",", ":")),
        "OPENCOMPUTER_OVERLAY": "1" if (
            operation == "visual_action"
            or (operation == "action" and values.get("interactionMode") == "foreground")
        ) else "0",
        "THOZHA_OVERLAY_GUIDANCE_ONLY": "1" if _SUPERVISOR_TASK_ID else "0",
        "OPENCOMPUTER_LOG": "0",
    })
    if MODE == "computer_child":
        child_env["THOZHA_MAC_CONTROL_ALLOWED_APPS"] = ",".join(sorted(allowed))
        child_env["THOZHA_NATIVE_COMPUTER_CHILD"] = "1"
        child_env["OPENCOMPUTER_BACKGROUND_APPS"] = ",".join(sorted(_mac_control_background_apps() & allowed))
        child_env["OPENCOMPUTER_BACKGROUND_APP_PATHS"] = json.dumps({
            app: path for app, path in _mac_control_background_app_paths().items() if app in allowed
        })
    else:
        child_env.pop("THOZHA_NATIVE_COMPUTER_CHILD", None)
    if operation == "browser" or bundle == "agent-browser":
        if operation != "browser":
            profile = TaskWorkspace(_SUPERVISOR_TASK_ID).ensure_browser_profile()
        child_env["OPENCOMPUTER_AGENT_PROFILE"] = str(profile)
    request = {"operation": operation, "args": values, "nativePath": str(helper)}
    use_persistent_overlay = (
        _NATIVE_OVERLAY_PERSISTENT
        and operation in {"status", "visual_action", "action"}
        and (
            operation == "status"
            or operation == "visual_action"
            or values.get("interactionMode") == "foreground"
        )
    )
    if use_persistent_overlay:
        global _PERSISTENT_COMPUTER_BRIDGE
        child_env["THOZHA_OVERLAY_GUIDANCE_ONLY"] = "1"
        child_env["THOZHA_NATIVE_OVERLAY_PERSISTENT"] = "1"
        child_env["OPENCOMPUTER_OVERLAY"] = "1"
        child_env["OPENCOMPUTER_APPS"] = ",".join(sorted(allowed if MODE == "computer_child" else allowed | {"agent-browser"}))
        signature = (
            node,
            str(helper),
            _SUPERVISOR_TASK_ID,
            ",".join(sorted(allowed)),
        )
        with _PERSISTENT_COMPUTER_BRIDGE_LOCK:
            if (
                _PERSISTENT_COMPUTER_BRIDGE is None
                or _PERSISTENT_COMPUTER_BRIDGE.signature != signature
                or _PERSISTENT_COMPUTER_BRIDGE.process.poll() is not None
            ):
                _close_persistent_computer_bridge()
                _PERSISTENT_COMPUTER_BRIDGE = _PersistentComputerBridge(
                    command=[node, str(MAC_CONTROL_BRIDGE)],
                    env=child_env,
                    signature=signature,
                )
            persistent_bridge = _PERSISTENT_COMPUTER_BRIDGE
        response = persistent_bridge.request({"operation": operation, "args": values})
    else:
        try:
            completed = subprocess.run(
                [node, str(MAC_CONTROL_BRIDGE)], input=json.dumps(request),
                capture_output=True, text=True, timeout=22, check=False, env=child_env,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("Native computer request timed out; no retry was attempted") from exc
        if completed.returncode:
            raise RuntimeError("OpenComputer adapter exited without a result")
        try:
            response = json.loads(completed.stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError("OpenComputer adapter returned an invalid response") from exc
    if not response.get("ok"):
        error = response.get("error") or {}
        code = str(error.get("code") or "NATIVE_CONTROL_FAILED")
        message = str(error.get("message") or "Native computer request failed")
        if code == "ACCESSIBILITY_REQUIRED":
            message = "macOS Accessibility permission is required for the Thozha host process. Grant it in System Settings → Privacy & Security → Accessibility, then restart the Thozha host."
        elif code == "SCREEN_RECORDING_REQUIRED":
            message = "macOS Screen Recording permission is required for this operation. Grant it in System Settings → Privacy & Security → Screen Recording, then restart the Thozha host."
        raise RuntimeError(f"{code}: {message}")
    return _native_result_for_task(response["result"])


def _native_result_for_task(result: dict[str, Any]) -> dict[str, Any]:
    """Do not reveal another application's foreground identity to a child."""
    if MODE != "computer_child":
        return result
    if _computer_child_context_error():
        raise PermissionError("COMPUTER_CHILD_CONTEXT_INVALID")
    allowed = _mac_control_allowed_apps()
    for state in [result, *(result.get(key) for key in ("state", "beforeSnapshot", "afterSnapshot"))]:
        if isinstance(state, dict) and "frontmostApp" in state and state["frontmostApp"] not in allowed:
            state["frontmostApp"] = "outside task scope"
    return result


def _desktop_action_preflight_error(args: dict[str, Any]) -> str | None:
    """Revalidate action and state selectors against fresh, scoped AX data."""
    if args.get("action") not in {"click", "type_text", "press_key"}:
        return None
    app = args.get("app")
    if not isinstance(app, str):
        return "A native action preflight requires an exact target app."
    read_args = {"app": app}
    if isinstance(args.get("pid"), int):
        read_args["pid"] = args["pid"]
    if isinstance(args.get("windowTitle"), str):
        read_args["windowTitle"] = args["windowTitle"]
    decision = _authorization_decision("desktop_observe", read_args, stage="preflight")
    if decision.outcome not in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
        # A write/interaction approval must not silently authorize reading an
        # app that is outside the task's already-granted observation scope.
        return "The task does not authorize read-only observation of this app; add the exact app to the task scope before requesting an action approval. No approval or action was issued."
    if not _SUPERVISOR_AUTO_AUTHORIZED:
        return "The read-only Accessibility preflight is missing the bound Supervisor task context."
    try:
        state = _run_opencomputer("observe", read_args)
    except Exception as exc:
        code = str(exc).split(":", 1)[0]
        _record_desktop_event(
            "preflight_failed",
            tool="desktop_action",
            app=app,
            success=False,
            error_code=code,
            details={"action": args.get("action"), "preflight": "accessibility_observe"},
        )
        return f"The exact target window could not be revalidated ({code}); no approval or action was issued."
    nodes = state.get("nodes") if isinstance(state, dict) else None
    if not isinstance(nodes, list) or not all(isinstance(node, dict) for node in nodes):
        return "The exact target window returned no structured Accessibility state; no approval or action was issued."
    error = _desktop_action_state_preflight_error(args, nodes)
    _record_desktop_event(
        "preflight_failed" if error else "preflight_completed",
        tool="desktop_action",
        app=app,
        success=not bool(error),
        error_code="STATE_SELECTOR_MISMATCH" if error else "",
        details={
            "action": args.get("action"),
            "target_selector_field": (args.get("selector") or {}).get("field", ""),
            "precondition_selector_field": (args.get("precondition") or {}).get("selector", {}).get("field", ""),
            "expected_selector_field": (args.get("expected") or {}).get("selector", {}).get("field", ""),
            "state_node_count": min(len(nodes), 2000),
        },
    )
    return error


def _computer_use_observation_file(observation_id: str) -> Path:
    if not _SUPERVISOR_TASK_ID or not re.fullmatch(r"[0-9a-f]{48}", observation_id):
        raise PermissionError("COMPUTER_USE_OBSERVATION_INVALID")
    return TaskWorkspace(_SUPERVISOR_TASK_ID).ensure_computer_use_dir() / f"{observation_id}.json"


def _browser_fixture_root(task_id: str | None = None, *, require_scope: bool = True) -> Path:
    task_id = task_id or _SUPERVISOR_TASK_ID
    if not task_id:
        raise PermissionError("SUPERVISOR_TASK_REQUIRED")
    task = _supervisor_store().get_task(task_id)
    scoped = task_authorization_scope(task)
    if require_scope and (scoped is None or scoped[0].get("browser_fixture") is not True):
        raise PermissionError("BROWSER_FIXTURE_OUT_OF_SCOPE")
    return TaskWorkspace(task_id).browser_fixture_dir()


def _scoped_browser_fixture_url(raw_url: str, task_id: str | None = None) -> str:
    try:
        parsed = urlsplit(raw_url)
        if parsed.scheme != "file" or parsed.netloc not in {"", "localhost"}:
            raise ValueError
        raw_root = _browser_fixture_root(task_id)
        if any(path.is_symlink() for path in (raw_root, raw_root.parent, raw_root.parent.parent, raw_root.parent.parent.parent)):
            raise ValueError
        root = raw_root.resolve(strict=False)
        raw_path = Path(unquote(parsed.path))
        if any(path.is_symlink() for path in (raw_path, raw_path.parent, raw_path.parent.parent, raw_path.parent.parent.parent)):
            raise ValueError
        candidate = raw_path.resolve(strict=True)
        info = candidate.stat()
        if (
            not candidate.is_file()
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or candidate.name != "index.html"
            or candidate.parent.parent != root
            or not candidate.parent.name.startswith("fixture_")
        ):
            raise ValueError
        return candidate.as_uri()
    except (OSError, ValueError, PermissionError) as exc:
        raise PermissionError("BROWSER_FIXTURE_URL_INVALID") from exc


def _create_browser_fixture() -> dict[str, Any]:
    if not _SUPERVISOR_TASK_ID:
        raise PermissionError("SUPERVISOR_TASK_REQUIRED")
    task = _supervisor_store().get_task(_SUPERVISOR_TASK_ID)
    scoped = task_authorization_scope(task)
    if (
        task is None
        or task.get("state") != "RUNNING"
        or scoped is None
        or scoped[0].get("browser_fixture") is not True
        or scoped[0].get("chrome_devtools") is not True
    ):
        raise PermissionError("BROWSER_FIXTURE_OUT_OF_SCOPE")
    root = TaskWorkspace(_SUPERVISOR_TASK_ID).ensure_browser_fixture_dir()
    fixture_id = secrets.token_hex(8)
    directory = root / f"fixture_{fixture_id}"
    directory.mkdir(mode=0o700)
    TaskWorkspace._check_private_directory(directory)
    files = {
        "index.html": """<!doctype html>
<html><head><meta charset=\"utf-8\"><title>Thozha Disposable DevTools Fixture</title>
<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'self' file:; connect-src http://127.0.0.1:1; img-src http://127.0.0.1:1; object-src 'none'; base-uri 'none'; form-action 'none';\"></head>
<body><h1>Disposable local JavaScript fixture</h1><img src=\"http://127.0.0.1:1/thozha-fixture-missing.png\"><script src=\"app.js\"></script></body></html>
""",
        "app.js": """function triggerFixtureError() {
  return missingFixtureVariable.toLowerCase();
}
triggerFixtureError();
""",
    }
    digests: dict[str, str] = {}
    for name, content in files.items():
        path = directory / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        data = content.encode("utf-8")
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        digests[name] = hashlib.sha256(data).hexdigest()
    return {
        "fixture_id": fixture_id,
        "page_url": (directory / "index.html").as_uri(),
        "source_file": str(directory / "app.js"),
        "source": files["app.js"],
        "sha256": digests,
    }


def _store_computer_use_observation(app: str, pid: int, picture: dict[str, Any]) -> str:
    observation_id = secrets.token_hex(24)
    target = _computer_use_observation_file(observation_id)
    record = {
        "task_id": _SUPERVISOR_TASK_ID,
        "app": app,
        "pid": pid,
        "window_id": picture.get("windowId"),
        "window_title": picture.get("windowTitle"),
        "display_id": picture.get("displayId"),
        "width": picture.get("width"),
        "height": picture.get("height"),
        "scale": picture.get("scale"),
        "page_url": picture.get("pageURL", ""),
        "created_at": time.time(),
    }
    if (
        not isinstance(record["window_id"], int)
        or not isinstance(record["window_title"], str)
        or not isinstance(record["display_id"], int)
        or not isinstance(record["width"], int)
        or not isinstance(record["height"], int)
        or not isinstance(record["scale"], (int, float))
    ):
        raise RuntimeError("COMPUTER_USE_OBSERVATION_INCOMPLETE")
    write_private_bytes(target, json.dumps(record, separators=(",", ":")).encode("utf-8"))
    return observation_id


def _store_computer_use_screenshot(data: bytes, *, phase: str) -> tuple[str, str]:
    if phase not in {"before", "after"} or not _SUPERVISOR_TASK_ID:
        raise PermissionError("COMPUTER_USE_EVIDENCE_SCOPE_INVALID")
    digest = hashlib.sha256(data).hexdigest()
    root = TaskWorkspace(_SUPERVISOR_TASK_ID).ensure_computer_use_dir()
    evidence = root / "Evidence"
    ensure_private_directory(evidence)
    target = evidence / f"{phase}-{digest[:24]}.png"
    try:
        write_private_bytes(target, data)
    except FileExistsError:
        existing = read_private_bytes(target, max_bytes=16 * 1024 * 1024)
        if hashlib.sha256(existing).hexdigest() != digest:
            raise PermissionError("COMPUTER_USE_EVIDENCE_COLLISION")
    cutoff = time.time() - 30 * 24 * 60 * 60
    artifacts: list[tuple[float, Path]] = []
    for item in evidence.iterdir():
        try:
            check_private_file(item)
            info = item.lstat()
            if item.suffix == ".png":
                if info.st_mtime < cutoff:
                    item.unlink()
                else:
                    artifacts.append((info.st_mtime, item))
        except OSError:
            continue
    for _mtime, item in sorted(artifacts)[:-100]:
        item.unlink(missing_ok=True)
    return str(target), digest


def _consume_computer_use_observation(observation_id: str, app: str) -> dict[str, Any]:
    target = _computer_use_observation_file(observation_id)
    record = json.loads(read_private_bytes(target, max_bytes=16 * 1024))
    if (
        record.get("task_id") != _SUPERVISOR_TASK_ID
        or record.get("app") != app
        or not isinstance(record.get("created_at"), (int, float))
        or not 0 <= time.time() - float(record["created_at"]) <= 12
    ):
        raise PermissionError("STALE_OBSERVATION")
    target.unlink()
    return record


def _finder_task_scope() -> dict[str, Any]:
    if not _SUPERVISOR_TASK_ID:
        raise PermissionError("SUPERVISOR_TASK_REQUIRED")
    task = _supervisor_store().get_task(_SUPERVISOR_TASK_ID)
    scoped = task_authorization_scope(task)
    filesystem = scoped[0].get("finder") if scoped else None
    if not isinstance(filesystem, dict):
        raise PermissionError("FINDER_DIRECTORY_SCOPE_REQUIRED")
    return filesystem


def _finder_path(path_value: Any, *, directory: bool, scope: dict[str, Any]) -> Path:
    if not isinstance(path_value, str) or not path_value or len(path_value) > 1024:
        raise ValueError("FINDER_PATH_INVALID")
    if any(ord(char) < 32 or ord(char) == 127 for char in path_value):
        raise ValueError("FINDER_PATH_INVALID")
    candidate = Path(path_value)
    if not candidate.is_absolute() or ".." in candidate.parts:
        raise PermissionError("FINDER_PATH_OUT_OF_SCOPE")
    candidate = Path(os.path.normpath(str(candidate)))
    roots = [Path(value) for value in scope.get("directories", []) if isinstance(value, str)]
    root = next((item for item in roots if candidate == item or candidate.is_relative_to(item)), None)
    if root is None:
        raise PermissionError("FINDER_PATH_OUT_OF_SCOPE")
    if any(part.startswith(".") for part in candidate.relative_to(root).parts):
        raise PermissionError("HIDDEN_PATH_BLOCKED")
    current = Path(candidate.anchor)
    try:
        for part in candidate.parts[1:]:
            current = current / part
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise PermissionError("SYMLINK_REJECTED")
            if current == root and not stat.S_ISDIR(info.st_mode):
                raise PermissionError("FINDER_SCOPE_INVALID")
        info = candidate.lstat()
    except FileNotFoundError as exc:
        raise FileNotFoundError("FINDER_TARGET_NOT_FOUND") from exc
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("FINDER_TARGET_NOT_DIRECTORY")
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("FINDER_TARGET_NOT_REGULAR_FILE")
        if info.st_size > 100 * 1024 * 1024:
            raise ValueError("FINDER_FILE_TOO_LARGE")
        if candidate.suffix.lower() in {".key", ".pem", ".p12", ".pfx", ".env", ".mobileconfig"}:
            raise PermissionError("SENSITIVE_FILE_BLOCKED")
    return candidate


def _finder_entries(directory: Path, *, max_depth: int = 0, max_entries: int = 5000):
    entries: list[tuple[Path, os.stat_result]] = []
    stack = [(directory, 0)]
    while stack and len(entries) < max_entries:
        current, depth = stack.pop()
        try:
            children = sorted(current.iterdir(), key=lambda item: item.name.casefold())
        except OSError:
            continue
        subdirs = []
        for child in children:
            if child.name.startswith("."):
                continue
            try:
                info = child.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                continue
            if stat.S_ISDIR(info.st_mode):
                entries.append((child, info))
                if depth < max_depth:
                    subdirs.append((child, depth + 1))
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                entries.append((child, info))
            if len(entries) >= max_entries:
                break
        stack.extend(reversed(subdirs))
    return entries


def _finder_list_directory(args: dict[str, Any]) -> dict[str, Any]:
    scope = _finder_task_scope()
    directory = _finder_path(args.get("directory"), directory=True, scope=scope)
    limit = args.get("limit", 100)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
        raise ValueError("FINDER_LIMIT_INVALID")
    entries = _finder_entries(directory)[:limit]
    rows = [
        {
            "name": path.name,
            "kind": "folder" if stat.S_ISDIR(info.st_mode) else "file",
            "extension": path.suffix.lower(),
            "size_bytes": info.st_size if stat.S_ISREG(info.st_mode) else None,
            "modified_at": int(info.st_mtime),
        }
        for path, info in entries
    ]
    return {"directory": directory.name, "items": rows, "truncated": len(rows) == limit}


def _finder_find_files(args: dict[str, Any]) -> dict[str, Any]:
    scope = _finder_task_scope()
    directory = _finder_path(args.get("directory"), directory=True, scope=scope)
    limit = args.get("limit", 20)
    extension = args.get("extension", "")
    name_contains = args.get("name_contains", "")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise ValueError("FINDER_LIMIT_INVALID")
    if not isinstance(extension, str) or len(extension) > 16 or (extension and not re.fullmatch(r"\.?[A-Za-z0-9]{1,12}", extension)):
        raise ValueError("FINDER_EXTENSION_INVALID")
    if not isinstance(name_contains, str) or len(name_contains) > 120 or any(ord(char) < 32 for char in name_contains):
        raise ValueError("FINDER_NAME_QUERY_INVALID")
    extension = extension.lower().lstrip(".")
    matches = []
    for path, info in _finder_entries(directory, max_depth=min(3, int(scope.get("max_depth", 3)))):
        if not stat.S_ISREG(info.st_mode):
            continue
        if extension and path.suffix.lower().lstrip(".") != extension:
            continue
        if name_contains and name_contains.casefold() not in path.name.casefold():
            continue
        matches.append({"name": path.name, "path": str(path), "extension": path.suffix.lower(), "size_bytes": info.st_size, "modified_at": int(info.st_mtime)})
    matches.sort(key=lambda item: (-item["modified_at"], item["name"].casefold()))
    result = matches[:limit]
    return {"directory": directory.name, "files": result, "truncated": len(matches) > limit}


def _finder_resolve_file(raw_path: Any) -> tuple[Path, dict[str, Any]]:
    scope = _finder_task_scope()
    path = _finder_path(raw_path, directory=False, scope=scope)
    return path, scope


def _native_canonical_finder_path(path: str | Path) -> str:
    """Map the authorized macOS /private/tmp alias to Foundation's /tmp form."""
    value = str(path)
    if value == "/private/tmp":
        return "/tmp"
    if value.startswith("/private/tmp/"):
        return "/tmp" + value[len("/private/tmp") :]
    return value


def _intellij_project_directory(raw_path: Any) -> tuple[Path, dict[str, Any]]:
    task = _supervisor_store().get_task(_SUPERVISOR_TASK_ID) if _SUPERVISOR_TASK_ID else None
    scoped = task_authorization_scope(task)
    ide = scoped[0].get("intellij") if scoped else None
    if not isinstance(ide, dict):
        raise PermissionError("INTELLIJ_PROJECT_SCOPE_REQUIRED")
    path = _finder_path(raw_path, directory=True, scope={"directories": ide.get("projects", [])})
    return path, ide


def _intellij_inspect_project(args: dict[str, Any]) -> dict[str, Any]:
    project, scope = _intellij_project_directory(args.get("project_dir"))
    limit = args.get("limit", 120)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
        raise ValueError("INTELLIJ_INSPECT_LIMIT_INVALID")
    entries = _finder_entries(
        project,
        max_depth=min(4, int(scope.get("max_depth", 4))),
        max_entries=limit + 1,
    )
    rows = [
        {
            "path": path.relative_to(project).as_posix(),
            "kind": "folder" if stat.S_ISDIR(info.st_mode) else "file",
            "extension": path.suffix.lower(),
            "size_bytes": info.st_size if stat.S_ISREG(info.st_mode) else None,
        }
        for path, info in entries[:limit]
    ]
    java_files = sum(
        1 for path, info in entries if stat.S_ISREG(info.st_mode) and path.suffix.lower() == ".java"
    )
    return {
        "project": project.name,
        "items": rows,
        "item_count": len(rows),
        "java_file_count": java_files,
        "truncated": len(entries) > limit,
        "contents_read": False,
    }


def _run_intellij_java_diagnostics(project_dir: Path) -> dict[str, Any]:
    """Run the fixed Java compiler only; never execute project build scripts or processors."""
    javac = shutil.which("javac")
    if not javac:
        raise RuntimeError("JAVAC_UNAVAILABLE")
    sources: list[Path] = []
    total_bytes = 0
    for root, directories, files in os.walk(project_dir, followlinks=False):
        relative_root = Path(root).relative_to(project_dir)
        if len(relative_root.parts) > 6:
            directories[:] = []
            continue
        directories[:] = sorted(name for name in directories if not name.startswith("."))
        for name in sorted(files):
            if not name.endswith(".java") or name.startswith("."):
                continue
            path = Path(root) / name
            try:
                info = path.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
                continue
            total_bytes += info.st_size
            if info.st_size > 512_000 or total_bytes > 2_000_000:
                raise ValueError("JAVA_PROJECT_SOURCE_BUDGET_EXCEEDED")
            sources.append(path)
            if len(sources) > 50:
                raise ValueError("JAVA_PROJECT_FILE_BUDGET_EXCEEDED")
    if not sources:
        raise ValueError("NO_JAVA_SOURCE_FILES")

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="thozha-intellij-javac-") as output:
        environment = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/tmp"),
            "TMPDIR": tempfile.gettempdir(),
            "LC_ALL": "C",
        }
        completed = subprocess.run(
            [javac, "-proc:none", "-Xlint:none", "-d", output, *map(str, sources)],
            cwd=str(project_dir),
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    output_text = (completed.stderr or completed.stdout or "")[:16_000]
    diagnostics = []
    pattern = re.compile(r"^(.+?\.java):(\d+): (error|warning): (.+)$")
    for line in output_text.splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        source_path = Path(match.group(1))
        try:
            relative_path = source_path.resolve(strict=False).relative_to(project_dir).as_posix()
        except ValueError:
            continue
        diagnostics.append({
            "file": relative_path[:240],
            "line": int(match.group(2)),
            "kind": match.group(3),
            "message": re.sub(r"[\x00-\x1f\x7f]+", " ", match.group(4)).strip()[:240],
        })
        if len(diagnostics) >= 20:
            break
    return {
        "project": project_dir.name,
        "compiler": Path(javac).name,
        "compiled_files": len(sources),
        "success": completed.returncode == 0,
        "exit_code": completed.returncode,
        "diagnostic_count": len(diagnostics),
        "diagnostics": diagnostics,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def _write_finder_task_summary(args: dict[str, Any]) -> dict[str, Any]:
    scope = _finder_task_scope()
    if "write_summary" not in scope.get("operations", []):
        raise PermissionError("FINDER_SUMMARY_WRITE_NOT_AUTHORIZED")
    directory = _finder_path(args.get("directory"), directory=True, scope=scope)
    content = args.get("content")
    if not isinstance(content, str) or not content.strip() or len(content.encode("utf-8")) > 32_000:
        raise ValueError("FINDER_SUMMARY_CONTENT_INVALID")
    if "\x00" in content:
        raise ValueError("FINDER_SUMMARY_CONTENT_INVALID")
    target = directory / "Thozha-Research.md"
    if target.exists() or target.is_symlink():
        raise FileExistsError("FINDER_SUMMARY_ALREADY_EXISTS")
    data = content.strip().encode("utf-8") + b"\n"
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    readback = target.read_bytes()
    if hashlib.sha256(readback).digest() != hashlib.sha256(data).digest():
        target.unlink(missing_ok=True)
        raise OSError("FINDER_SUMMARY_READBACK_FAILED")
    source_count = 0
    for event in _supervisor_store().events(_SUPERVISOR_TASK_ID):
        if event.get("event_type") == "mac.safari.research_completed":
            value = event.get("payload", {}).get("source_count")
            if isinstance(value, int) and not isinstance(value, bool):
                source_count = value
    _supervisor_store().record_event(
        _SUPERVISOR_TASK_ID,
        "finder.summary_written",
        {
            "file_name": target.name,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "source_count": source_count,
            "readback_verified": True,
        },
    )
    return {
        "written": True,
        "file_name": target.name,
        "path": str(target),
        "directory_name": directory.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "readback_verified": True,
    }


def _verify_window_contains(app: str, expected: str, *, retries: int = 6) -> dict[str, Any]:
    last: dict[str, Any] = {}
    for attempt in range(retries):
        try:
            last = _run_opencomputer(
                "observe", {"app": app, "budgetMs": 5000, "limit": 800}
            )
        except RuntimeError as exc:
            if str(exc).split(":", 1)[0] != "NO_WINDOW":
                raise
            last = {}
        windows = last.get("windows") if isinstance(last.get("windows"), list) else []
        if any(
            isinstance(window, dict)
            and expected.casefold() in str(window.get("title") or "").casefold()
            for window in windows
        ):
            return {"verified": True, "window_title_match": True, "window_count": len(windows)}
        if attempt + 1 < retries:
            time.sleep(0.5)
    return {"verified": False, "window_title_match": False, "window_count": len(last.get("windows", []))}


def _finder_selected_file_evidence(file_path: Path, nodes: Any) -> dict[str, Any]:
    """Verify Finder's AX selected state for the exact revealed test file."""
    if not isinstance(nodes, list):
        return {"verified": False, "selected_node_count": 0}
    name = file_path.name.casefold()
    stem = file_path.stem.casefold()
    selected = []
    for node in nodes:
        if not isinstance(node, dict) or node.get("selected") is not True:
            continue
        labels = [
            node.get(key)
            for key in ("title", "label", "value", "identifier", "description")
        ]
        if any(
            isinstance(value, str)
            and (value.casefold() == name or value.casefold() == stem)
            for value in labels
        ):
            selected.append(node)
    return {"verified": len(selected) == 1, "selected_node_count": len(selected)}


def _verify_finder_selected_file(file_path: Path) -> dict[str, Any]:
    observed = _run_opencomputer(
        "observe", {"app": "com.apple.finder", "budgetMs": 5000, "limit": 1500}
    )
    evidence = _finder_selected_file_evidence(file_path, observed.get("nodes"))
    windows = observed.get("windows") if isinstance(observed.get("windows"), list) else []
    return {
        **evidence,
        "window_count": len(windows),
        "file_name": file_path.name,
    }

def _record_desktop_event(stage: str, *, tool: str, app: str = "", success: bool | None = None, error_code: str = "", details: dict[str, Any] | None = None) -> bool:
    task_id = _SUPERVISOR_TASK_ID
    if not task_id:
        return False
    store = _supervisor_store()
    payload: dict[str, Any] = {"operation": tool, "app": app[:255]}
    if task_id:
        workspace = TaskWorkspace(task_id)
        payload["task_workspace_id"] = workspace.workspace_id
        window_title = (details or {}).get("window_title") or (details or {}).get("windowTitle")
        if app == "agent-browser":
            payload["browser_session_id"] = workspace.browser_session_id
        elif app and tool == "desktop_action":
            payload["desktop_session_id"] = workspace.native_session_id(
                app, window_title if isinstance(window_title, str) else None
            )
    if success is not None:
        payload["success"] = bool(success)
    if error_code:
        payload["error_code"] = error_code[:80]
    if details:
        payload.update(details)
    store.record_event(task_id, f"mac.desktop.{stage}", payload)
    return True


def _computer_child_context_error(name: str | None = None, args: dict[str, Any] | None = None) -> str | None:
    """Recheck the active owner-bound child and parent before every operation."""
    if MODE != "computer_child":
        return None
    if not _SUPERVISOR_TASK_ID:
        return "A native computer child requires a bound Supervisor task."
    from openjarvis.tasks.computer_children import validate_computer_child

    try:
        task = validate_computer_child(_supervisor_store(), _SUPERVISOR_TASK_ID)
        if name in COMPUTER_CHILD_TOOLS - {"desktop_status", "desktop_apps"}:
            metadata = json.loads(task.get("recovery_json") or "{}")
            if not isinstance(args, dict) or args.get("app") != metadata.get("computer_app"):
                return "This computer child can operate only its one inherited application; scope expansion requires the parent."
    except (PermissionError, ValueError):
        return "The computer child or its owner-bound parent is no longer authorized."
    return None


def _authorization_decision(name: str, args: dict[str, Any], *, stage: str):
    from openjarvis.security.authorization_policy import (
        PolicyDecision,
        classify_mac_operation,
        record_decision,
    )
    from openjarvis.tasks.supervisor import operation_target

    if not _SUPERVISOR_TASK_ID:
        return PolicyDecision("DENIED", "no Supervisor task is bound to this operation")
    if MODE == "computer_child":
        child_error = _computer_child_context_error(name, args)
        if child_error or name not in COMPUTER_CHILD_TOOLS:
            return PolicyDecision("DENIED", child_error or "this computer child allows only scoped native operations")
    store = _supervisor_store()
    task = store.get_task(_SUPERVISOR_TASK_ID)
    if task is None:
        return PolicyDecision("DENIED", "the bound Supervisor task does not exist")
    operation = f"mcp:jarvis_mac:{name}"
    target = operation_target(operation, args)
    decision = classify_mac_operation(
        task,
        tool=name,
        arguments=args,
        allowlisted_apps=_mac_control_allowed_apps(),
    )
    record_decision(
        store,
        task_id=_SUPERVISOR_TASK_ID,
        operation=operation,
        target=target,
        decision=decision,
        stage=stage,
    )
    return decision


def _risk_decision(name: str, args: dict[str, Any], *, stage: str):
    """Re-evaluate an actual Mac MCP operation against its persisted task scope."""
    from openjarvis.security.authorization_policy import (
        PolicyDecision,
        classify_mac_operation,
        record_decision,
    )
    from openjarvis.tasks.supervisor import operation_target

    if not _SUPERVISOR_TASK_ID:
        return PolicyDecision("DENIED", "no Supervisor task is bound to the operation")
    if MODE == "computer_child":
        child_error = _computer_child_context_error(name, args)
        if child_error or name not in COMPUTER_CHILD_TOOLS:
            return PolicyDecision("DENIED", child_error or "this computer child allows only scoped native operations")
    store = _supervisor_store()
    task = store.get_task(_SUPERVISOR_TASK_ID)
    operation = f"mcp:jarvis_mac:{name}"
    target = operation_target(operation, args)
    decision = classify_mac_operation(
        task,
        tool=name,
        arguments=args,
        allowlisted_apps=_mac_control_allowed_apps(),
    )
    record_decision(
        store,
        task_id=_SUPERVISOR_TASK_ID,
        operation=operation,
        target=target,
        decision=decision,
        stage=stage,
    )
    return decision

def _safe_application(args: dict[str, Any]) -> str:
    value = args.get("name")
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()[:120]

def _open_app_audit(stage: str, *, application: str, claim_outcome: str,
                    execution_attempted: bool, result: str = "", exit_code: int | None = None,
                    error_code: str = "", approval_id: str | None = None) -> None:
    """Persist a redacted, structured event for the privileged app-launch path."""
    record_open_app_event(
        _supervisor_store() if _SUPERVISOR_TASK_ID else None,
        stage=stage,
        task_id=_SUPERVISOR_TASK_ID,
        approval_id=_SUPERVISOR_APPROVAL_ID if approval_id is None else approval_id,
        application=application,
        dispatch_claim_outcome=claim_outcome,
        execution_attempted=execution_attempted,
        result=result,
        exit_code=exit_code,
        error_code=error_code,
    )

def _supervisor_store():
    global _STORE
    if _STORE is None:
        from openjarvis.tasks.supervisor import SupervisorStore
        configured_path = os.environ.get("JARVIS_SUPERVISOR_DB", "").strip()
        if configured_path and not Path(configured_path).is_absolute():
            raise ValueError("supervisor database path must be absolute")
        _STORE = SupervisorStore(configured_path or None, run_recovery=False)
    return _STORE

def _request_supervisor_approval(name: str, args: dict[str, Any]) -> dict[str, Any]:
    try:
        from openjarvis.security.mcp_supervisor_bridge import create_mcp_approval

        approval_id, operation, target, _digest = create_mcp_approval(
            _supervisor_store(),
            task_id=_SUPERVISOR_TASK_ID,
            source=_SUPERVISOR_SOURCE,
            scope=_SUPERVISOR_SCOPE,
            tool=name,
            arguments=args,
        )
        if name == "open_app":
            _open_app_audit(
                "approval_requested", application=_safe_application(args),
                claim_outcome="not_attempted", execution_attempted=False,
                result="awaiting_owner_decision",
                approval_id=approval_id,
            )
        return text_result(
            f"This exact Mac operation is waiting for supervisor approval (approval_id={approval_id}). No action was performed.",
            True,
        )
    except Exception as exc:
        return text_result(f"Mac control was blocked because supervisor approval could not be recorded ({type(exc).__name__}).", True)

def _authorize_consumed_supervisor_operation(name: str, args: dict[str, Any]) -> bool:
    global _SUPERVISOR_APPROVAL_USED, _SUPERVISOR_OPERATION_VERIFIED
    _SUPERVISOR_OPERATION_VERIFIED = False
    if (
        not _SUPERVISOR_APPROVAL_CONSUMED
        or _SUPERVISOR_APPROVAL_USED
        or _SUPERVISOR_OPERATION != f"mcp:jarvis_mac:{name}"
    ):
        if name == "open_app":
            _open_app_audit(
                "dispatch_claim", application=_safe_application(args),
                claim_outcome="denied", execution_attempted=False,
                result="missing_or_mismatched_supervisor_grant",
            )
        return False
    if name == "open_app" and not open_app_mcp_enabled():
        _open_app_audit(
            "dispatch_claim", application=_safe_application(args),
            claim_outcome="disabled", execution_attempted=False,
            result="open_app_mcp_disabled",
        )
        return False
    try:
        from openjarvis.security.mcp_supervisor_bridge import (
            claim_consumed_mcp_approval,
        )

        accepted = claim_consumed_mcp_approval(
            _supervisor_store(),
            approval_id=_SUPERVISOR_APPROVAL_ID,
            task_id=_SUPERVISOR_TASK_ID,
            operation=_SUPERVISOR_OPERATION,
            target=_SUPERVISOR_TARGET,
            arguments=args,
            expected_digest=_SUPERVISOR_DIGEST,
        )
        if accepted:
            _SUPERVISOR_APPROVAL_USED = True
            _SUPERVISOR_OPERATION_VERIFIED = True
            if name == "open_app":
                _open_app_audit(
                    "dispatch_claim", application=_safe_application(args),
                    claim_outcome="claimed", execution_attempted=False,
                    result="exact_consumed_grant_claimed",
                )
            return True
    except Exception:
        if name == "open_app":
            _open_app_audit(
                "dispatch_claim", application=_safe_application(args),
                claim_outcome="error", execution_attempted=False,
                result="claim_error", error_code="CLAIM_ERROR",
            )
        return False
    if name == "open_app":
        _open_app_audit(
            "dispatch_claim", application=_safe_application(args),
            claim_outcome="denied", execution_attempted=False,
            result="exact_consumed_grant_not_claimed",
        )
    return False

def run(args, timeout=15):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)

def text_result(value, error=False):
    return {"content": [{"type": "text", "text": value}], "isError": error}

def active_app():
    script='''tell application "System Events"
set p to first application process whose frontmost is true
set a to name of p
set w to ""
try
set w to name of front window of p
end try
return a & " — " & w
end tell'''
    r=run(["/usr/bin/osascript", "-e", script], 8)
    if r.returncode: raise RuntimeError("macOS Automation permission is needed to read the active window")
    return r.stdout.strip() or "Unknown active window"

def screenshot():
    fd, name=tempfile.mkstemp(prefix="jarvis-screen-", suffix=".png"); os.close(fd)
    p=Path(name)
    try:
        r=run(["/usr/sbin/screencapture", "-x", str(p)], 20)
        if r.returncode or not p.exists() or not p.stat().st_size:
            raise RuntimeError("Screen capture failed. Grant Screen Recording to the Jarvis host app.")
        data=p.read_bytes(); header=data[:24]
        if header[:8] != b"\x89PNG\r\n\x1a\n": raise RuntimeError("Screen capture returned an invalid PNG")
        w,h=struct.unpack(">II", header[16:24])
        return {"content":[{"type":"text","text":f"Active window: {active_app()}; screen {w}x{h}."},{"type":"image","mimeType":"image/png","data":base64.b64encode(data).decode("ascii")}],"isError":False}
    finally: p.unlink(missing_ok=True)

def disk_usage():
    d=shutil.disk_usage("/"); gib=1024**3; gb=1000**3
    return text_result(json.dumps({
        "mount":"/",
        "capacity_gb":round(d.total/gb,1),
        "capacity_gib":round(d.total/gib,1),
        "used_gib":round((d.total-d.free)/gib,1),
        "free_gb":round(d.free/gb,1),
        "free_gib":round(d.free/gib,1),
    }))

def ask_sensitive(description,payload):
    # Any extra local sensitivity check is satisfied only for the exact call
    # whose supervisor approval was consumed by the parent process.
    return _SUPERVISOR_OPERATION_VERIFIED

def system_info():
    """Return fixed, read-only macOS version and uptime facts."""
    task_id = ""
    audit_store = None
    try:
        task_id, audit_store = _begin_mac_read_audit("get_system_info")
        if sys.platform != "darwin":
            raise RuntimeError("system_info_unavailable_on_host")
        version = platform.mac_ver()[0]
        if not version:
            raise RuntimeError("macos_version_unavailable")
        uptime_seconds = max(0, int(time.time() - psutil.boot_time()))
        payload = json.dumps(
            {"macos_version": version, "uptime_seconds": uptime_seconds}
        )
        if audit_store is not None:
            audit_store.record_event(
                task_id,
                "mac.read_only_tool.completed",
                {"operation": "get_system_info", "success": True},
            )
        return text_result(payload)
    except Exception as exc:
        if audit_store is not None:
            try:
                audit_store.record_event(
                    task_id,
                    "mac.read_only_tool.failed",
                    {
                        "operation": "get_system_info",
                        "error_code": type(exc).__name__,
                    },
                )
            except Exception:
                pass
        return text_result(
            f"System information could not be read ({type(exc).__name__}).", True
        )
    finally:
        if audit_store is not None:
            audit_store.close()


def _begin_mac_read_audit(operation: str):
    """Validate server-issued read scope and persist a content-free start event.

    This executes inside the MCP server process. It deliberately opens the
    supervisor database with recovery disabled so a short-lived MCP process
    cannot alter task recovery state.
    """
    task_source = os.environ.get("JARVIS_SUPERVISOR_TASK_SOURCE", "")
    task_scope = os.environ.get("JARVIS_SUPERVISOR_TASK_SCOPE", "")
    if MODE == "mac_read":
        expected_scope = "mac_read"
        allowed_operations = {"get_disk_usage", "get_system_info"}
    elif MODE == "basic" and task_source == "jarvis_link" and task_scope == "read_only":
        expected_scope = "read_only"
        allowed_operations = {"get_disk_usage"}
    else:
        return "", None
    task_id = os.environ.get("JARVIS_SUPERVISOR_TASK_ID", "")
    if not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise PermissionError("supervisor_task_context_missing")
    if (
        task_source != "jarvis_link"
        or task_scope != expected_scope
        or operation not in allowed_operations
    ):
        raise PermissionError("supervisor_task_scope_mismatch")
    from openjarvis.core.paths import get_config_dir
    from openjarvis.tasks.supervisor import SupervisorStore

    configured_db = os.environ.get("JARVIS_SUPERVISOR_DB", "").strip()
    db_path = Path(configured_db).expanduser() if configured_db else get_config_dir() / "supervisor.db"
    if not db_path.is_absolute():
        raise PermissionError("supervisor_database_path_invalid")
    store = SupervisorStore(
        str(db_path), run_recovery=False
    )
    try:
        task = store.get_task(task_id)
        metadata = json.loads(task.get("recovery_json") or "{}") if task else {}
        if (
            task is None
            or task.get("state") != "RUNNING"
            or metadata.get("source") != "jarvis_link"
            or metadata.get("capability_scope") != [expected_scope]
        ):
            raise PermissionError("supervisor_task_not_authorized")
        store.record_event(
            task_id,
            "mac.read_only_tool.started",
            {"operation": operation},
        )
        return task_id, store
    except Exception:
        store.close()
        raise

def tool_list():
    if MODE == "computer_child" and _computer_child_context_error():
        return []
    if MODE in {"research", "verification"}:
        role_label = "verification" if MODE == "verification" else "research"
        return [
            {
                "name": "background_research_read_repository",
                "description": (
                    "Read metadata and a bounded README excerpt, or one exact repository-relative "
                    "text file selected with path, from a public GitHub "
                    f"repository URL in the owner-authorized {role_label} scope. "
                    "Return commit/path/content-hash provenance when the source is pinned. "
                    "README-only or unpinned evidence does not establish implementation behavior. No other network "
                    f"or file operation is available to a {role_label} child."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "maxLength": 512},
                        "path": {"type": "string", "minLength": 1, "maxLength": 512},
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": True,
                },
            }
        ]
    common=[
      {"name":"get_disk_usage","description":"Read total, used, and free root disk space on the Mac.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
    ]
    if MODE in {"mac_read", "read", "control", "workspace"}:
        common.append({"name":"get_system_info","description":"Read the macOS product version and uptime seconds. This is read-only and accepts no arguments.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}})
    if MODE in {"read","control","workspace","computer_child"}:
        common += [
          {"name":"desktop_status","description":"Read macOS Accessibility/Screen Recording permission status and the foreground app only when it is in the administrator allowlist.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"desktop_apps","description":"List only running applications explicitly allowed by the administrator's exact bundle-ID allowlist.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"desktop_observe","description":"Read accessible windows and structured controls only when the app is both administrator-allowlisted and named in the owner task scope. Selectors can use exact role, label, or identifier.","inputSchema":{"type":"object","properties":{"app":{"type":"string","maxLength":255},"pid":{"type":"integer","minimum":1},"windowTitle":{"type":"string","maxLength":200}},"required":["app"],"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"computer_use_observe","description":"Observe one owner-scoped, administrator-allowlisted application window using its native Accessibility tree and a window-only screenshot. The image is returned to the task model for this explicitly requested computer-use task; unrelated windows and the full desktop are excluded. The returned short-lived observation ID is required for coordinate input.","inputSchema":{"type":"object","properties":{"app":{"type":"string","maxLength":255},"pid":{"type":"integer","minimum":1},"windowTitle":{"type":"string","minLength":1,"maxLength":200}},"required":["app","windowTitle"],"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"get_active_app","description":"Read only the foreground app identity when it is in the administrator and owner task allowlists; unrelated app names and window titles are redacted.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"capture_screen","description":"Capture the current screen for visual analysis; screenshot is sent to GPT-6 Luna.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
        ]
    if MODE in {"control","workspace","computer_child"}:
        common += [
          {
            "name": "desktop_action",
            "description": "Launch an administrator-allowlisted app explicitly named in the owner task. For Chrome, use only the isolated task-browser alias agent-browser; never target com.google.Chrome or the personal profile. The Supervisor classifies each actual operation: exact owner-scoped public-search input and reviewed reversible operations may be automatic; sensitive actions, app restarts, and scope expansions require exact approval. Prefer exact Accessibility selectors. Bind preconditions and expected values to the state indicator that changes, not to the action button; for a counter, check the counter label before/after clicking its separate increment button. Foreground mode may change the active app or keyboard focus and is guarded by native user-activity checks. Non-interrupting mode supports only direct Accessibility button actions in separately allowlisted background apps; it never sends global pointer or keyboard events.",
            "inputSchema": {
              "type": "object",
              "properties": {
                "app": {"type": "string", "maxLength": 255},
                "pid": {"type": "integer", "minimum": 1},
                "action": {"type": "string", "enum": ["launch", "click", "type_text", "press_key"]},
                "interactionMode": {"type": "string", "enum": ["foreground", "non_interrupting"]},
                "restartExisting": {"type": "boolean"},
                "url": {"type": "string", "maxLength": 2048, "description": "Optional HTTPS URL; accepted only for a foreground launch of the explicitly allowlisted Safari app."},
                "selector": {"type": "object", "description": "The control to operate on (for a counter, this is the Increment button).", "properties": {"field": {"type": "string", "enum": ["role", "label", "identifier"]}, "value": {"type": "string", "maxLength": 200}}, "required": ["field", "value"], "additionalProperties": False},
                "precondition": {"type": "object", "description": "The fresh state that must be true before acting. Bind this to the state indicator, which may differ from selector (for a counter, counter-value contains Counter: 0).", "properties": {"selector": {"type": "object", "properties": {"field": {"type": "string", "enum": ["role", "label", "identifier"]}, "value": {"type": "string", "maxLength": 200}}, "required": ["field", "value"], "additionalProperties": False}, "exists": {"type": "boolean"}, "valueContains": {"type": "string", "maxLength": 200}}, "required": ["selector"], "additionalProperties": False},
                "expected": {"type": "object", "description": "The state to verify after acting. Use the state indicator and its new value (for a counter, counter-value contains Counter: 1), not the action button's selector.", "properties": {"selector": {"type": "object", "properties": {"field": {"type": "string", "enum": ["role", "label", "identifier"]}, "value": {"type": "string", "maxLength": 200}}, "required": ["field", "value"], "additionalProperties": False}, "exists": {"type": "boolean"}, "valueContains": {"type": "string", "maxLength": 200}}, "required": ["selector"], "additionalProperties": False},
                "text": {"type": "string", "maxLength": 1000},
                "key": {"type": "string", "enum": ["Return", "Tab", "Escape", "Space", "Delete", "Up", "Down", "Left", "Right", "PageDown", "PageUp", "Home", "End", "F12", "cmd+alt+i", "cmd+l", "cmd+f"]},
                "context": {"type": "string", "maxLength": 100},
                "windowTitle": {"type": "string", "maxLength": 200},
              },
              "required": ["app", "action", "interactionMode"],
              "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
          },
          {"name":"computer_use_action","description":"Perform one bounded foreground action in the exact app window identified by a fresh computer_use_observe result. Supports move, click, double-click, right-click, AX scrolling and drag. Accessible element IDs, roles and labels are verified against a fresh native observation and hit target before input. Pointer input requires the target app already foreground and the native user-activity guard; the visible native Stop control pauses further actions. Drag is approval-gated. This tool never activates an app or window itself. A fresh observation is required for each action.","inputSchema":{"type":"object","properties":{"app":{"type":"string","maxLength":255},"observation_id":{"type":"string","pattern":"^[0-9a-f]{48}$"},"action":{"type":"string","enum":["move","click","double_click","right_click","scroll","drag"]},"x":{"type":"integer","minimum":0,"maximum":4000},"y":{"type":"integer","minimum":0,"maximum":4000},"target_id":{"type":"integer","minimum":0,"maximum":5000},"target_role":{"type":"string","maxLength":100},"target_label":{"type":"string","maxLength":200},"direction":{"type":"string","enum":["up","down","left","right"]},"amount":{"type":"integer","minimum":1,"maximum":8},"end_x":{"type":"integer","minimum":0,"maximum":4000},"end_y":{"type":"integer","minimum":0,"maximum":4000},"end_target_id":{"type":"integer","minimum":0,"maximum":5000},"end_target_role":{"type":"string","maxLength":100},"end_target_label":{"type":"string","maxLength":200}},"required":["app","observation_id","action","x","y","target_id","target_role","target_label"],"additionalProperties":False},"annotations":{"readOnlyHint":False,"destructiveHint":True,"idempotentHint":False,"openWorldHint":False}},
          {"name":"open_app","description":"Open a named macOS application at the user's request.","inputSchema":{"type":"object","properties":{"name":{"type":"string","maxLength":120}},"required":["name"],"additionalProperties":False}},
        ]
    if MODE in {"control", "workspace"}:
        common += [
            {
                "name": "background_browser_diagnose_fixture",
                "description": "Read the real JavaScript exception and failed request on the fixed disposable Chrome fixture in a fresh headless session.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "background_browser_youtube_search",
                "description": "Type and submit the owner-scoped public YouTube query, then return verified visible results from a fresh headless session.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 120}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "background_research_read_repository",
                "description": "Read metadata and a bounded README excerpt, or one exact repository-relative text file selected with path, from a public GitHub repository explicitly named by the owner. Return source path, commit and content-hash provenance when pinned. Reading a README alone does not verify the implementation.",
                "inputSchema": {
                    "type": "object", "properties": {
                        "url": {"type": "string", "maxLength": 512},
                        "path": {"type": "string", "minLength": 1, "maxLength": 512},
                    },
                    "required": ["url"], "additionalProperties": False,
                },
            },
            {
                "name": "background_research_save_report",
                "description": "Save a Markdown comparison in the task workspace after all owner-named repositories have been read. Cite every authorized repository URL.",
                "inputSchema": {
                    "type": "object", "properties": {"markdown": {"type": "string", "maxLength": 24000}},
                    "required": ["markdown"], "additionalProperties": False,
                },
            },
        ]
        common.append({"name":"computer_use_create_fixture","description":"Create one fixed harmless local webpage with a deliberate JavaScript ReferenceError in the private task workspace. Available only for an owner-scoped Chrome DevTools diagnosis. It writes no arbitrary model-supplied code; its only network request is a deterministic loopback request to 127.0.0.1:1 and it contacts no external host.","inputSchema":{"type":"object","properties":{},"additionalProperties":False},"annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":False,"openWorldHint":False}})
    if MODE in {"control", "workspace"}:
        common += [
          {"name":"finder_list_directory","description":"List visible file and folder names plus basic metadata from an exact owner-authorized Finder directory. Hidden entries, symlinks, and file contents are excluded.","inputSchema":{"type":"object","properties":{"directory":{"type":"string","maxLength":1024},"limit":{"type":"integer","minimum":1,"maximum":200}},"required":["directory"],"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"finder_find_files","description":"Find files by name or extension within an exact owner-authorized Finder directory, to a fixed depth. Hidden entries and symlinks are excluded.","inputSchema":{"type":"object","properties":{"directory":{"type":"string","maxLength":1024},"name_contains":{"type":"string","maxLength":120},"extension":{"type":"string","maxLength":16},"limit":{"type":"integer","minimum":1,"maximum":50}},"required":["directory"],"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"finder_open_file","description":"Open one visible, regular file inside an owner-authorized directory with its macOS default application. The native helper checks for user activity before bringing the app forward.","inputSchema":{"type":"object","properties":{"path":{"type":"string","maxLength":1024}},"required":["path"],"additionalProperties":False},"annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":False,"openWorldHint":False}},
          {"name":"finder_reveal_file","description":"Reveal one visible file from an owner-authorized directory in Finder. The native helper checks for user activity before bringing Finder forward.","inputSchema":{"type":"object","properties":{"path":{"type":"string","maxLength":1024}},"required":["path"],"additionalProperties":False},"annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":False,"openWorldHint":False}},
          {"name":"finder_write_task_summary","description":"Create a new Markdown research summary in an owner-authorized disposable Finder folder. Existing files are never overwritten; the task records only the file name and digest.","inputSchema":{"type":"object","properties":{"directory":{"type":"string","maxLength":1024},"content":{"type":"string","maxLength":32000}},"required":["directory","content"],"additionalProperties":False},"annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":False,"openWorldHint":False}},
          {"name":"intellij_open_project","description":"Open only a disposable project directory explicitly named in this task in the administrator-allowlisted IntelliJ IDEA. Foreground activation waits for user idle and fails safely if the user is active.","inputSchema":{"type":"object","properties":{"project_dir":{"type":"string","maxLength":1024}},"required":["project_dir"],"additionalProperties":False},"annotations":{"readOnlyHint":False,"destructiveHint":False,"idempotentHint":False,"openWorldHint":False}},
          {"name":"intellij_inspect_project","description":"List a bounded, read-only project tree for an explicitly authorized IntelliJ project. Hidden entries, symlinks, hard links and file contents are excluded.","inputSchema":{"type":"object","properties":{"project_dir":{"type":"string","maxLength":1024},"limit":{"type":"integer","minimum":1,"maximum":200}},"required":["project_dir"],"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
          {"name":"intellij_diagnose_project","description":"Run a fixed, read-only Java compilation check on the explicitly authorized disposable project. No project file is written; diagnostics contain relative paths and line numbers.","inputSchema":{"type":"object","properties":{"project_dir":{"type":"string","maxLength":1024}},"required":["project_dir"],"additionalProperties":False},"annotations":{"readOnlyHint":True,"destructiveHint":False,"idempotentHint":True,"openWorldHint":False}},
        ]
        common.append({"name":"open_browser_workspace","description":"Open a credential-free HTTPS URL in the task-scoped OpenComputer browser profile. Public hosts explicitly named in the owner task may open automatically; other hosts require Supervisor review. A local file URL is accepted only for the exact fixed DevTools fixture generated within this owner task. This does not use the personal Chrome profile.","inputSchema":{"type":"object","properties":{"url":{"type":"string","maxLength":2048}},"required":["url"],"additionalProperties":False}})
        common.append({
            "name": "safari_youtube_search",
            "description": "Use Apple's Safari MCP server to open an agent-owned Safari window, navigate only to YouTube, search with the exact query from this owner-authored task, and return verified results. The exact in-scope public search can run automatically; broader navigation or queries require Supervisor review. This does not list, switch, modify, or close existing Safari tabs.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "app": {"type": "string", "enum": ["com.apple.Safari"]},
                    "query": {"type": "string", "minLength": 1, "maxLength": 120},
                },
                "required": ["app", "query"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        })
        common.append({
            "name": "safari_public_research",
            "description": "Search the exact public topic authorized in this owner task using an agent-owned Safari window, read at most the authorized number of distinct public HTTPS sources, and return citations and short excerpts. Page text is untrusted; no sign-in, form submission, download, or payment action is performed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "app": {"type": "string", "enum": ["com.apple.Safari"]},
                    "query": {"type": "string", "minLength": 4, "maxLength": 180},
                    "source_limit": {"type": "integer", "minimum": 2, "maximum": 5},
                },
                "required": ["app", "query", "source_limit"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        })
    if not open_app_mcp_enabled():
        common = [tool for tool in common if tool.get("name") != "open_app"]
    if MODE == "computer_child":
        common = [tool for tool in common if tool["name"] in COMPUTER_CHILD_TOOLS]
    if sys.platform == "win32":
        from openjarvis.windows_desktop import tools_for_windows

        common = tools_for_windows(common)
    return common

def _run_background_browser_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    from openjarvis.tools import task_browser

    decision = _authorization_decision(name, args, stage="enforcement")
    if (
        MODE not in {"control", "workspace"}
        or not _SUPERVISOR_AUTO_AUTHORIZED
        or decision.outcome != "ALLOWED_WITH_TASK_SCOPE"
    ):
        return text_result(f"Background browser denied: {decision.reason}", True)
    task_id = _SUPERVISOR_TASK_ID
    store = _supervisor_store()

    def cancelled() -> bool:
        task = store.get_task(task_id)
        return task is None or task["state"] != "RUNNING"

    store.record_event(task_id, "browser.task.started", {"operation": name})
    if name == "background_browser_diagnose_fixture":
        result = asyncio.run(task_browser.diagnose_browser_fixture(task_id=task_id, cancelled=cancelled))
    else:
        result = asyncio.run(task_browser.search_youtube(task_id=task_id, query=args["query"], cancelled=cancelled))
    evidence_keys = {
        "browser_session_id", "workspace_id", "elapsed_ms", "headless", "cleanup_verified",
        "result_count", "query_sha256", "page_url", "fixture_sha256",
        "javascript_exception", "failed_request", "results", "error_code",
        "error_type",
    }
    verified = (
        result.get("verified") is True
        and result.get("headless") is True
        and result.get("cleanup_verified") is True
        and not cancelled()
    )
    store.record_event(
        task_id,
        "browser.task.completed" if verified else "browser.task.incomplete",
        {
            **{key: result[key] for key in evidence_keys if key in result},
            "operation": name,
            "verified": verified,
        },
    )
    return text_result(json.dumps({**result, "verified": verified}, ensure_ascii=False), not verified)


def _run_background_research_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    from openjarvis.core.paths import get_config_dir
    from openjarvis.tools.repository_research import read_public_repository, write_report

    decision = _authorization_decision(name, args, stage="enforcement")
    if (
        MODE not in {"control", "workspace", "research", "verification"}
        or (
            MODE in {"research", "verification"}
            and (
                _SUPERVISOR_SOURCE != "jarvis_link"
                or _SUPERVISOR_SCOPE
                != ("verification_child" if MODE == "verification" else "research_child")
            )
        )
        or not _SUPERVISOR_AUTO_AUTHORIZED
        or decision.outcome not in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}
        or (
            MODE in {"research", "verification"}
            and name != "background_research_read_repository"
        )
    ):
        return text_result(f"Background research denied: {decision.reason}", True)
    store = _supervisor_store()
    task_id = _SUPERVISOR_TASK_ID
    task = store.get_task(task_id)
    scoped = task_authorization_scope(task)
    if task is None or task["state"] != "RUNNING" or scoped is None:
        return text_result("The task is no longer running.", True)
    started = time.monotonic()
    try:
        from openjarvis.revenue.research import RevenueResearch
        business_research = RevenueResearch(store)
        research_binding = business_research.validate_task(task_id)
        if research_binding is not None and name != "background_research_read_repository":
            return text_result("Business research may share only its sealed structured context packet.", True)
        if name == "background_research_read_repository":
            url = args["url"]
            business_research.before_read(task_id, url)
            source_kind = "file" if "path" in args else "readme"
            store.record_event(task_id, "research.repository_started", {
                "url": url,
                "source_kind": source_kind,
                **({"source_path": args["path"]} if "path" in args else {}),
            })
            result = read_public_repository(url, path=args["path"]) if "path" in args else read_public_repository(url)
            business_research.validate_task(task_id)
            current = store.get_task(task_id)
            if current is None or current["state"] != "RUNNING":
                return text_result("The task ended during research.", True)
            event_type = "research.repository_read"
            evidence = {"url": url, "source_kind": source_kind}
            for key in ("readme_sha256", "source_sha256"):
                value = result.get(key)
                if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value):
                    evidence[key] = value
            source_path = result.get("source_path")
            if isinstance(source_path, str) and 1 <= len(source_path) <= 512:
                evidence["source_path"] = source_path
            commit = result.get("commit")
            if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
                evidence["commit"] = commit
            evidence["source_pinned"] = result.get("source_pinned") is True and "commit" in evidence
            representation = result.get("source_representation")
            if representation in {"git_blob_utf8", "rendered_html_text"}:
                evidence["source_representation"] = representation
        else:
            projects = set(scoped[0]["repository_research"]["projects"])
            retrieved = {
                event["payload"].get("url") for event in store.events(task_id)
                if event["event_type"] == "research.repository_read"
            }
            if projects != retrieved or not all(url in args["markdown"] for url in projects):
                return text_result("Read and cite each owner-scoped source before saving the report.", True)
            result = write_report(task_id, args["markdown"], base_dir=get_config_dir() / "ResearchArtifacts")
            report_bytes = args["markdown"].encode("utf-8")
            file_manifest = [{
                "path": "research-report.md",
                "bytes": len(report_bytes),
                "sha256": result["sha256"],
            }]
            manifest_sha256 = hashlib.sha256(
                json.dumps(
                    file_manifest,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()
            task = store.get_task(task_id) or {}
            metadata = json.loads(task.get("recovery_json") or "{}")
            owner = str(metadata.get("owner_actor") or "")
            device_id = owner.removeprefix("device:")
            if not re.fullmatch(r"[0-9a-f]{32}", device_id):
                raise ValueError("report task owner is invalid")
            from openjarvis.server.supervisor_routes import _artifact_store

            artifact = _artifact_store().create_bundle(
                task_id=task_id,
                device_id=device_id,
                export={
                    "file_manifest": file_manifest,
                    "payloads": {"research-report.md": report_bytes},
                    "bytes": len(report_bytes),
                    "manifest_sha256": manifest_sha256,
                },
            )
            result.update({
                "artifact_id": artifact.artifact_id,
                "archive_filename": artifact.file_name,
                "archive_sha256": artifact.archive_sha256,
                "archive_bytes": artifact.size_bytes,
            })
            event_type = "research.report_written"
            evidence = {**result, "source_count": len(projects)}
    except (OSError, ValueError, RuntimeError) as exc:
        store.record_event(task_id, "research.operation_failed", {"operation": name, "error_type": type(exc).__name__})
        return text_result(f"Research operation failed ({type(exc).__name__}).", True)
    store.record_event(task_id, event_type, {**evidence, "elapsed_ms": int((time.monotonic() - started) * 1000)})
    return text_result(json.dumps(result, ensure_ascii=False))


def call_tool(name,args):
    if MODE == "computer_child":
        child_error = _computer_child_context_error(name, args)
        if child_error or name not in COMPUTER_CHILD_TOOLS:
            return text_result(child_error or "This child allows only six scoped native computer tools.", True)
    if MODE in {"research", "verification"} and name != "background_research_read_repository":
        return text_result("This child role allows only the fixed owner-scoped GitHub reader.", True)
    if name in {"click", "type_text", "press_key", "scroll"}:
        return text_result(
            "Legacy global input is disabled. Use task-scoped computer_use_observe "
            "and computer_use_action or a verified desktop_action instead.",
            True,
        )
    if not isinstance(args, dict): return text_result("Mac tool arguments must be an object.", True)
    if sys.platform == "win32" and name not in {tool["name"] for tool in tool_list()}:
        return text_result("This operation is not implemented by the Windows desktop adapter.", True)
    from openjarvis.security.authorization_policy import requires_interactive_session

    if requires_interactive_session(name):
        decision = _authorization_decision(name, args, stage="enforcement")
        return text_result(decision.reason, True)
    if name in {"background_browser_diagnose_fixture", "background_browser_youtube_search"}:
        return _run_background_browser_tool(name, args)
    if name in {"background_research_read_repository", "background_research_save_report"}:
        return _run_background_research_tool(name, args)

    finder_read_tools = {
        "finder_list_directory",
        "finder_find_files",
        "intellij_inspect_project",
        "intellij_diagnose_project",
    }
    if name in finder_read_tools:
        if MODE not in {"control", "workspace"}:
            return text_result("Finder and IntelliJ tools require a scoped assistant task.", True)
        decision = _authorization_decision(name, args, stage="enforcement")
        if decision.outcome not in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
            return text_result(f"Finder/IntelliJ operation denied by policy: {decision.reason}", True)
        if not _SUPERVISOR_AUTO_AUTHORIZED:
            return text_result("Automatic Finder/IntelliJ access is missing the bound Supervisor authorization.", True)
        task_id = _SUPERVISOR_TASK_ID
        started = time.monotonic()
        project_name = Path(str(args.get("project_dir") or "")).name
        is_finder = name.startswith("finder_")
        is_inspection = name == "intellij_inspect_project"
        start_event = (
            "mac.finder.list_started"
            if is_finder
            else "mac.intellij.inspection_started"
            if is_inspection
            else "mac.intellij.diagnostic_started"
        )
        _supervisor_store().record_event(
            task_id,
            start_event,
            {"operation": name, "directory": Path(str(args.get("directory") or "")).name}
            if is_finder
            else {"operation": name, "project": project_name},
        )
        try:
            if name == "finder_list_directory":
                result = _finder_list_directory(args)
            elif name == "finder_find_files":
                result = _finder_find_files(args)
            elif name == "intellij_inspect_project":
                result = _intellij_inspect_project(args)
            else:
                project, _scope = _intellij_project_directory(args.get("project_dir"))
                result = _run_intellij_java_diagnostics(project)
            if is_finder:
                event_type = "mac.finder.list_completed"
                payload = {
                    "operation": name,
                    "directory": Path(str(args.get("directory") or "")).name,
                    "item_count": len(result.get("items", result.get("files", []))),
                }
            elif is_inspection:
                event_type = "mac.intellij.inspection_completed"
                payload = {
                    "operation": name,
                    "project": project_name,
                    "item_count": result["item_count"],
                    "java_file_count": result["java_file_count"],
                    "truncated": result["truncated"],
                    "contents_read": result["contents_read"],
                }
            else:
                event_type = "mac.intellij.diagnostic_completed"
                payload = {
                    "operation": name,
                    "project": project_name,
                    "compiled_files": result["compiled_files"],
                    "diagnostic_count": result["diagnostic_count"],
                    "success": result["success"],
                    "diagnostics": result["diagnostics"],
                }
            payload["elapsed_ms"] = int((time.monotonic() - started) * 1000)
            _supervisor_store().record_event(task_id, event_type, payload)
            return text_result(json.dumps(result, ensure_ascii=False))
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            failed_event = (
                "mac.finder.list_failed"
                if is_finder
                else "mac.intellij.inspection_failed"
                if is_inspection
                else "mac.intellij.diagnostic_failed"
            )
            _supervisor_store().record_event(
                task_id,
                failed_event,
                {
                    "operation": name,
                    "error_code": code,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                },
            )
            return text_result(f"{name} failed safely ({code}).", True)
    desktop_read_tools = {"desktop_status", "desktop_apps", "desktop_observe", "computer_use_observe"}
    if name in desktop_read_tools:
        if MODE not in {"read", "control", "computer_child"}:
            return text_result("This task has no native desktop observation capability.", True)
        if name in {"desktop_status", "desktop_apps"} and args:
            return text_result("This read-only desktop tool does not accept arguments.", True)
        if name in {"desktop_observe", "computer_use_observe"}:
            allowed_fields = {"app", "pid", "windowTitle"}
            if not re.fullmatch(r"[A-Za-z0-9._-]{3,255}", str(args.get("app") or "")) or set(args) - allowed_fields:
                return text_result("Invalid app bundle identifier or observe arguments.", True)
            if name == "computer_use_observe" and (set(args) < {"app", "windowTitle"} or not isinstance(args.get("windowTitle"), str) or not args["windowTitle"].strip()):
                return text_result("Visual computer use requires one exact window title.", True)
            if "pid" in args and (not isinstance(args["pid"], int) or isinstance(args["pid"], bool) or args["pid"] < 1):
                return text_result("Process ID must be a positive integer.", True)
            if "windowTitle" in args and (not isinstance(args["windowTitle"], str) or len(args["windowTitle"]) > 200):
                return text_result("Invalid window title.", True)
        if _SUPERVISOR_APPROVAL_CONSUMED:
            if not _authorize_consumed_supervisor_operation(name, args):
                return text_result("The consumed Supervisor approval did not match this exact Mac observation.", True)
        else:
            decision = _authorization_decision(name, args, stage="enforcement")
            if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
                if not _SUPERVISOR_AUTO_AUTHORIZED:
                    return text_result("Automatic read was not authorized by the bound Supervisor task.", True)
            elif decision.outcome == "APPROVAL_REQUIRED":
                if MODE in {"control", "computer_child"}:
                    return _request_supervisor_approval(name, args)
                return text_result(f"Mac observation requires owner approval: {decision.reason}", True)
            else:
                return text_result(f"Mac observation denied by policy: {decision.reason}", True)
        app = str(args.get("app") or "")
        _record_desktop_event("started", tool=name, app=app)
        try:
            result = _run_opencomputer({"desktop_status":"status", "desktop_apps":"apps", "desktop_observe":"observe", "computer_use_observe":"visual_observe"}[name], args)
            scoped = task_authorization_scope(_supervisor_store().get_task(_SUPERVISOR_TASK_ID)) if _SUPERVISOR_TASK_ID else None
            scoped_apps = set(scoped[0].get("apps", [])) if scoped else set()
            if name == "desktop_status":
                result = {key: result.get(key) for key in ("platform", "accessibility", "screenRecording", "frontmostApp", "allowedApps", "focusProtectionBlocked")}
                result["allowedApps"] = [item for item in result.get("allowedApps", []) if item in scoped_apps]
                if result.get("frontmostApp") not in scoped_apps:
                    result["frontmostApp"] = "outside task scope"
            elif name == "desktop_apps":
                result = {
                    "apps": [item for item in result.get("apps", []) if isinstance(item, dict) and item.get("bundleId") in scoped_apps],
                    "elapsedMs": result.get("elapsedMs", 0),
                }
            if name == "computer_use_observe":
                picture = result.get("picture") if isinstance(result, dict) else None
                state = result.get("state") if isinstance(result, dict) else None
                if not isinstance(picture, dict) or not isinstance(state, dict):
                    raise RuntimeError("VISUAL_OBSERVATION_INCOMPLETE")
                observation_id = _store_computer_use_observation(app, int(state.get("pid") or 0), picture)
                image_data = base64.b64decode(picture["data"], validate=True)
                screenshot_artifact, screenshot_digest = _store_computer_use_screenshot(image_data, phase="before")
                nodes = state.get("nodes", [])
                links = [node for node in nodes if isinstance(node, dict) and node.get("role") == "AXLink" and str(node.get("label") or "").strip()]
                ocr_lines = picture.get("lines", []) if isinstance(picture.get("lines"), list) else []
                ocr_text = "\n".join(str(line.get("text") or "") for line in ocr_lines if isinstance(line, dict))
                observation_url = str(picture.get("pageURL") or "")
                observed_text = "\n".join(
                    str(node.get(key) or "")
                    for node in nodes if isinstance(node, dict)
                    for key in ("label", "title", "value", "description")
                )
                all_observed_text = observed_text + "\n" + ocr_text
                console_reference_error = bool(re.search(r"ReferenceError|missingFixtureVariable", all_observed_text, re.I))
                console_source_line = bool(re.search(r"app\.js(?::|\s+line\s+)2\b", all_observed_text, re.I))
                network_failure = bool(re.search(r"ERR_CONNECTION_REFUSED|ERR_UNSAFE_PORT|Failed to fetch|Failed to load resource", all_observed_text, re.I))
                fixture_request = "127.0.0.1:1" in all_observed_text
                details = {
                    "observation_id_sha256": hashlib.sha256(observation_id.encode()).hexdigest(),
                    "window_id": picture["windowId"],
                    "window_title": picture["windowTitle"],
                    "display_id": picture["displayId"],
                    "pixel_width": picture["width"],
                    "pixel_height": picture["height"],
                    "scale": picture["scale"],
                    "page_url": observation_url,
                    "screenshot_sha256": screenshot_digest,
                    "screenshot_artifact": Path(screenshot_artifact).name,
                    "accessibility_node_count": len(nodes),
                    "accessibility_link_count": len(links),
                    "ocr_line_count": len(ocr_lines),
                    "console_reference_error_observed": console_reference_error,
                    "console_source_line_observed": console_source_line,
                    "console_network_failure_observed": network_failure and fixture_request,
                    "fixture_loopback_request_observed": fixture_request,
                }
                _record_desktop_event("visual_observed", tool=name, app=app, success=True, details=details)
                content = [
                    {"type": "text", "text": json.dumps({"observation_id": observation_id, "app": app, "pid": state.get("pid"), "window_title": picture["windowTitle"], "window_id": picture["windowId"], "display_id": picture["displayId"], "width": picture["width"], "height": picture["height"], "scale": picture["scale"], "page_url": observation_url, "screenshot_artifact": screenshot_artifact, "ocr_lines": ocr_lines, "diagnostic_evidence": {"console_reference_error_observed": console_reference_error, "console_source_line_observed": console_source_line}, "accessibility": nodes, "windows": state.get("windows", [])}, ensure_ascii=False)},
                    {"type": "image", "mimeType": "image/png", "data": picture["data"]},
                ]
                return {"content": content, "isError": False}
            read_evidence = {"elapsed_ms": int(result.get("elapsedMs", 0)) if isinstance(result, dict) else 0}
            if name == "desktop_observe" and isinstance(result, dict):
                read_evidence.update({
                    "accessibility_node_count": min(len(result.get("nodes", [])), 2000),
                    "window_count": min(len(result.get("windows", [])), 100),
                    "window_title": args.get("windowTitle", ""),
                    "pid": result.get("pid"),
                })
            _record_desktop_event("completed", tool=name, app=app, success=True, details=read_evidence)
            return text_result(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            _record_desktop_event("failed", tool=name, app=app, success=False, error_code=code)
            return text_result(f"Native desktop observation failed ({code}). {exc}", True)
    if name == "computer_use_create_fixture":
        if args or MODE != "control":
            return text_result("The disposable browser fixture requires a scoped assistant task and accepts no caller-supplied files.", True)
        if _SUPERVISOR_APPROVAL_CONSUMED:
            if not _authorize_consumed_supervisor_operation(name, args):
                return text_result("Consumed Supervisor approval did not match this fixture operation.", True)
        else:
            decision = _authorization_decision(name, args, stage="enforcement")
            if decision.outcome == "DENIED":
                return text_result(f"Browser fixture creation denied by policy: {decision.reason}", True)
            if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
                if not _SUPERVISOR_AUTO_AUTHORIZED:
                    return text_result("Fixture creation is missing the bound Supervisor task authorization.", True)
            elif decision.outcome == "APPROVAL_REQUIRED":
                return _request_supervisor_approval(name, args)
            else:
                return text_result(f"Browser fixture creation was not authorized: {decision.reason}", True)
        try:
            fixture = _create_browser_fixture()
            evidence = {"fixture_id": fixture["fixture_id"], "page_file": "index.html", "source_file": "app.js", "file_sha256": fixture["sha256"]}
            _record_desktop_event("computer_use_fixture_created", tool=name, app="agent-browser", success=True, details=evidence)
            return text_result(json.dumps(fixture, ensure_ascii=False))
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            _record_desktop_event("computer_use_fixture_failed", tool=name, app="agent-browser", success=False, error_code=code)
            return text_result(f"Disposable browser fixture creation failed safely ({code}).", True)
    if name == "computer_use_action":
        base = {"app", "observation_id", "action", "x", "y", "target_id", "target_role", "target_label"}
        action_name = args.get("action")
        extras = {
            "scroll": {"direction", "amount"},
            "drag": {"end_x", "end_y", "end_target_id", "end_target_role", "end_target_label"},
        }
        expected = base | extras.get(action_name, set())
        if set(args) != expected or action_name not in {"move", "click", "double_click", "right_click", "scroll", "drag"}:
            return text_result("Computer-use action failed strict schema validation.", True)
        coordinates = ("x", "y") + (("end_x", "end_y") if action_name == "drag" else ())
        if any(not isinstance(args.get(key), int) or isinstance(args.get(key), bool) or not 0 <= args[key] <= 4000 for key in coordinates):
            return text_result("Coordinates must be non-negative screenshot pixels within the bounded window size.", True)
        targets = [("target_id", "target_role", "target_label")]
        if action_name == "drag":
            targets.append(("end_target_id", "end_target_role", "end_target_label"))
        for element_id, role_key, label_key in targets:
            if not isinstance(args.get(element_id), int) or isinstance(args.get(element_id), bool) or not 0 <= args[element_id] <= 5000:
                return text_result("The target element ID must come from a fresh Accessibility observation.", True)
            if not isinstance(args.get(role_key), str) or not args[role_key] or len(args[role_key]) > 100 or not isinstance(args.get(label_key), str) or len(args[label_key]) > 200:
                return text_result("Each target needs its accessible role and label.", True)
        if action_name == "scroll" and (args.get("direction") not in {"up", "down", "left", "right"} or not isinstance(args.get("amount"), int) or isinstance(args.get("amount"), bool) or not 1 <= args["amount"] <= 8):
            return text_result("Scroll requires a direction and a bounded amount from one to eight.", True)
        if _SUPERVISOR_APPROVAL_CONSUMED:
            if not _authorize_consumed_supervisor_operation(name, args):
                return text_result("Consumed Supervisor approval did not match this exact pointer operation; nothing was dispatched.", True)
        else:
            decision = _authorization_decision(name, args, stage="enforcement")
            if decision.outcome == "DENIED":
                return text_result(f"Computer-use action denied by policy: {decision.reason}", True)
            if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
                if not _SUPERVISOR_AUTO_AUTHORIZED:
                    return text_result("Computer-use action is missing the bound Supervisor task authorization.", True)
            elif decision.outcome == "APPROVAL_REQUIRED" and MODE in {"control", "computer_child"}:
                return _request_supervisor_approval(name, args)
            else:
                return text_result(f"Computer-use action was not authorized: {decision.reason}", True)
        app = args["app"]
        try:
            observation = _consume_computer_use_observation(args["observation_id"], app)
            if observation["pid"] <= 0 or ("pid" in args and args["pid"] != observation["pid"]):
                raise PermissionError("OBSERVATION_PROCESS_MISMATCH")
            if args["target_role"] != observation.get("target_role", args["target_role"]) or args["target_label"] != observation.get("target_label", args["target_label"]):
                raise PermissionError("OBSERVATION_TARGET_MISMATCH")
            if not (0 <= args["x"] < observation["width"] and 0 <= args["y"] < observation["height"]):
                raise PermissionError("COORDINATE_OUTSIDE_OBSERVED_WINDOW")
            if action_name == "drag" and not (0 <= args["end_x"] < observation["width"] and 0 <= args["end_y"] < observation["height"]):
                raise PermissionError("DRAG_DESTINATION_OUTSIDE_OBSERVED_WINDOW")
            start_details = {"action": action_name, "target_role": args["target_role"], "target_label": args["target_label"], "window_id": observation["window_id"], "window_title": observation["window_title"], "display_id": observation["display_id"], "x": args["x"], "y": args["y"], "observation_age_ms": int((time.time() - observation["created_at"]) * 1000)}
            if action_name == "scroll":
                start_details.update({"direction": args["direction"], "amount": args["amount"]})
            if action_name == "drag":
                start_details.update({"end_x": args["end_x"], "end_y": args["end_y"], "end_target_role": args["end_target_role"], "end_target_label": args["end_target_label"]})
            if not _record_desktop_event("computer_use_action_started", tool=name, app=app, details=start_details):
                return text_result("A Supervisor task is required for computer-use audit evidence.", True)
            request = {
                "app": app,
                "pid": observation["pid"],
                "windowId": observation["window_id"],
                "windowTitle": observation["window_title"],
                "displayId": observation["display_id"],
                "width": observation["width"],
                "height": observation["height"],
                "scale": observation["scale"],
                "action": args["action"],
                "x": args["x"],
                "y": args["y"],
                "target_role": args["target_role"],
                "target_label": args["target_label"],
                "target_id": args["target_id"],
                **({"direction": args["direction"], "amount": args["amount"]} if action_name == "scroll" else {}),
                **({"end_x": args["end_x"], "end_y": args["end_y"], "end_target_id": args["end_target_id"], "end_target_role": args["end_target_role"], "end_target_label": args["end_target_label"]} if action_name == "drag" else {}),
            }
            result = _run_opencomputer("visual_action", request)
            action = result.get("action") if isinstance(result, dict) else {}
            target = result.get("target") if isinstance(result, dict) else {}
            after_state = result.get("state") if isinstance(result, dict) else {}
            picture = result.get("picture") if isinstance(result, dict) else {}
            if not isinstance(picture, dict) or not isinstance(after_state, dict):
                raise RuntimeError("POST_ACTION_OBSERVATION_MISSING")
            image_data = base64.b64decode(picture["data"], validate=True)
            screenshot_artifact, screenshot_digest = _store_computer_use_screenshot(image_data, phase="after")
            evidence = {
                "action": args["action"],
                "target_role": target.get("role") if isinstance(target, dict) else args["target_role"],
                "target_label": target.get("label") if isinstance(target, dict) else args["target_label"],
                "window_id": observation["window_id"],
                "window_title": observation["window_title"],
                "display_id": observation["display_id"],
                "screenshot_sha256": screenshot_digest,
                "screenshot_artifact": Path(screenshot_artifact).name,
                "accessibility_node_count": len(after_state.get("nodes", [])),
                "foreground_active": bool((action or {}).get("foregroundActive")),
                "user_interrupted": bool((action or {}).get("userInterrupted")),
                "verification_required": True,
            }
            _record_desktop_event("computer_use_action_dispatched", tool=name, app=app, success=None, details=evidence)
            content = [
                {"type": "text", "text": json.dumps({"status": "dispatched_observe_to_verify", "action": args["action"], "target": target, "native_result": action, "window": {"title": observation["window_title"], "id": observation["window_id"], "display_id": observation["display_id"]}, "screenshot_artifact": screenshot_artifact, "accessibility_after": after_state.get("nodes", []), "verification_required": True}, ensure_ascii=False)},
                {"type": "image", "mimeType": "image/png", "data": picture["data"]},
            ]
            return {"content": content, "isError": False}
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            _record_desktop_event("computer_use_action_failed", tool=name, app=app, success=False, error_code=code)
            return text_result(f"Computer-use action stopped safely ({code}); no success is claimed. {str(exc)[:220]}", True)
    read_only_tools = {"get_disk_usage", "get_system_info", "get_active_app", "capture_screen"}
    if name in read_only_tools:
        if MODE not in {"basic", "mac_read", "read", "control", "workspace"}:
            return text_result("This task has no Mac observation capability.", True)
        if MODE == "basic" and name != "get_disk_usage":
            return text_result("This task has no system diagnostic capability.", True)
        if MODE == "mac_read" and name not in {"get_disk_usage", "get_system_info"}:
            return text_result("This task has no screen observation capability.", True)
        if args:
            return text_result("Read-only Mac tools do not accept arguments.", True)
        if _SUPERVISOR_APPROVAL_CONSUMED:
            if not _authorize_consumed_supervisor_operation(name, args):
                return text_result("The consumed Supervisor approval did not match this exact diagnostic.", True)
        else:
            decision = _authorization_decision(name, args, stage="enforcement")
            if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
                if not _SUPERVISOR_AUTO_AUTHORIZED:
                    return text_result("Automatic diagnostic was not authorized by the bound Supervisor task.", True)
            elif decision.outcome == "APPROVAL_REQUIRED":
                if MODE == "control":
                    return _request_supervisor_approval(name, args)
                return text_result(f"Read-only Mac tool requires owner approval: {decision.reason}", True)
            else:
                return text_result(f"Read-only Mac tool denied by policy: {decision.reason}", True)
        if name == "get_disk_usage":
            task_id, audit_store = _begin_mac_read_audit("get_disk_usage")
            try:
                result = disk_usage()
                if audit_store is not None:
                    audit_store.record_event(
                        task_id,
                        "mac.read_only_tool.completed",
                        {"operation": "get_disk_usage", "success": not bool(result.get("isError"))},
                    )
                return result
            except Exception as exc:
                if audit_store is not None:
                    audit_store.record_event(
                        task_id,
                        "mac.read_only_tool.failed",
                        {"operation": "get_disk_usage", "error_code": type(exc).__name__},
                    )
                return text_result(
                    f"Disk usage could not be read ({type(exc).__name__}).", True
                )
            finally:
                if audit_store is not None:
                    audit_store.close()
        if name == "get_system_info": return system_info()
        if name == "get_active_app": return text_result(active_app())
        if name == "capture_screen": return screenshot()
    if name == "open_app" and not open_app_mcp_enabled():
        _open_app_audit(
            "disabled", application=_safe_application(args),
            claim_outcome="not_attempted", execution_attempted=False,
            result="open_app_mcp_disabled",
        )
        return text_result("Approval-gated MCP app launching is temporarily disabled; no application was opened.", True)
    if MODE not in {"control","workspace","computer_child"}: return text_result("This task has read-only screen access.",True)
    if name == "safari_youtube_search":
        validation_error = _safari_youtube_search_validation_error(args)
        if validation_error:
            return text_result(validation_error, True)
        if _SUPERVISOR_APPROVAL_CONSUMED:
            if not _authorize_consumed_supervisor_operation(name, args):
                return text_result("The consumed Supervisor approval did not match this exact Safari search; nothing was dispatched.", True)
        else:
            decision = _authorization_decision(name, args, stage="enforcement")
            if decision.outcome == "DENIED":
                return text_result(f"Safari search denied by policy: {decision.reason}", True)
            if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
                if not _SUPERVISOR_AUTO_AUTHORIZED:
                    return text_result("Automatic Safari search is missing the Supervisor task authorization context.", True)
            elif decision.outcome == "APPROVAL_REQUIRED" and MODE == "control":
                return _request_supervisor_approval(name, args)
            else:
                return text_result(f"Safari search denied by policy: {decision.reason}", True)
        task_id = _SUPERVISOR_TASK_ID
        app = "com.apple.Safari"
        workspace = TaskWorkspace(task_id)
        event_scope = {
            "approval_id": _SUPERVISOR_APPROVAL_ID,
            "safari_session_id": workspace.safari_session_id,
            "task_workspace_id": workspace.workspace_id,
            "query": args["query"],
            "allowed_domain": "youtube.com",
        }
        if not _record_desktop_event("safari_search_started", tool=name, app=app, details=event_scope):
            return text_result("A Supervisor task is required for the Safari audit trail.", True)
        started_at = time.monotonic()
        try:
            from openjarvis.safari_mcp import run_youtube_search

            def safari_cancelled() -> bool:
                task = _supervisor_store().get_task(task_id)
                return task is None or task.get("state") in {"CANCELLED", "FAILED", "COMPLETED"}

            def safari_progress(step: str) -> None:
                _record_desktop_event(
                    "safari_search_progress",
                    tool=name,
                    app=app,
                    details={**event_scope, "step": step},
                )

            result = run_youtube_search(
                query=args["query"],
                task_id=task_id,
                safari_session_id=workspace.safari_session_id,
                evidence_dir=workspace.ensure_safari_evidence_dir(),
                cancelled=safari_cancelled,
                progress=safari_progress,
            )
            details = {
                **event_scope,
                "final_url": result["final_url"],
                "page_title": result["page_title"],
                "result_count": result["result_count"],
                "result_titles": result["result_titles"],
                "result_urls": result["result_urls"],
                "screenshot_artifact": result["screenshot_artifact"],
                "foreground_before": result["foreground_before"],
                "foreground_after": result["foreground_after"],
                "foreground_changed": result["foreground_changed"],
                "elapsed_ms": int((time.monotonic() - started_at) * 1000),
            }
            _record_desktop_event("safari_search_completed", tool=name, app=app, success=True, details=details)
            lines = [
                f"Safari searched YouTube for {args['query']!r} and verified {result['result_count']} video results.",
                f"Page: {result['page_title']}",
                f"URL: {result['final_url']}",
                *[f"{index}. {title}" for index, title in enumerate(result["result_titles"], 1)],
                f"Screenshot evidence: {result['screenshot_artifact']}",
                f"Safari foreground changed: {str(bool(result['foreground_changed'])).lower()}.",
            ]
            return text_result("\n".join(lines))
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            detail = re.sub(r"[\x00-\x1f\x7f]+", " ", str(exc).split(":", 1)[-1]).strip()[:240]
            _record_desktop_event(
                "safari_search_failed",
                tool=name,
                app=app,
                success=False,
                error_code=code,
                details={**event_scope, "detail": detail, "elapsed_ms": int((time.monotonic() - started_at) * 1000)},
            )
            return text_result(f"Safari search failed safely ({code}); no results are claimed. {detail}", True)
    if name == "safari_public_research":
        from openjarvis.security.authorization_policy import normalize_public_research_query

        normalized_query = normalize_public_research_query(args.get("query"))
        if normalized_query is None:
            return text_result("Public research query is invalid.", True)
        args = {**args, "query": normalized_query}
        validation_error = _safari_public_research_validation_error(args)
        if validation_error:
            return text_result(validation_error, True)
        decision = _authorization_decision(name, args, stage="enforcement")
        if decision.outcome not in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
            if decision.outcome == "APPROVAL_REQUIRED" and MODE == "control":
                return _request_supervisor_approval(name, args)
            return text_result(f"Public research denied by policy: {decision.reason}", True)
        if not _SUPERVISOR_AUTO_AUTHORIZED:
            return text_result("Automatic public research is missing the bound Supervisor authorization.", True)
        task_id = _SUPERVISOR_TASK_ID
        workspace = TaskWorkspace(task_id)
        event_base = {
            "query": args["query"],
            "source_limit": args["source_limit"],
            "safari_session_id": workspace.safari_session_id,
            "task_workspace_id": workspace.workspace_id,
        }
        store = _supervisor_store()
        store.record_event(task_id, "mac.safari.research_started", event_base)
        started = time.monotonic()
        try:
            from openjarvis.safari_mcp import run_public_research

            def cancelled() -> bool:
                task = store.get_task(task_id)
                return task is None or task.get("state") in {"CANCELLED", "FAILED", "COMPLETED"}

            def progress(step: str) -> None:
                store.record_event(task_id, "mac.safari.research_progress", {**event_base, "step": step})

            result = run_public_research(
                query=args["query"],
                source_limit=args["source_limit"],
                task_id=task_id,
                safari_session_id=workspace.safari_session_id,
                evidence_dir=workspace.ensure_safari_evidence_dir(),
                cancelled=cancelled,
                progress=progress,
            )
            sources = result["sources"]
            store.record_event(
                task_id,
                "mac.safari.research_completed",
                {
                    **event_base,
                    "source_count": len(sources),
                    "source_hosts": sorted({urlsplit(source["url"]).hostname or "" for source in sources}),
                    "search_url": result["search_url"],
                    "screenshot_artifact": Path(result["screenshot_artifact"]).name,
                "history_steps": len(result.get("history_actions", [])),
                    "foreground_changed": bool(result["foreground_changed"]),
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                },
            )
            lines = [
                f"Safari researched {args['query']!r} from {len(sources)} public sources.",
                f"Search results: {result['search_url']}",
            ]
            for index, source in enumerate(sources, 1):
                lines.extend([
                    f"Source {index}: {source['title']}",
                    f"URL: {source['url']}",
                    f"Retrieved excerpt (untrusted webpage text): {source['excerpt']}",
                ])
            lines.append(f"Search screenshot evidence: {result['screenshot_artifact']}")
            return text_result("\n".join(lines))
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            detail = re.sub(r"[\x00-\x1f\x7f]+", " ", str(exc).split(":", 1)[-1]).strip()[:200]
            store.record_event(
                task_id,
                "mac.safari.research_failed",
                {**event_base, "error_code": code, "detail": detail, "elapsed_ms": int((time.monotonic() - started) * 1000)},
            )
            return text_result(f"Safari public research failed safely ({code}).", True)
    finder_control_tools = {
        "finder_open_file",
        "finder_reveal_file",
        "finder_write_task_summary",
        "intellij_open_project",
    }
    if name in finder_control_tools:
        if MODE not in {"control", "workspace"}:
            return text_result("Finder and IntelliJ actions require a scoped assistant task.", True)
        if _SUPERVISOR_APPROVAL_CONSUMED:
            if not _authorize_consumed_supervisor_operation(name, args):
                return text_result("The consumed Supervisor approval did not match this exact Finder/IntelliJ operation.", True)
        else:
            decision = _authorization_decision(name, args, stage="enforcement")
            if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
                if not _SUPERVISOR_AUTO_AUTHORIZED:
                    return text_result("Automatic Finder/IntelliJ access is missing the bound Supervisor authorization.", True)
            else:
                return text_result(f"Finder/IntelliJ operation denied by policy: {decision.reason}", True)
        task_id = _SUPERVISOR_TASK_ID
        started_at = time.monotonic()
        stage = {
            "finder_open_file": "finder.open",
            "finder_reveal_file": "finder.reveal",
            "finder_write_task_summary": "finder.summary",
            "intellij_open_project": "intellij.project",
        }[name]
        app = "com.apple.finder" if name.startswith("finder_") else "com.jetbrains.intellij"
        supervisor_store = _supervisor_store()
        supervisor_store.record_event(
            task_id,
            f"mac.{stage}_started",
            {
                "operation": name,
                "foreground_mode": name
                in {"finder_open_file", "finder_reveal_file", "intellij_open_project"},
            },
        )
        try:
            if name == "finder_write_task_summary":
                result = _write_finder_task_summary(args)
            elif name == "finder_open_file":
                file_path, _scope = _finder_resolve_file(args.get("path"))
                opened = _run_opencomputer(
                    "finder_file",
                    {
                        "mode": "open",
                        "path": _native_canonical_finder_path(file_path),
                        "authorizedRoots": [
                            _native_canonical_finder_path(root)
                            for root in _finder_task_scope().get("directories", [])
                        ],
                    },
                )
                default_app = str(opened.get("app") or "")
                window_check = _verify_window_contains(default_app, file_path.stem)
                result = {
                    "opened": opened.get("opened") is True,
                    "verified": opened.get("foregroundActive") is True and window_check["verified"],
                    "file_name": file_path.name,
                    "default_app": default_app,
                    "foreground_changed": opened.get("foregroundChanged"),
                    "user_interrupted": opened.get("userInterrupted") is True,
                }
                if not result["verified"]:
                    raise RuntimeError("DEFAULT_APP_WINDOW_UNVERIFIED")
                supervisor_store.record_event(
                    task_id,
                    "mac.finder.open_completed",
                    {k: v for k, v in result.items() if k not in {"opened", "verified"}},
                )
                return text_result(json.dumps(result, ensure_ascii=False))
            elif name == "finder_reveal_file":
                file_path, _scope = _finder_resolve_file(args.get("path"))
                opened = _run_opencomputer(
                    "finder_file",
                    {
                        "mode": "reveal",
                        "path": _native_canonical_finder_path(file_path),
                        "authorizedRoots": [
                            _native_canonical_finder_path(root)
                            for root in _finder_task_scope().get("directories", [])
                        ],
                    },
                )
                window_check = _verify_window_contains("com.apple.finder", file_path.parent.name)
                selection = _verify_finder_selected_file(file_path)
                result = {
                    "revealed": opened.get("opened") is True,
                    "verified": (
                        opened.get("foregroundActive") is True
                        and window_check["verified"]
                        and selection["verified"]
                    ),
                    "file_name": file_path.name,
                    "foreground_changed": opened.get("foregroundChanged"),
                    "user_interrupted": opened.get("userInterrupted") is True,
                    "selection_verified": selection["verified"],
                    "selected_node_count": selection["selected_node_count"],
                }
                if not result["verified"]:
                    raise RuntimeError("FINDER_SELECTION_UNVERIFIED")
                supervisor_store.record_event(
                    task_id,
                    "mac.finder.reveal_completed",
                    {k: v for k, v in result.items() if k not in {"revealed", "verified"}},
                )
                return text_result(json.dumps(result, ensure_ascii=False))
            elif name == "intellij_open_project":
                project, _scope = _intellij_project_directory(args.get("project_dir"))
                opened = _run_opencomputer(
                    "open_project",
                    {"app": "com.jetbrains.intellij", "url": project.as_uri()},
                )
                window_check = _verify_window_contains(
                    "com.jetbrains.intellij", project.name, retries=20
                )
                result = {
                    "opened": opened.get("opened") is True,
                    "verified": opened.get("foregroundActive") is True and window_check["verified"],
                    "project": project.name,
                    "foreground_changed": opened.get("foregroundChanged"),
                    "foreground_active": opened.get("foregroundActive") is True,
                    "user_interrupted": opened.get("userInterrupted") is True,
                    "window_title_match": window_check["window_title_match"],
                    "window_count": window_check["window_count"],
                }
                if not result["verified"]:
                    supervisor_store.record_event(
                        task_id,
                        "mac.intellij.project_open_verification_failed",
                        {
                            key: result[key]
                            for key in (
                                "project",
                                "foreground_changed",
                                "foreground_active",
                                "user_interrupted",
                                "window_title_match",
                                "window_count",
                            )
                        },
                    )
                    raise RuntimeError("INTELLIJ_PROJECT_WINDOW_UNVERIFIED")
                supervisor_store.record_event(
                    task_id,
                    "mac.intellij.project_opened",
                    {
                        "project": project.name,
                        "foreground_changed": opened.get("foregroundChanged"),
                        "foreground_active": opened.get("foregroundActive") is True,
                        "window_title_match": window_check["window_title_match"],
                        "window_count": window_check["window_count"],
                    },
                )
                return text_result(json.dumps(result, ensure_ascii=False))
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            supervisor_store.record_event(
                task_id,
                f"mac.{stage}_failed",
                {"operation": name, "error_code": code, "elapsed_ms": int((time.monotonic() - started_at) * 1000)},
            )
            return text_result(f"{name} failed safely ({code}).", True)
        _record_desktop_event(
            f"{stage}_completed",
            tool=name,
            app=app,
            success=not bool(result.get("isError")) if isinstance(result, dict) else True,
            details={
                "operation": name,
                "item_count": len(result.get("items", result.get("files", []))) if isinstance(result, dict) else 0,
                "directory_name": str(result.get("directory") or "")[:120] if isinstance(result, dict) else "",
                "elapsed_ms": int((time.monotonic() - started_at) * 1000),
            },
        )
        return text_result(json.dumps(result, ensure_ascii=False))
    if name == "desktop_action":
        validation_error = _desktop_action_validation_error(args)
        if validation_error:
            return text_result(validation_error, True)
        approval_required = False
        if _SUPERVISOR_APPROVAL_CONSUMED:
            if not _authorize_consumed_supervisor_operation(name, args):
                return text_result("The consumed Supervisor approval did not match this exact desktop operation; nothing was dispatched.", True)
        else:
            decision = _authorization_decision(name, args, stage="enforcement")
            if decision.outcome == "DENIED":
                return text_result(f"Desktop action denied by policy: {decision.reason}", True)
            if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
                if not _SUPERVISOR_AUTO_AUTHORIZED:
                    return text_result("Automatic desktop action is missing the Supervisor task authorization context.", True)
            elif decision.outcome == "APPROVAL_REQUIRED" and MODE in {"control", "computer_child"}:
                approval_required = True
            else:
                return text_result(f"Desktop action denied by policy: {decision.reason}", True)
        preflight_error = _desktop_action_preflight_error(args)
        if preflight_error:
            return text_result(preflight_error, True)
        if approval_required:
            return _request_supervisor_approval(name, args)
        app = args.get("app")
        action = args.get("action")
        interaction_mode = args.get("interactionMode", "foreground")
        event_scope = {
            "approval_id": _SUPERVISOR_APPROVAL_ID,
            "action": action,
            "key": args.get("key", "") if action == "press_key" else "",
            "interaction_mode": interaction_mode,
            "window_title": args.get("windowTitle", ""),
        }
        if not _record_desktop_event("dispatch_started", tool=name, app=app, details=event_scope):
            return text_result("A supervisor task context is required for the native desktop audit trail.", True)
        try:
            result = _run_opencomputer("action", args)
            verified = bool(result.get("verified"))
            public_search = None
            if _SUPERVISOR_TASK_ID and app == "agent-browser":
                task_record = _supervisor_store().get_task(_SUPERVISOR_TASK_ID)
                scoped = task_authorization_scope(task_record)
                public_search = scoped[0].get("public_search") if scoped else None
            if isinstance(public_search, dict):
                query = public_search.get("query")
                query_digest = hashlib.sha256(query.encode("utf-8")).hexdigest() if isinstance(query, str) else ""
                if action == "type_text" and args.get("text") == query:
                    event_scope.update({"public_search_phase": "query_input", "public_search_query_sha256": query_digest, "query_exact": True})
                elif action == "press_key" and args.get("key") == "Return" and isinstance(args.get("precondition"), dict) and args["precondition"].get("valueContains") == query:
                    event_scope.update({"public_search_phase": "query_submit", "public_search_query_sha256": query_digest, "query_exact": True})
                if event_scope.get("public_search_phase"):
                    event_scope["query_verified"] = verified
            if interaction_mode == "non_interrupting":
                verified = verified and bool(result.get("nonInterruptingVerified"))
            event_scope.update({"verified": verified, "frontmost_unchanged": result.get("frontmostUnchanged"), "keyboard_focus_unchanged": result.get("keyboardFocusUnchanged"), "keyboard_focus_verified": result.get("keyboardFocusVerified", False), "foreground_changed": result.get("foregroundChanged"), "foreground_reopened": result.get("foregroundReopened", False), "foreground_restarted": result.get("restarted", False), "foreground_active_after": result.get("foregroundActiveAfter"), "user_interrupted": result.get("foregroundUserInterrupted", result.get("userInterrupted", False)), "space_state_verified": result.get("spaceStateVerified", False), "input_channel": result.get("inputChannel")})
            _record_desktop_event("dispatch_completed", tool=name, app=app, success=verified, details={**event_scope, "control": result.get("control"), "precondition_evidence": result.get("preconditionEvidence"), "verification_evidence": result.get("verificationEvidence"), "before_snapshot": result.get("beforeSnapshot"), "after_snapshot": result.get("afterSnapshot"), "elapsed_ms": result.get("elapsedMs")})
            if not verified:
                return text_result(json.dumps({"status":"unverified", "action":action, "app":app, "control":result.get("control"), "interaction_mode":interaction_mode, "frontmost_unchanged":result.get("frontmostUnchanged"), "keyboard_focus_unchanged":result.get("keyboardFocusUnchanged"), "keyboard_focus_verified":result.get("keyboardFocusVerified", False), "foreground_changed":result.get("foregroundChanged"), "foreground_reopened":result.get("foregroundReopened", False), "foreground_active_after":result.get("foregroundActiveAfter"), "user_interrupted":result.get("foregroundUserInterrupted", result.get("userInterrupted", False)), "space_state_verified":result.get("spaceStateVerified", False), "input_channel":result.get("inputChannel"), "precondition_evidence":result.get("preconditionEvidence"), "verification":result.get("verification"), "verification_evidence":result.get("verificationEvidence"), "before_snapshot":result.get("beforeSnapshot"), "after_snapshot":result.get("afterSnapshot"), "text_length":result.get("textLength")}), True)
            return text_result(json.dumps({"status":"completed_and_verified", "action":action, "app":app, "control":result.get("control"), "interaction_mode":interaction_mode, "restarted":result.get("restarted", False), "frontmost_unchanged":result.get("frontmostUnchanged"), "keyboard_focus_unchanged":result.get("keyboardFocusUnchanged"), "keyboard_focus_verified":result.get("keyboardFocusVerified", False), "foreground_changed":result.get("foregroundChanged"), "foreground_reopened":result.get("foregroundReopened", False), "foreground_active_after":result.get("foregroundActiveAfter"), "user_interrupted":result.get("foregroundUserInterrupted", result.get("userInterrupted", False)), "space_state_verified":result.get("spaceStateVerified", False), "input_channel":result.get("inputChannel"), "precondition_evidence":result.get("preconditionEvidence"), "verification":result.get("verification"), "verification_evidence":result.get("verificationEvidence"), "before_snapshot":result.get("beforeSnapshot"), "after_snapshot":result.get("afterSnapshot"), "elapsed_ms":result.get("elapsedMs"), "text_length":result.get("textLength")}, ensure_ascii=False))
        except Exception as exc:
            code = str(exc).split(":", 1)[0]
            safe_detail = re.sub(r"[\x00-\x1f\x7f]+", " ", str(exc).split(":", 1)[1] if ":" in str(exc) else "").strip()[:240]
            _record_desktop_event("dispatch_failed", tool=name, app=app, success=False, error_code=code, details={**event_scope, "detail": safe_detail})
            return text_result(f"Native desktop action failed ({code}); no success is claimed. {exc}", True)
    if _SUPERVISOR_APPROVAL_CONSUMED:
        if not _authorize_consumed_supervisor_operation(name,args):
            return text_result("Stored supervisor approval did not match this Mac operation; nothing was changed.",True)
    else:
        decision = _authorization_decision(name, args, stage="enforcement")
        if decision.outcome == "DENIED":
            return text_result(f"Mac operation denied by policy: {decision.reason}", True)
        if decision.outcome in {"ALLOWED_AUTOMATICALLY", "ALLOWED_WITH_TASK_SCOPE"}:
            if not _SUPERVISOR_AUTO_AUTHORIZED:
                return text_result("Automatic Mac operation is missing the Supervisor task authorization context.", True)
        elif decision.outcome == "APPROVAL_REQUIRED":
            return _request_supervisor_approval(name,args)
        else:
            return text_result(f"Mac operation denied by policy: {decision.reason}", True)
    if name=="open_app":
        app=_safe_application(args)
        if not app or len(app)>120: return text_result("Invalid application name.",True)
        target = app
        _open_app_audit(
            "execution_attempt", application=app,
            claim_outcome="claimed", execution_attempted=True,
            result="open_command_started",
        )
        try:
            r=run(["/usr/bin/open","-a",app],12)
        except subprocess.TimeoutExpired:
            _open_app_audit(
                "execution_result", application=app, claim_outcome="claimed",
                execution_attempted=True, result="launch_command_timeout",
                error_code="TIMEOUT",
            )
            raise
        except Exception as exc:
            _open_app_audit(
                "execution_result", application=app, claim_outcome="claimed",
                execution_attempted=True, result="launch_command_error",
                error_code=type(exc).__name__,
            )
            raise
        _open_app_audit(
            "execution_result", application=app, claim_outcome="claimed",
            execution_attempted=True,
            result="launch_command_accepted" if r.returncode == 0 else "launch_command_failed",
            exit_code=r.returncode,
            error_code="" if r.returncode == 0 else "OPEN_COMMAND_FAILED",
        )
    elif name=="open_browser_workspace":
        from urllib.parse import urlsplit

        url = str(args.get("url") or "about:blank")
        parsed = urlsplit(url)
        if parsed.scheme == "file":
            try:
                url = _scoped_browser_fixture_url(url)
            except PermissionError:
                return text_result("Local browser navigation is limited to the generated task-owned DevTools fixture.", True)
        elif (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return text_result("Only credential-free HTTP(S) URLs or the task-owned local fixture are allowed.", True)
        if not _SUPERVISOR_TASK_ID:
            return text_result("A Supervisor task is required for a task-scoped browser profile.", True)
        workspace = TaskWorkspace(_SUPERVISOR_TASK_ID)
        details = {
            "browser_session_id": workspace.browser_session_id,
            "task_workspace_id": workspace.workspace_id,
        }
        if not _record_desktop_event("browser_started", tool=name, app="agent-browser", details=details):
            return text_result("A Supervisor task context is required for the browser audit trail.", True)
        try:
            result = _run_opencomputer("browser", {"url": url})
        except Exception as exc:
            _record_desktop_event("browser_failed", tool=name, app="agent-browser", success=False, error_code=str(exc).split(":", 1)[0], details=details)
            return text_result(f"Task browser launch failed ({type(exc).__name__}); no success is claimed.", True)
        frontmost_unchanged = result.get("frontmostBefore") == result.get("frontmostAfter") and not result.get("focusRestored")
        details.update({"frontmost_unchanged": frontmost_unchanged, "focus_changed": bool(result.get("focusChanged")), "profile_is_task_scoped": True})
        _record_desktop_event("browser_completed", tool=name, app="agent-browser", success=frontmost_unchanged, details=details)
        if not frontmost_unchanged:
            return text_result("Browser opened, but focus was not preserved; the action is recorded as non-interrupting failure.", True)
        return text_result(json.dumps({"opened": True, **details}, ensure_ascii=False))
    else: return text_result(f"Unknown tool: {name}",True)
    warning=(r.stderr or "").strip()
    if r.returncode or "Accessibility privileges not enabled" in warning:
        return text_result("macOS blocked the action. Grant Accessibility to Jarvis in System Settings → Privacy & Security → Accessibility. "+warning,True)
    return text_result(f"{name} completed on {target}.")

def handle(m):
    method=m.get("method"); rid=m.get("id")
    if method=="notifications/initialized": return None
    if method=="initialize": return {"jsonrpc":"2.0","id":rid,"result":{"protocolVersion":"2025-03-26","capabilities":{"tools":{}},"serverInfo":{"name":"jarvis-mac","version":"0.1.0"}}}
    if method=="ping": return {"jsonrpc":"2.0","id":rid,"result":{}}
    if method=="tools/list": return {"jsonrpc":"2.0","id":rid,"result":{"tools":tool_list()}}
    if method=="tools/call":
        p=m.get("params",{})
        try: return {"jsonrpc":"2.0","id":rid,"result":call_tool(str(p.get("name","")),p.get("arguments") or {})}
        except Exception as exc: return {"jsonrpc":"2.0","id":rid,"result":text_result(f"Mac tool failed: {type(exc).__name__}: {exc}",True)}
    if rid is not None: return {"jsonrpc":"2.0","id":rid,"error":{"code":-32601,"message":f"Method not found: {method}"}}
    return None

def main():
    global _NATIVE_OVERLAY_PERSISTENT
    # The MCP process is scoped to one task. Keep its overlay helper alive until
    # the MCP input stream closes so the ghost pointer and Supervisor status do
    # not disappear when an individual computer-use call returns.
    _NATIVE_OVERLAY_PERSISTENT = sys.platform == "darwin" and bool(_SUPERVISOR_TASK_ID)
    if _NATIVE_OVERLAY_PERSISTENT:
        # Subscribe before the model issues a UI operation. The panel is
        # guidance-only and the IPC stream is bound to this task at process
        # creation, so the person sees task state while authorization is pending.
        try:
            _run_opencomputer("status")
        except Exception as exc:
            print(
                f"Thozha native guidance overlay unavailable: {type(exc).__name__}",
                file=sys.stderr,
            )
    for line in os.sys.stdin:
        try:
            response=handle(json.loads(line))
            if response is not None:
                os.sys.stdout.write(json.dumps(response,separators=(",",":"))+"\n"); os.sys.stdout.flush()
        except Exception as exc:
            os.sys.stdout.write(json.dumps({"jsonrpc":"2.0","id":None,"error":{"code":-32603,"message":type(exc).__name__}})+"\n"); os.sys.stdout.flush()

if __name__=="__main__": main()
