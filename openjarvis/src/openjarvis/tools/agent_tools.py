"""Supervisor-gated inter-agent lifecycle tool entry points.

The Supervisor currently has no durable child-agent execution API. These tools
therefore fail closed instead of claiming that a child is running when no
runner exists. ``_SPAWNED_AGENTS`` remains as an empty compatibility view for
older read-only API routes; these tools never write to it.
"""

from __future__ import annotations

from typing import Any, Dict

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

# Compatibility view for older API routes. It is intentionally never mutated:
# only Supervisor-backed execution may appear as a running agent.
_SPAWNED_AGENTS: Dict[str, Dict[str, Any]] = {}

_CHILD_LIFECYCLE_UNAVAILABLE = (
    "Supervisor-backed child-agent execution is not available; no agent action was performed."
)


def _supervisor_parent_task() -> tuple[Any, dict[str, Any]] | None:
    """Resolve the real Supervisor parent task as the future integration seam.

    Child creation must be performed through the same durable Supervisor store
    and bound task context as the owner task. This helper deliberately does not
    create tasks: today's store has no atomic parent/child lifecycle API.
    """
    from openjarvis.tasks.supervisor import current_task_context, get_supervisor_store

    context = current_task_context()
    if context is None:
        return None
    store = get_supervisor_store()
    task = store.get_task(context.task_id)
    if task is None:
        return None
    return store, task


def _unavailable(tool_name: str, *, detail: str | None = None) -> ToolResult:
    return ToolResult(
        tool_name=tool_name,
        content=detail or _CHILD_LIFECYCLE_UNAVAILABLE,
        success=False,
    )


@ToolRegistry.register("agent_spawn")
class AgentSpawnTool(BaseTool):
    """Request a child agent; currently refused until Supervisor can run it."""

    tool_id = "agent_spawn"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="agent_spawn",
            description=(
                "Start a Supervisor-managed child agent. This operation is currently "
                "unavailable because no durable child runner is installed."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "agent_type": {"type": "string", "description": "Agent registry key."},
                    "query": {"type": "string", "description": "Optional initial query."},
                    "tools": {"type": "string", "description": "Comma-separated tool names."},
                    "agent_id": {"type": "string", "description": "Optional requested ID."},
                },
                "required": ["agent_type"],
            },
            category="agents",
            required_capabilities=["system:admin"],
        )

    def execute(self, **params: Any) -> ToolResult:
        if not params.get("agent_type"):
            return _unavailable("agent_spawn", detail="No agent_type provided.")
        if _supervisor_parent_task() is None:
            return _unavailable(
                "agent_spawn",
                detail=(
                    "A valid Supervisor parent task is required; "
                    "no agent was started."
                ),
            )
        return _unavailable("agent_spawn")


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
            description="List Supervisor-managed child agents for the current task.",
            parameters={"type": "object", "properties": {}},
            category="agents",
            required_capabilities=["system:admin"],
        )

    def execute(self, **params: Any) -> ToolResult:
        return _unavailable("agent_list")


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


__all__ = ["AgentKillTool", "AgentListTool", "AgentSendTool", "AgentSpawnTool"]
