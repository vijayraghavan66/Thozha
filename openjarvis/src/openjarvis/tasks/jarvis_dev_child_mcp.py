"""Narrow stdio MCP for server-bound coding and code-verification children."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[2]
if str(_SOURCE) not in sys.path:
    sys.path.insert(0, str(_SOURCE))

from openjarvis.tasks.dev_capability import (  # noqa: E402
    CapabilityError,
    CapabilityStore,
    capability_db_path,
)
from openjarvis.tasks.development_children import (  # noqa: E402
    CHILD_ROLES,
    DevelopmentChildren,
)
from openjarvis.tasks.supervisor import SupervisorStore  # noqa: E402

PROTOCOL = "2025-03-26"
_BROKER = None


def _tool(name, description, properties=None, required=None):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties or {},
            "required": required or [],
            "additionalProperties": False,
        },
    }


READ_TOOLS = [
    _tool(
        "get_execution_context",
        "Validate and stage this task's isolated Linux source workspace.",
    ),
    _tool(
        "list_project_files",
        "List only the owner-selected files in this child source snapshot.",
    ),
    _tool(
        "read_project_file",
        "Read one selected UTF-8 file from the isolated source workspace.",
        {"path": {"type": "string"}},
        ["path"],
    ),
    _tool(
        "run_project_tests",
        "Run the fixed unittest suite. Verification uses a read-only sealed "
        "source mount; actual exit status and source digest determine success.",
    ),
]
WRITE_TOOLS = [
    _tool(
        "write_project_file",
        "Change one selected source file within the inherited write budget. "
        "Original tests cannot be changed.",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _tool(
        "finalize_candidate",
        "Seal the complete candidate against authorized write receipts and "
        "unchanged original tests. No further writes or tests are allowed for "
        "the coder after sealing.",
    ),
]


def _context():
    global _BROKER
    task_id = os.environ.get("JARVIS_SUPERVISOR_TASK_ID", "")
    scope = os.environ.get("JARVIS_SUPERVISOR_TASK_SCOPE", "")
    if (
        scope not in CHILD_ROLES
        or os.environ.get("JARVIS_SUPERVISOR_TASK_SOURCE") != "jarvis_link"
    ):
        raise CapabilityError(
            "CONTEXT_INVALID", "server-bound development child context is required"
        )
    if _BROKER is None:
        database = os.environ.get("JARVIS_SUPERVISOR_DB", "")
        if not database or not Path(database).is_file():
            raise CapabilityError(
                "SUPERVISOR_REQUIRED",
                "existing authoritative Supervisor database is required",
            )
        _BROKER = DevelopmentChildren(
            SupervisorStore(database, run_recovery=False),
            CapabilityStore(capability_db_path()),
        )
    grant = _BROKER.validate_child(task_id)
    if grant["role"] != scope:
        raise CapabilityError(
            "ROLE_MISMATCH", "injected role differs from persisted child role"
        )
    return _BROKER, task_id, grant


def _text(value, error=False):
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(value, ensure_ascii=False, separators=(",", ":")),
            }
        ],
        "isError": error,
    }


def call_tool(name, arguments):
    try:
        broker, task_id, grant = _context()
        tools = READ_TOOLS + (WRITE_TOOLS if grant["role"] == "coding_child" else [])
        schema = next(
            (item["inputSchema"] for item in tools if item["name"] == name), None
        )
        if (
            schema is None
            or not isinstance(arguments, dict)
            or set(arguments) != set(schema["required"])
            or any(not isinstance(value, str) for value in arguments.values())
        ):
            return _text({"error": "CHILD_TOOL_DENIED"}, True)
        if name == "list_project_files":
            files, digest = broker._files(grant)
            return _text(
                {
                    "files": sorted(files),
                    "source_digest": digest,
                    "read_only": grant["role"] == "code_verification_child",
                }
            )
        workspace = broker.workspace(task_id)
        if name == "get_execution_context":
            context = workspace.execution_context()
            research = broker.research_context(task_id)
            if research is not None:
                context["revenue_research"] = research
            return _text(context)
        if name == "read_project_file":
            return _text(
                {
                    "path": arguments["path"],
                    "text": broker.read_file(task_id, arguments["path"], workspace),
                }
            )
        if name == "write_project_file":
            return _text(
                broker.write_file(
                    task_id, arguments["path"], arguments["content"], workspace
                )
            )
        if name == "run_project_tests":
            return _text(broker.run_tests(task_id, workspace))
        if name == "finalize_candidate":
            return _text(broker.seal_candidate(task_id, workspace))
        return _text({"error": "CHILD_TOOL_DENIED"}, True)
    except CapabilityError as exc:
        return _text({"error": exc.code, "message": exc.message}, True)
    except Exception as exc:
        # Transport diagnostics can contain host paths. Keep them out of model
        # output and public activity; no alternative host runner is attempted.
        return _text(
            {"error": "CHILD_EXECUTION_FAILED", "error_type": type(exc).__name__}, True
        )


def handle(request):
    method = request.get("method")
    if method == "initialize":
        _context()
        return {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "jarvis_dev_child", "version": "1"},
        }
    if method == "tools/list":
        _, _, grant = _context()
        return {
            "tools": READ_TOOLS
            + (WRITE_TOOLS if grant["role"] == "coding_child" else [])
        }
    if method == "tools/call":
        params = request.get("params") or {}
        return call_tool(params.get("name"), params.get("arguments", {}))
    if method == "ping":
        return {}
    raise ValueError("unsupported MCP method")


def main():
    while True:
        line = sys.stdin.buffer.readline(1024 * 1024 + 1)
        if not line:
            return
        if len(line) > 1024 * 1024:
            return
        request = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("invalid request")
            if "id" not in request:
                continue
            response = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": handle(request),
            }
        except Exception:
            response = {
                "jsonrpc": "2.0",
                "id": request.get("id") if isinstance(request, dict) else None,
                "error": {
                    "code": -32602,
                    "message": "Child task context or request is invalid",
                },
            }
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
