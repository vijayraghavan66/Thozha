"""Task-scoped MCP bridge for research and one-app computer delegation."""
from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

from openjarvis.tasks.supervisor import (
    LINK_SCOPE_CAPABILITIES,
    SupervisorStore,
    bind_task,
    current_task_context,
)
from openjarvis.tools.agent_tools import enqueue_supervisor_child, list_supervisor_children

PROTOCOL = "2025-03-26"
_TASK_ID_OK = re.compile(r"^[0-9a-f]{32}$")
_STORE: SupervisorStore | None = None
TOOLS = [
    {
        "name": "delegate_computer_work",
        "description": "Delegate one bounded native computer task for a single app already named by the owner. The child preserves exact approvals, input serialization and postconditions. Return a provisional draft so Supervisor can wait and synthesize actual evidence.",
        "inputSchema": {"type": "object", "required": ["app", "query"],
                        "properties": {"app": {"type": "string", "maxLength": 255},
                                       "query": {"type": "string", "minLength": 1, "maxLength": 3000}},
                        "additionalProperties": False},
    },
    {
        "name": "agent_spawn",
        "description": (
            "Queue a bounded context-analysis, public-GitHub research, or independent source-verification child under the current owner task. "
            "Context-analysis children have no file or computer access; include all needed excerpts in the query. "
            "The durable runner starts the child after the parent turn releases its worker slot."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["agent_type", "query"],
            "properties": {
                "agent_type": {"type": "string", "enum": ["link", "research", "verification"]},
                "query": {"type": "string", "minLength": 1, "maxLength": 4000},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "agent_list",
        "description": "List bounded status-only records for child tasks owned by this task.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


def _store() -> SupervisorStore:
    global _STORE
    if _STORE is None:
        _STORE = SupervisorStore(
            db_path=os.environ.get("JARVIS_SUPERVISOR_DB") or None,
            run_recovery=False,
        )
    return _STORE


def _task_context():
    task_id = os.environ.get("JARVIS_SUPERVISOR_TASK_ID", "")
    source = os.environ.get("JARVIS_SUPERVISOR_TASK_SOURCE", "")
    scope = os.environ.get("JARVIS_SUPERVISOR_TASK_SCOPE", "")
    if (
        not _TASK_ID_OK.fullmatch(task_id)
        or source != "jarvis_link"
        or scope not in {"read_only", "read_only_research", "assistant"}
    ):
        raise PermissionError("MCP task context is not an owner-bound scoped Link task")
    store = _store()
    task = store.get_task(task_id)
    if task is None or task.get("state") not in {"PLANNING", "RUNNING", "VERIFYING"}:
        raise PermissionError("MCP Supervisor task is missing or no longer active")
    metadata = json.loads(task.get("recovery_json") or "{}")
    capabilities = frozenset(json.loads(task.get("capabilities_json") or "[]"))
    if (
        metadata.get("source") != source
        or metadata.get("scope") != scope
        or not metadata.get("owner_actor")
        or capabilities != LINK_SCOPE_CAPABILITIES[scope]
    ):
        raise PermissionError("MCP Supervisor scope does not match the persisted task")
    from openjarvis.revenue.research import RevenueResearch
    RevenueResearch(store).validate_task(task_id)
    return store, task_id, source, scope, capabilities


def _text(content: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": content}], "isError": is_error}


def call_tool(name: str, arguments: Any) -> dict[str, Any]:
    if name not in {"agent_spawn", "agent_list", "delegate_computer_work"}:
        return _text("Unknown tool.", True)
    if name == "agent_list" and arguments not in ({}, None):
        return _text("Child status arguments are invalid.", True)
    if name == "agent_spawn" and (
        not isinstance(arguments, dict)
        or set(arguments) != {"agent_type", "query"}
                or arguments.get("agent_type") not in {"link", "research", "verification"}
        or not isinstance(arguments.get("query"), str)
    ):
        return _text(
            "agent_spawn accepts agent_type='link', 'research', or 'verification' and a query string "
            "(1–4000 characters). link analyzes only supplied context and cannot read files. research "
            "and verification are restricted to GitHub URLs already named by the owner. Do not add "
            "workspace, or capability fields.",
            True,
        )
    try:
        store, task_id, source, scope, capabilities = _task_context()
        allowed_tools = (
            {"delegate_computer_work", "agent_list"}
            if scope == "assistant" else {"agent_spawn", "agent_list"}
        )
        if name not in allowed_tools:
            return _text("Delegation tool is outside this parent role.", True)
        with bind_task(
            task_id,
            source=source,
            scope=scope,
            allowed_capabilities=capabilities,
        ):
            context = current_task_context()
            if name == "delegate_computer_work":
                if not isinstance(arguments, dict) or set(arguments) != {"app", "query"}:
                    return _text("Computer delegation needs only app and query.", True)
                from openjarvis.tasks.computer_children import delegate_computer_work
                value = delegate_computer_work(store, context, **arguments)
                return _text(json.dumps(value, ensure_ascii=False))
            if name == "agent_spawn":
                from openjarvis.revenue.research import RevenueResearch
                bound_query = RevenueResearch(store).child_query(task_id, arguments["agent_type"])
                result = enqueue_supervisor_child(
                    store,
                    context,
                    agent_type=arguments["agent_type"],
                    query=bound_query if bound_query is not None else arguments["query"],
                )
            else:
                if scope == "assistant":
                    metadata = json.loads(store.get_task(task_id)["recovery_json"])
                    return _text(json.dumps(store.child_link_tasks(task_id, owner_actor=metadata["owner_actor"])))
                result = list_supervisor_children(store, context)
        return _text(result.content, not result.success)
    except (PermissionError, ValueError, RuntimeError) as exc:
        return _text(f"Child task refused: {exc}", True)


def handle(message: dict[str, Any]) -> dict[str, Any] | None:
    method, request_id = message.get("method"), message.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "jarvis-supervisor", "version": "0.1.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        _, _, _, scope, _ = _task_context()
        names = {"delegate_computer_work", "agent_list"} if scope == "assistant" else {"agent_spawn", "agent_list"}
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": [tool for tool in TOOLS if tool["name"] in names]}}
    if method == "tools/call":
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": request_id, "result": _text("Invalid tool request.", True)}
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": call_tool(str(params.get("name", "")), params.get("arguments") or {}),
        }
    if request_id is not None:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    return None


def main() -> None:
    for line in sys.stdin:
        try:
            response = handle(json.loads(line))
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": type(exc).__name__}}
        if response is not None:
            sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
