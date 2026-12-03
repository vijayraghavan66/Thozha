"""Supervisor-gated child task tools for Link agents.

Spawned children are durable Link tasks in the canonical Supervisor store and
run through the existing LinkTaskExecutionRunner. ``_SPAWNED_AGENTS`` remains
an empty compatibility view for older read-only API routes.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

# Compatibility view for older API routes. It is intentionally never mutated:
# only Supervisor-backed execution may appear as a running agent.
_SPAWNED_AGENTS: Dict[str, Dict[str, Any]] = {}

_CHILD_LIFECYCLE_UNAVAILABLE = "This child-agent action is not available."


def enqueue_supervisor_child(store: Any, context: Any, *, agent_type: str, query: str) -> ToolResult:
    """Create one audited read-only child through the canonical Supervisor store."""
    import json

    from openjarvis.tasks.supervisor import LINK_SCOPE_CAPABILITIES, operation_digest

    if agent_type != "link":
        return _unavailable("agent_spawn", detail="Only the configured Link agent is supported.")
    if not isinstance(query, str) or not query.strip() or len(query) > 4000:
        return _unavailable("agent_spawn", detail="query must contain 1 to 4000 characters.")
    if context is None:
        return _unavailable("agent_spawn", detail="An active owner-bound read-only Link task is required.")
    task = store.get_task(context.task_id)
    if task is None or task.get("state") not in {"PLANNING", "RUNNING", "VERIFYING"}:
        task = None
    if task is None:
        return _unavailable("agent_spawn", detail="An active owner-bound read-only Link task is required.")
    try:
        metadata = json.loads(task.get("recovery_json") or "{}")
        capabilities = set(json.loads(task.get("capabilities_json") or "[]"))
    except (TypeError, json.JSONDecodeError):
        return _unavailable("agent_spawn", detail="Parent task scope could not be verified.")
    owner = metadata.get("owner_actor")
    if (
        context.source != "jarvis_link"
        or context.scope != "read_only"
        or metadata.get("source") != "jarvis_link"
        or metadata.get("scope") != "read_only"
        or capabilities != set(LINK_SCOPE_CAPABILITIES["read_only"])
        or set(context.allowed_capabilities or ()) != capabilities
        or not isinstance(owner, str)
        or not owner
    ):
        return _unavailable("agent_spawn", detail="An active owner-bound read-only Link task is required.")

    query_digest = hashlib.sha256(query.strip().encode("utf-8")).hexdigest()
    authorization_digest = operation_digest(
        "agent_spawn",
        "supervisor-child-task",
        {
            "parent_task_id": context.task_id,
            "agent_type": "link",
            "query_digest": query_digest,
        },
    )
    try:
        child = store.create_link_task(
            query.strip(),
            capability_scope=["child_read_only"],
            idempotency_key=f"child-{authorization_digest}",
            owner_actor=owner,
            parent_task_id=context.task_id,
            authorization_digest=authorization_digest,
        )
    except (ValueError, PermissionError, RuntimeError) as exc:
        return _unavailable("agent_spawn", detail=f"Child task was not queued: {exc}")
    child_task = store.get_task(child["task_id"]) or {}
    state = str(child_task.get("state") or child.get("status") or "UNKNOWN")
    status = {
        "CREATED": "queued",
        "PLANNING": "running",
        "RUNNING": "running",
        "VERIFYING": "running",
        "COMPLETED": "completed",
        "FAILED": "failed",
        "CANCELLED": "cancelled",
        "REJECTED": "rejected",
        "WAITING_APPROVAL": "waiting_approval",
        "PAUSED": "paused",
    }.get(state, "unknown")
    return ToolResult(
        tool_name="agent_spawn",
        content=json.dumps({
            "task_id": child["task_id"],
            "parent_task_id": context.task_id,
            "state": state,
            "status": status,
            "scope": "child_read_only",
        }),
        success=True,
        metadata={"task_id": child["task_id"], "parent_task_id": context.task_id},
    )


def list_supervisor_children(store: Any, context: Any) -> ToolResult:
    """Return bounded status-only child rows for the bound task owner."""
    parent = _supervisor_parent_task_for(store, context)
    if parent is None:
        return _unavailable("agent_list", detail="An owner-bound Link task is required.")
    parent_task, owner = parent
    try:
        children = store.child_link_tasks(context.task_id, owner_actor=owner)
    except (KeyError, PermissionError, ValueError):
        return _unavailable("agent_list", detail="Child task status is unavailable.")
    return ToolResult(tool_name="agent_list", content=json.dumps(children), success=True)


def _supervisor_parent_task_for(store: Any, context: Any) -> tuple[dict[str, Any], str] | None:
    if context is None:
        return None
    task = store.get_task(context.task_id)
    if task is None or task.get("state") not in {"PLANNING", "RUNNING", "VERIFYING"}:
        return None
    try:
        metadata = json.loads(task.get("recovery_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        return None
    owner = metadata.get("owner_actor")
    if (
        context.source != "jarvis_link"
        or context.scope != "read_only"
        or metadata.get("source") != "jarvis_link"
        or metadata.get("scope") != "read_only"
        or not isinstance(owner, str)
        or not owner
    ):
        return None
    return task, owner


def _unavailable(tool_name: str, *, detail: str | None = None) -> ToolResult:
    return ToolResult(
        tool_name=tool_name,
        content=detail or _CHILD_LIFECYCLE_UNAVAILABLE,
        success=False,
    )


@ToolRegistry.register("agent_spawn")
class AgentSpawnTool(BaseTool):
    """Queue one bounded, read-only child task in SupervisorStore."""

    tool_id = "agent_spawn"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_spawn",
            description=(
                "Queue a read-only child task under the current owner task. It runs "
                "through the durable Link runner after the parent turn releases its slot."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "agent_type": {
                        "type": "string",
                        "enum": ["link"],
                        "description": "The configured Link agent, with child_read_only scope.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Bounded child objective (up to 4000 characters).",
                    },
                },
                "required": ["agent_type", "query"],
            },
            category="agents",
            required_capabilities=["agent:spawn"],
        )

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.tasks.supervisor import current_task_context, get_supervisor_store

        return enqueue_supervisor_child(
            get_supervisor_store(),
            current_task_context(),
            agent_type=params.get("agent_type"),
            query=params.get("query"),
        )


@ToolRegistry.register("agent_send")
class AgentSendTool(BaseTool):
    """Send a message to a Supervisor-managed child agent."""

    tool_id = "agent_send"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_send",
            description="Send a message to a Supervisor-managed child agent.",
            parameters={
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string", "description": "ID of the target agent."},
                    "message": {"type": "string", "description": "Message to send."},
                },
                "required": ["agent_id", "message"],
            },
            category="agents",
            required_capabilities=["system:admin"],
        )

    def execute(self, **params: Any) -> ToolResult:
        if not params.get("agent_id"):
            return _unavailable("agent_send", detail="No agent_id provided.")
        if not params.get("message"):
            return _unavailable("agent_send", detail="No message provided.")
        return _unavailable("agent_send")


@ToolRegistry.register("agent_list")
class AgentListTool(BaseTool):
    """List Supervisor-managed child agents when lifecycle support exists."""

    tool_id = "agent_list"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_list",
            description="List bounded Supervisor-managed child tasks for the current owner task.",
            parameters={"type": "object", "properties": {}},
            category="agents",
            required_capabilities=["agent:spawn"],
        )

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.tasks.supervisor import current_task_context, get_supervisor_store

        return list_supervisor_children(get_supervisor_store(), current_task_context())


@ToolRegistry.register("agent_kill")
class AgentKillTool(BaseTool):
    """Stop a Supervisor-managed child agent."""

    tool_id = "agent_kill"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_kill",
            description="Stop a Supervisor-managed child agent.",
            parameters={
                "type": "object",
                "properties": {"agent_id": {"type": "string", "description": "ID to stop."}},
                "required": ["agent_id"],
            },
            category="agents",
            requires_confirmation=True,
            required_capabilities=["system:admin"],
        )

    def execute(self, **params: Any) -> ToolResult:
        if not params.get("agent_id"):
            return _unavailable("agent_kill", detail="No agent_id provided.")
        return _unavailable("agent_kill")


__all__ = [
    "AgentKillTool", "AgentListTool", "AgentSendTool", "AgentSpawnTool",
    "enqueue_supervisor_child", "list_supervisor_children",
]
