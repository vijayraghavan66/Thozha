"""Windows native helper transport behind the existing Supervisor boundary.

This module does not grant task authority. mac_desktop_mcp validates the owner
scope, exact approval and durable audit before dispatching into this transport.
"""

from __future__ import annotations

import atexit
import json
import ntpath
import os
import re
import sys
import threading
from pathlib import Path, PureWindowsPath
from typing import Any, Callable

VENDOR = Path(__file__).resolve().parent / "windows_control"
_TASK_ID = re.compile(r"[0-9a-f]{32}\Z")
_APP_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*){2,}\Z")
_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL"}) | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
}
_OPERATIONS = frozenset(
    {"status", "apps", "observe", "visual_observe", "action", "visual_action"}
)
_KEYS = frozenset(
    {
        "Return",
        "Tab",
        "Escape",
        "Space",
        "Delete",
        "Up",
        "Down",
        "Left",
        "Right",
        "PageDown",
        "PageUp",
        "Home",
        "End",
        "F12",
        "ctrl+shift+i",
        "ctrl+l",
        "ctrl+f",
    }
)
_bridge = None
_lock = threading.Lock()


def configured_apps() -> dict[str, str]:
    """Accept exact local executable paths; no aliases, arguments, UNC or globs."""

    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate application mapping")
            result[key] = value
        return result

    try:
        value = json.loads(
            os.environ.get("THOZHA_WINDOWS_CONTROL_APPS", "{}"),
            object_pairs_hook=unique_keys,
        )
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict) or len(value) > 30:
        return {}
    result: dict[str, str] = {}
    for app, path in value.items():
        if not isinstance(app, str) or not _APP_ID.fullmatch(app) or len(app) > 255:
            return {}
        if (
            not isinstance(path, str)
            or len(path) > 512
            or any(ord(c) < 32 for c in path)
        ):
            return {}
        parsed = PureWindowsPath(path)
        if (
            not parsed.is_absolute()
            or not re.fullmatch(r"[A-Za-z]:", parsed.drive)
            or parsed.suffix.casefold() != ".exe"
            or ".." in parsed.parts
            or any(c in path[2:] for c in ':*?"<>|')
            or any(
                part.endswith((".", " ")) or part.split(".", 1)[0].upper() in _RESERVED
                for part in parsed.parts[1:]
            )
        ):
            return {}
        canonical = ntpath.normpath(path)
        if ntpath.normcase(canonical) in {
            ntpath.normcase(item) for item in result.values()
        }:
            return {}
        result[app] = canonical
    return result


def action_validation_error(args: dict[str, Any]) -> str | None:
    """Windows-specific restrictions supplement the shared exact action schema."""
    if args.get("interactionMode") != "foreground":
        return "Windows native input requires explicit foreground mode."
    if args.get("restartExisting") is True or "url" in args:
        return (
            "Windows native launch accepts only its configured executable, "
            "without restart or URLs."
        )
    if args.get("action") == "press_key" and args.get("key") not in _KEYS:
        return "Key is outside the bounded Windows key set."
    return None


def tools_for_windows(definitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Advertise only implemented Windows operations, with native key names."""
    supported = {
        "get_disk_usage",
        "desktop_status",
        "desktop_apps",
        "desktop_observe",
        "computer_use_observe",
        "desktop_action",
        "computer_use_action",
        "background_browser_diagnose_fixture",
        "background_browser_youtube_search",
        "background_research_read_repository",
        "background_research_save_report",
    }
    result = [tool for tool in definitions if tool["name"] in supported]
    for tool in result:
        name = tool["name"]
        if name == "get_disk_usage":
            tool["description"] = (
                "Read total, used, and free space on the current system drive."
            )
        elif name == "desktop_status":
            tool["description"] = (
                "Check the interactive Windows UIA helper and the task-scoped "
                "foreground app. "
                "Window capture is verified only when a specific window is observed."
            )
        elif name == "desktop_apps":
            tool["description"] = (
                "List visible windows whose exact executable is configured "
                "by the administrator "
                "and whose application ID is in the owner task scope."
            )
        elif name == "desktop_action":
            tool["description"] = (
                "Perform a Supervisor-authorized Windows foreground operation "
                "on an exact configured executable named in the owner task. "
                "Launch accepts no arguments, URL, restart, or elevation. "
                "Other actions require the exact app window already foreground, "
                "a unique UIA selector, before-state assertion and expected "
                "changed state. A visible click-through ghost cursor previews "
                "the target; active human input or a held Escape key stops "
                "dispatch. SendInput respects Windows UIPI. Success requires "
                "fresh UIA postcondition evidence; credentials and payments "
                "are blocked. Bind counter assertions to the counter state, "
                "not its button."
            )
            properties = tool["inputSchema"]["properties"]
            properties["interactionMode"]["enum"] = ["foreground"]
            properties["key"]["enum"] = sorted(_KEYS)
            properties.pop("url", None)
            properties.pop("restartExisting", None)
        elif name == "computer_use_action":
            tool["description"] = (
                "Dispatch one Supervisor-authorized foreground Windows pointer "
                "action from a fresh, one-use window observation. The helper "
                "revalidates window/executable, monitor, physical pixel geometry, "
                "DPI, UIA runtime identity and hit target. A visible click-through "
                "ghost cursor previews the target; active human input or a held "
                "Escape key stops dispatch. Supports move, click, double-click, "
                "right-click, vertical scroll and same-window drag. The app must "
                "already be foreground. Observe again to verify the result; "
                "dispatch alone is not success."
            )
            properties = tool["inputSchema"]["properties"]
            properties["direction"]["enum"] = ["up", "down"]
            for key in ("target_id", "end_target_id"):
                properties[key].update(minimum=1, maximum=1500)
    return result


def screenshot_point_to_screen(
    x: int,
    y: int,
    *,
    width: int,
    height: int,
    scale: float,
    left: int,
    top: int,
) -> tuple[int, int]:
    """Reference geometry used by deterministic tests and helper contract docs."""
    import math

    if (
        any(
            isinstance(v, bool) or not isinstance(v, int)
            for v in (x, y, width, height, left, top)
        )
        or not 1 <= width <= 4000
        or not 1 <= height <= 4000
        or not 0 <= x < width
        or not 0 <= y < height
        or isinstance(scale, bool)
        or not isinstance(scale, (int, float))
        or not math.isfinite(scale)
        or not 0 < scale <= 1
    ):
        raise ValueError("COORDINATE_OUTSIDE_OBSERVED_WINDOW")
    return left + int(math.floor(x / scale)), top + int(math.floor(y / scale))


def _close() -> None:
    global _bridge
    bridge, _bridge = _bridge, None
    if bridge is not None:
        bridge.close()


atexit.register(_close)


def _fixed_windows_drive(path: str) -> bool:
    """A drive letter alone may refer to a mapped network share."""
    import ctypes

    drive_type = ctypes.WinDLL("kernel32", use_last_error=True).GetDriveTypeW
    drive_type.argtypes = [ctypes.c_wchar_p]
    drive_type.restype = ctypes.c_uint32
    return drive_type(PureWindowsPath(path).anchor) == 3  # DRIVE_FIXED


def run_windows(
    operation: str,
    args: dict[str, Any],
    *,
    task_id: str,
    bridge_factory: Callable[..., Any],
    allowed_apps: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Use one task-bound helper; it holds the per-user desktop input mutex."""
    if sys.platform != "win32":
        raise RuntimeError("NATIVE_WINDOWS_REQUIRED")
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise PermissionError("SUPERVISOR_TASK_REQUIRED")
    if os.environ.get("THOZHA_BACKGROUND_ONLY") == "1":
        raise PermissionError("INTERACTIVE_DESKTOP_REQUIRED")
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        raise ValueError("WINDOWS_OPERATION_UNSUPPORTED")
    if not isinstance(args, dict):
        raise ValueError("WINDOWS_REQUEST_INVALID")
    apps = configured_apps()
    if allowed_apps is not None:
        apps = {app: path for app, path in apps.items() if app in allowed_apps}
    if operation in {"status", "apps"}:
        if args:
            raise ValueError("WINDOWS_REQUEST_INVALID")
    elif args.get("app") not in apps:
        raise PermissionError("APP_NOT_AUTHORIZED")
    if operation == "action":
        error = action_validation_error(args)
        if error:
            raise ValueError("WINDOWS_ACTION_UNSUPPORTED: " + error)
    if operation in {"observe", "visual_observe"}:
        if set(args) - {"app", "pid", "windowTitle"}:
            raise ValueError("WINDOWS_REQUEST_INVALID")
        if operation == "visual_observe" and not args.get("windowTitle"):
            raise ValueError("EXACT_WINDOW_REQUIRED")
    helper = Path(
        os.environ.get(
            "THOZHA_WINDOWS_NATIVE",
            str(VENDOR / "build" / "Thozha.WindowsControl.exe"),
        )
    )
    if not helper.is_absolute():
        raise RuntimeError("NATIVE_HELPER_MISSING: helper path must be absolute")
    if os.name == "nt" and (
        not _fixed_windows_drive(str(helper))
        or any(not _fixed_windows_drive(path) for path in apps.values())
    ):
        raise PermissionError("LOCAL_FIXED_DRIVE_REQUIRED")
    if not helper.is_file():
        raise RuntimeError(
            "NATIVE_HELPER_MISSING: run windows_control/build.ps1 on Windows"
        )
    # Helper consumes no provider credentials, user-controlled Python modules,
    # shell commands, browser profiles, or application launch arguments.
    environment = {
        name: os.environ[name]
        for name in (
            "SystemRoot",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "PROGRAMDATA",
            "ProgramFiles",
            "ProgramFiles(x86)",
        )
        if name in os.environ
    }
    environment.update(
        {
            "THOZHA_WINDOWS_TASK_ID": task_id,
            "THOZHA_WINDOWS_PARENT_PID": str(os.getpid()),
            "THOZHA_WINDOWS_CONTROL_APPS": json.dumps(apps, sort_keys=True),
            "THOZHA_WINDOWS_REDUCED_MOTION": "1"
            if os.environ.get("THOZHA_WINDOWS_REDUCED_MOTION") == "1"
            else "0",
        }
    )
    signature = (str(helper), task_id, environment["THOZHA_WINDOWS_CONTROL_APPS"])
    global _bridge
    with _lock:
        if (
            _bridge is None
            or _bridge.signature != signature
            or _bridge.process.poll() is not None
        ):
            _close()
            _bridge = bridge_factory(
                command=[str(helper)], env=environment, signature=signature
            )
        response = _bridge.request(
            {"operation": operation, "args": args, "task_id": task_id}
        )
    if not isinstance(response, dict) or response.get("ok") is not True:
        error = response.get("error") if isinstance(response, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z_]{3,80}", code):
            code = "NATIVE_WINDOWS_FAILED"
        raise RuntimeError(
            code + ": native Windows request stopped; no successful action is claimed"
        )
    result = response.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("NATIVE_WINDOWS_RESPONSE_INVALID")
    return result
