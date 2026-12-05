"""Supervisor boundary shared by the Codex client and its local Mac MCP child."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from openjarvis.tasks.task_workspace import TaskWorkspace

CONTROL_MCP_TOOLS = frozenset({
    "open_app", "open_browser_workspace",
    "desktop_action", "safari_youtube_search", "safari_public_research",
    "desktop_status", "desktop_apps", "desktop_observe", "get_disk_usage",
    "get_system_info", "get_active_app", "capture_screen",
    "finder_list_directory", "finder_find_files", "finder_open_file",
    "finder_reveal_file", "finder_write_task_summary", "intellij_open_project",
    "intellij_inspect_project", "intellij_diagnose_project",
    "computer_use_observe", "computer_use_action", "computer_use_create_fixture",
})
_TASK_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def create_mcp_approval(
    store: Any,
    *,
    task_id: str,
    source: str,
    scope: str,
    tool: str,
    arguments: dict[str, Any],
) -> tuple[str, str, str, str]:
    """Persist one exact requested Mac MCP operation; do not execute it."""
    if tool not in CONTROL_MCP_TOOLS or not _TASK_ID_RE.fullmatch(task_id):
        raise PermissionError("Mac control request is outside the supported operation set")
    if source not in {"agent_chat", "jarvis_link"}:
        raise PermissionError("Mac control requires a supervised task")
    if source == "jarvis_link" and scope not in {"assistant", "computer_child"}:
        raise PermissionError("This Link task has read-only scope")
    task = store.get_task(task_id)
    if task is None or task["state"] != "RUNNING":
        raise PermissionError("The supervised task is not running")
    try:
        metadata = json.loads(task.get("recovery_json") or "{}")
    except (TypeError, json.JSONDecodeError) as exc:
        raise PermissionError("Task authorization metadata is invalid") from exc
    if metadata.get("source") != source:
        raise PermissionError("Task source does not match its stored authorization")
    if source == "jarvis_link" and metadata.get("scope") != scope:
        raise PermissionError("Link task scope does not match its stored authorization")
    if source == "jarvis_link" and scope == "computer_child":
        from openjarvis.tasks.computer_children import COMPUTER_TOOLS, validate_computer_child
        if tool not in COMPUTER_TOOLS:
            raise PermissionError("computer child cannot request this operation")
        validate_computer_child(store, task_id)
        if not isinstance(arguments, dict) or (
            tool not in {"desktop_status", "desktop_apps"}
            and arguments.get("app") != metadata.get("computer_app")
        ):
            raise PermissionError("computer child cannot expand its inherited app scope")

    from openjarvis.security.authorization_policy import (
        classify_mac_operation,
        record_decision,
    )
    from openjarvis.tasks.supervisor import (
        LINK_SCOPE_CAPABILITIES,
        canonical_json,
        operation_target,
    )

    if source == "jarvis_link":
        stored_scope = metadata.get("capability_scope")
        stored_digest = metadata.get("scope_digest")
        scope_json = canonical_json(stored_scope)
        expected_digest = hashlib.sha256(scope_json.encode("utf-8")).hexdigest()
        if (
            stored_scope != [scope]
            or stored_digest != expected_digest
            or json.loads(task.get("capabilities_json") or "[]") != sorted(LINK_SCOPE_CAPABILITIES[scope])
        ):
            raise PermissionError("Link assistant scope is not intact")

    operation = f"mcp:jarvis_mac:{tool}"
    target = operation_target(operation, arguments)
    from openjarvis.mac_desktop_mcp import _mac_control_allowed_apps

    decision = classify_mac_operation(
        task,
        tool=tool,
        arguments=arguments,
        allowlisted_apps=_mac_control_allowed_apps(),
    )
    record_decision(
        store,
        task_id=task_id,
        operation=operation,
        target=target,
        decision=decision,
        stage="approval_create",
    )
    if decision.outcome != "APPROVAL_REQUIRED":
        raise PermissionError(
            f"Supervisor policy returned {decision.outcome}; an approval record is not applicable"
        )
    reason = "Mac control changes the current computer and needs one exact user approval."
    if tool == "desktop_action":
        from openjarvis.mac_desktop_mcp import _desktop_action_approval_reason

        reason = _desktop_action_approval_reason(arguments)
    elif tool == "safari_youtube_search":
        from openjarvis.mac_desktop_mcp import _safari_youtube_search_approval_reason

        reason = _safari_youtube_search_approval_reason(arguments)
    approval_id, digest = store.create_approval(
        task_id,
        operation,
        target,
        arguments,
        reason,
    )
    event = {
        "approval_id": approval_id,
        "operation": operation,
        "target": target,
        "operation_digest": digest,
    }
    workspace = TaskWorkspace(task_id)
    event["task_workspace_id"] = workspace.workspace_id
    if tool == "desktop_action":
        event["desktop_session_id"] = workspace.native_session_id(
            str(arguments.get("app") or ""),
            arguments.get("windowTitle") if isinstance(arguments.get("windowTitle"), str) else None,
        )
        event["interaction_mode"] = arguments.get("interactionMode", "foreground")
    elif tool == "open_browser_workspace":
        event["browser_session_id"] = workspace.browser_session_id
    elif tool == "safari_youtube_search":
        event["safari_session_id"] = workspace.safari_session_id
    store.record_event(task_id, "mac_control.authorization_required", event)
    return approval_id, operation, target, digest


def claim_consumed_mcp_approval(
    store: Any,
    *,
    approval_id: str,
    task_id: str,
    operation: str,
    target: str,
    arguments: dict[str, Any],
    expected_digest: str,
) -> bool:
    """Claim the single local MCP invocation after the supervisor consumed it."""
    from openjarvis.tasks.supervisor import operation_digest

    if not _TASK_ID_RE.fullmatch(task_id) or operation not in {
        f"mcp:jarvis_mac:{tool}" for tool in CONTROL_MCP_TOOLS
    }:
        return False
    actual = operation_digest(operation, target, arguments)
    if not re.fullmatch(r"[0-9a-f]{64}", expected_digest) or actual != expected_digest:
        return False
    task = store.get_task(task_id)
    try:
        metadata = json.loads(task.get("recovery_json") or "{}") if task else {}
    except (TypeError, json.JSONDecodeError):
        return False
    if metadata.get("scope") == "computer_child":
        from openjarvis.tasks.computer_children import COMPUTER_TOOLS, validate_computer_child

        tool = operation.removeprefix("mcp:jarvis_mac:")
        try:
            validate_computer_child(store, task_id)
        except (PermissionError, TypeError, ValueError):
            return False
        if tool not in COMPUTER_TOOLS or not isinstance(arguments, dict) or (
            tool not in {"desktop_status", "desktop_apps"}
            and arguments.get("app") != metadata.get("computer_app")
        ):
            return False
    return bool(store.claim_mcp_dispatch(
        approval_id,
        task_id=task_id,
        operation=operation,
        target=target,
        arguments=arguments,
    ))


__all__ = ["CONTROL_MCP_TOOLS", "create_mcp_approval", "claim_consumed_mcp_approval"]
