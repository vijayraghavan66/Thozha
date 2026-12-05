"""jarvis_dev: bounded project tools for the Link `development` scope.

Read-only tools need no approval. Writes, tests, and artifact delivery require an active
Supervisor-issued capability. The Supervisor may derive that capability from an explicitly
owner-authorized task workspace when the plan stays within its selected files and quotas;
scope expansion uses the exact owner-approval path. The workspace boundary lives in
jarvis_link_host.dev_workspace; this file maps tool calls onto it and the Supervisor.

Approval identifiers are immutable:
- write_project_file: the approval binds the workspace-relative path, the SHA-256 and size of the proposed
  content. The content is staged privately under a hash name; execution refuses any mismatch.
- run_project_tests: the approval binds a manifest hash of every workspace file, so the approved suite runs
  only against the exact files that were reviewed. Any change after approval refuses the run.
"""
import hashlib
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

# Code and defaults come from the account's real home, not from an overridden HOME (tests set HOME).
if os.name == "nt":
    REAL_HOME = Path(os.environ.get("USERPROFILE", str(Path.home())))
else:
    import pwd
    REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
from typing import Any

_SCRIPT_SOURCE_ROOT = Path(__file__).resolve().parents[2]
_MONOREPO_HOST_SRC = _SCRIPT_SOURCE_ROOT.parent.parent / "jarvis-link" / "host" / "src"
HOST_SRC = (
    _MONOREPO_HOST_SRC if _MONOREPO_HOST_SRC.is_dir()
    else REAL_HOME / "Documents" / "Jarvis-Lab" / "jarvis-link" / "host" / "src"
)
OPENJARVIS_SRC = (
    _SCRIPT_SOURCE_ROOT
    if (_SCRIPT_SOURCE_ROOT / "openjarvis" / "tasks" / "remote_dev_worker.py").is_file()
    else REAL_HOME / ".openjarvis" / "src" / "src"
)
for candidate in (HOST_SRC, OPENJARVIS_SRC):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from jarvis_link_host import dev_workspace as dw  # noqa: E402

from openjarvis.tasks.dev_capability import (
    MAX_FILE_BYTES_HARD,
    MAX_REPAIRS_HARD,
    MAX_TEST_RUNS_HARD,
    MAX_TOTAL_BYTES_HARD,
    MAX_WRITES_HARD,
    PLAN_APPROVAL_OPERATION,
    CapabilityError,
    CapabilityStore,
    capability_db_path,
    plan_approval_arguments,
    plan_approval_target,
)
from openjarvis.tasks.dev_capability_adapter import DevelopmentCapabilityMCPAdapter
from openjarvis.tasks.supervisor import LINK_SCOPE_CAPABILITIES, operation_digest

STAGING = Path(os.environ.get("JARVIS_DEV_STAGING") or (REAL_HOME / ".jarvis-dev-staging"))
AUDIT = Path(os.environ.get("JARVIS_DEV_AUDIT") or (REAL_HOME / ".jarvis-link-test" / "dev-audit.jsonl"))
CAPABILITY_DB = Path(capability_db_path())
PROTOCOL = "2025-03-26"
_TASK_ID_OK = __import__("re").compile(r"^[0-9a-f]{32}$")
_STORE = None
_CAPABILITIES = None

TOOLS = [
    {"name": "delegate_project_work", "description": "Before any parent write or test, delegate the bounded objective to a coding child and a dependent independent verifier. Requires an active selected-file task plan authorizing write_file, run_tests and artifact_export, including original unittest tests. Children share this exact plan budget; original tests remain immutable. Return a provisional draft after delegation. Supervisor will wait, verify, import only an authorized patch and synthesize actual results.",
     "inputSchema": {"type": "object", "required": ["capability_id", "query"], "properties": {"capability_id": {"type": "string"}, "query": {"type": "string", "minLength": 1, "maxLength": 3000}}, "additionalProperties": False}},
    {"name": "development_children_status", "description": "Read actual owner-scoped coding and independent-verification child status.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "get_execution_context", "description": "Verify the active isolated Linux worker against its administrator-pinned profile. This read-only check is required before proposing a development plan.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "list_project_files", "description": "List files in a directory of the approved project workspace.",
     "inputSchema": {"type": "object", "properties": {"dir": {"type": "string"}}, "additionalProperties": False}},
    {"name": "read_project_file", "description": "Read one UTF-8 text file from the approved project workspace.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}, "additionalProperties": False}},
    {
        "name": "approve_plan",
        "description": (
            "Ask the Supervisor to authorize this bounded development plan. It may issue a "
            "task-scoped capability without an approval record only when the plan fits the "
            "owner-selected files and reversible limits; scope expansion requires one exact "
            "owner approval. Do not write files, run tests, or export artifacts until an active "
            "capability ID is returned. "
            "allowed_ops may include write_file, run_tests, artifact_manifest, artifact_export. "
            "artifact_export permits delivery of only explicitly listed files inside the same approved paths. allowed_paths are "
            "workspace-relative prefixes such as src, tests, README.md; do not use absolute paths, '.', '..', "
            "or backslashes. Use an empty path only if the owner must approve the entire disposable workspace. "
            "The supervisor binds the device, workspace, canonical plan digest, quotas, and expiry."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["plan", "reason"],
            "properties": {
                "plan": {
                    "type": "object",
                    "required": [
                        "plan_id", "allowed_ops", "allowed_paths", "max_file_bytes",
                        "max_total_bytes", "max_writes", "max_test_runs", "max_repairs",
                    ],
                    "properties": {
                        "plan_id": {"type": "string", "minLength": 8, "maxLength": 80},
                        "allowed_ops": {
                            "type": "array", "minItems": 1, "uniqueItems": True,
                            "items": {"type": "string", "enum": ["write_file", "run_tests", "artifact_manifest", "artifact_export"]},
                        },
                        "allowed_paths": {
                            "type": "array", "maxItems": 24, "uniqueItems": True,
                            "items": {"type": "string", "maxLength": 240},
                        },
                        "max_file_bytes": {"type": "integer", "minimum": 1, "maximum": MAX_FILE_BYTES_HARD},
                        "max_total_bytes": {"type": "integer", "minimum": 1, "maximum": MAX_TOTAL_BYTES_HARD},
                        "max_writes": {"type": "integer", "minimum": 0, "maximum": MAX_WRITES_HARD},
                        "max_test_runs": {"type": "integer", "minimum": 0, "maximum": MAX_TEST_RUNS_HARD},
                        "max_repairs": {"type": "integer", "minimum": 0, "maximum": MAX_REPAIRS_HARD},
                    },
                    "additionalProperties": False,
                },
                "reason": {"type": "string", "minLength": 1, "maxLength": 1000},
            },
            "additionalProperties": False,
        },
    },
    {"name": "write_project_file", "description": "Create or replace one file inside the active approved development plan. A valid plan capability authorizes bounded writes without another Jarvis approval. Without a capability, the legacy exact per-file approval fallback remains required.",
     "inputSchema": {"type": "object", "required": ["path", "content"],
                     "properties": {"path": {"type": "string"}, "content": {"type": "string"}, "capability_id": {"type": "string"}}, "additionalProperties": False}},
    {"name": "run_project_tests", "description": "Run only the fixed unittest suite inside the active approved development plan. A valid plan capability authorizes the bounded test run without another Jarvis approval. Without a capability, the legacy exact per-test approval fallback remains required.",
     "inputSchema": {"type": "object", "properties": {"capability_id": {"type": "string"}}, "additionalProperties": False}},
    {"name": "consume_repair", "description": "Consume one repair allowance from the active approved development plan.",
     "inputSchema": {"type": "object", "required": ["capability_id", "reason"], "properties": {"capability_id": {"type": "string"}, "reason": {"type": "string"}}, "additionalProperties": False}},
    {"name": "artifact_manifest", "description": "Create a hash and size manifest for explicitly listed files within the approved plan.",
     "inputSchema": {"type": "object", "required": ["capability_id", "paths"], "properties": {"capability_id": {"type": "string"}, "paths": {"type": "array", "items": {"type": "string"}}}, "additionalProperties": False}},
    {"name": "export_project_artifacts", "description": "Package explicitly listed files from the active approved development plan for the same paired device. This requires artifact_export in the digest-approved plan; only the final artifact metadata is returned to the model.",
     "inputSchema": {"type": "object", "required": ["capability_id", "paths"], "properties": {"capability_id": {"type": "string"}, "paths": {"type": "array", "minItems": 1, "maxItems": 2000, "items": {"type": "string", "maxLength": 240}}}, "additionalProperties": False}},
    {"name": "export_project_patch", "description": "Generate a unified diff from the registered baseline and staged VM project. A verified patch confined to the same owner-selected files is imported automatically when the task-scoped capability covers artifact export; otherwise the Supervisor requests exact owner approval. Requires artifact_export in the active plan.",
     "inputSchema": {"type": "object", "required": ["capability_id"], "properties": {"capability_id": {"type": "string"}}, "additionalProperties": False}},
    {"name": "import_project_patch", "description": "Import one exact verified patch only after the Supervisor consumes its owner approval. Task-scoped patches are imported by export_project_patch and should not be re-imported.",
     "inputSchema": {"type": "object", "required": ["patch_id", "workspace_id", "patch_sha256"], "properties": {"patch_id": {"type": "string"}, "workspace_id": {"type": "string"}, "patch_sha256": {"type": "string"}}, "additionalProperties": False}},
]
WRITE_TOOLS = {"write_project_file", "run_project_tests"}


def _text(value: str, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": value}], "isError": error}


def _workspace() -> Any:
    # Development tasks have no local-host fallback. The mode is injected by
    # the supervisor-bound Codex engine, never supplied by model arguments.
    if os.environ.get("JARVIS_DEV_EXECUTION_MODE") != "vm":
        raise PermissionError("development execution must use the isolated VM worker")
    config_path = os.environ.get("JARVIS_DEV_WORKER_CONFIG", "")
    if not config_path:
        raise PermissionError("isolated VM worker configuration is unavailable")
    from openjarvis.tasks.remote_dev_worker import (
        RemoteMcpWorkerClient,
        RemoteWorkerConfig,
        RemoteWorkspace,
        worker_profile_fingerprint,
    )
    from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

    config = RemoteWorkerConfig.load(config_path)
    task_id, _, _ = _bound_task()
    task = _store().get_task(task_id)
    owner = json.loads(task["recovery_json"])["owner_actor"]
    registry = WorkspaceRegistry(_store())
    registry.bind_worker_profile(task_id, owner, worker_profile_fingerprint(config))
    return RemoteWorkspace(
        config.workspace_root,
        RemoteMcpWorkerClient(
            config,
            task_id=task_id,
            trace_id=os.environ.get("JARVIS_PERF_TRACE_ID"),
            profile_guard=lambda fingerprint, cleanup: registry.validate_worker_profile(
                task_id, owner, fingerprint, for_cleanup=cleanup
            ),
        ),
    )


def _audit(event: str, **fields: Any) -> None:
    dw.AuditLog(AUDIT).record(event, **fields)


def _store():
    global _STORE
    if _STORE is None:
        from openjarvis.tasks.supervisor import SupervisorStore
        # JARVIS_SUPERVISOR_DB is for tests only; production uses the supervisor's default database.
        _STORE = SupervisorStore(db_path=os.environ.get("JARVIS_SUPERVISOR_DB") or None, run_recovery=False)
    return _STORE


def _capability_store():
    global _CAPABILITIES
    if _CAPABILITIES is None:
        CAPABILITY_DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _CAPABILITIES = CapabilityStore(str(CAPABILITY_DB))
        os.chmod(CAPABILITY_DB, 0o600)
    return _CAPABILITIES


def _artifact_store():
    from openjarvis.core.paths import get_config_dir
    from openjarvis.tasks.artifact_store import ArtifactStore

    root = get_config_dir()
    return ArtifactStore(root / "artifacts", root / "artifact_store.sqlite3")


def _bound_task() -> tuple[str, str, str]:
    """Validate the supervisor-injected task against its canonical stored owner and scope."""
    task_id = os.environ.get("JARVIS_SUPERVISOR_TASK_ID", "")
    if not _TASK_ID_OK.fullmatch(task_id):
        raise PermissionError("development tools are available only to a development Link task")
    if os.environ.get("JARVIS_SUPERVISOR_TASK_SOURCE", "jarvis_link") != "jarvis_link" or os.environ.get("JARVIS_SUPERVISOR_TASK_SCOPE", "development") != "development":
        raise PermissionError("development tool context does not match the supervisor task scope")
    task = _store().get_task(task_id)
    if task is None:
        raise PermissionError("development task does not exist")
    try:
        metadata = json.loads(task.get("recovery_json") or "{}")
        scope = json.loads(task.get("capabilities_json") or "[]")
    except (TypeError, json.JSONDecodeError) as exc:
        raise PermissionError("development task authorization metadata is invalid") from exc
    if (
        metadata.get("source") != "jarvis_link"
        or metadata.get("scope") != "development"
        or metadata.get("capability_scope") != ["development"]
        or scope != sorted(LINK_SCOPE_CAPABILITIES["development"])
        or task.get("state") not in {"CREATED", "PLANNING", "RUNNING", "VERIFYING", "WAITING_APPROVAL"}
        or not str(metadata.get("owner_actor", "")).startswith("device:")
    ):
        raise PermissionError("development task scope or paired-device owner is invalid")
    # A business stop or missing sealed research dependency also fences read
    # context/staging, before any project worker request is made.
    from openjarvis.revenue.execution import _active_attempt
    _active_attempt(_store(), task_id)
    return task_id, "jarvis_link", "development"


def _capability_adapter() -> DevelopmentCapabilityMCPAdapter:
    task_id, _, _ = _bound_task()
    task = _store().get_task(task_id) or {}
    try:
        metadata = json.loads(task.get("recovery_json") or "{}")
    except (TypeError, json.JSONDecodeError) as exc:
        raise PermissionError("development task owner is invalid") from exc
    owner = metadata.get("owner_actor")
    if not isinstance(owner, str) or not re.fullmatch(r"device:[0-9a-f]{32}", owner):
        raise PermissionError("development task is not paired to a valid device")
    from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
    workspace_root = WorkspaceRegistry(_store()).root_for_task(task_id, owner)
    return DevelopmentCapabilityMCPAdapter.from_task_environment(
        _store(),
        _capability_store(),
        user_id=owner,
        workspace_root=workspace_root,
    )


def _record_task_event(event: str, fields: dict[str, Any]) -> None:
    task_id, _, _ = _bound_task()
    _store().record_event(task_id, event, fields)


def _registered_snapshot() -> tuple[dict[str, bytes], bool]:
    """Return the task's fixed owner-approved snapshot before staging, never a model path."""
    task_id, _, _ = _bound_task()
    task = _store().get_task(task_id) or {}
    try:
        owner = json.loads(task.get("recovery_json") or "{}").get("owner_actor", "")
        from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
        registry = WorkspaceRegistry(_store())
        _workspace_id, files, _manifest = registry.snapshot_for_task(task_id, owner)
        return files, registry.is_staged(task_id, owner)
    except Exception as exc:
        raise PermissionError("no owner-authorized project snapshot is bound to this task") from exc


def _snapshot_directory(files: dict[str, bytes], relative: str) -> list[str]:
    from openjarvis.tasks.dev_capability import _check_relative
    parts = [] if relative in {"", "."} else _check_relative(relative)
    prefix = "/".join(parts)
    entries: set[str] = set()
    for path in files:
        if prefix and not path.startswith(prefix + "/"):
            continue
        remainder = path[len(prefix) + 1:] if prefix else path
        if not remainder:
            continue
        first, separator, _tail = remainder.partition("/")
        entries.add(first + ("/" if separator else ""))
    return sorted(entries)


def manifest_sha256(workspace: Any) -> str:
    """Hash of every regular workspace file (path and content). Symlinks are refused, not followed."""
    remote_digest = getattr(workspace, "manifest_sha256", None)
    if callable(remote_digest):
        return remote_digest()
    digest = hashlib.sha256()
    count = 0
    for path in sorted(workspace.root.rglob("*")):
        if path.is_symlink():
            raise dw.WorkspaceError("symbolic links are not allowed in the project workspace")
        if path.is_file():
            count += 1
            if count > 2000:
                raise dw.WorkspaceError("workspace has too many files to approve")
            rel = path.relative_to(workspace.root).as_posix()
            digest.update(rel.encode("utf-8") + b"\x00" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _request_approval(tool: str, args: dict[str, Any], target: str) -> str:
    task_id, _, _ = _bound_task()
    operation = f"mcp:jarvis_dev:{tool}"
    approval_id, digest = _store().create_approval(
        task_id, operation, target, args,
        "Project change or test run needs one exact user approval on the Vivo.",
    )
    _store().record_event(task_id, "dev.authorization_required", {
        "approval_id": approval_id, "operation": operation, "target": target, "operation_digest": digest,
    })
    _audit("approval_requested", tool=tool, target=target, approval_id=approval_id, digest=digest)
    return approval_id


def _plan_from_args(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PermissionError("plan must be an object")
    required = {"plan_id", "allowed_ops", "allowed_paths", "max_file_bytes", "max_total_bytes", "max_writes", "max_test_runs", "max_repairs"}
    if set(value) != required:
        raise PermissionError("plan fields do not match the bounded development schema")
    if not isinstance(value["allowed_ops"], list) or not isinstance(value["allowed_paths"], list):
        raise PermissionError("plan operation and path restrictions must be lists")
    return value


def _claim_approved(tool: str, args: dict[str, Any], target: str) -> str:
    """Single-use: the supervisor must already have consumed this exact approval."""
    task_id, _, _ = _bound_task()
    approval_id = os.environ.get("JARVIS_SUPERVISOR_APPROVAL_ID", "")
    if os.environ.get("JARVIS_SUPERVISOR_APPROVED_OPERATION") != "1" or not _TASK_ID_OK.fullmatch(approval_id):
        raise PermissionError("no approved operation for this call")
    operation = f"mcp:jarvis_dev:{tool}"
    if os.environ.get("JARVIS_SUPERVISOR_OPERATION") != operation or os.environ.get("JARVIS_SUPERVISOR_TARGET") != target:
        raise PermissionError("approved operation does not match this call")
    if not _store().claim_mcp_dispatch(approval_id, task_id=task_id, operation=operation, target=target, arguments=args):
        raise PermissionError("approval was stale, modified, or already used")
    return approval_id


def _stage_path(sha: str) -> Path:
    STAGING.mkdir(mode=0o700, parents=True, exist_ok=True)
    return STAGING / f"{sha}.bin"


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args, dict):
        return _text("Tool arguments must be an object.", True)
    if name in {"delegate_project_work", "development_children_status"}:
        from openjarvis.tasks.development_children import DevelopmentChildren
        adapter = _capability_adapter()
        children = DevelopmentChildren(_store(), _capability_store())
        try:
            if name == "development_children_status" and not args:
                value = children.status(adapter.task_id, adapter.user_id)
            elif name == "delegate_project_work" and set(args) == {"capability_id", "query"}:
                value = children.delegate(adapter.task_id, args["capability_id"], args["query"])
            else:
                return _text("Delegation arguments are invalid.", True)
            return _text(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
        except CapabilityError as exc:
            return _text(f"Development delegation refused ({exc.code}): {exc.message}", True)
    if name in {"approve_plan", "write_project_file", "run_project_tests", "consume_repair",
                "artifact_manifest", "export_project_artifacts", "export_project_patch", "import_project_patch"}:
        task_id, _, _ = _bound_task()
        with _store()._lock:
            delegated = _store()._db.execute(
                "SELECT 1 FROM development_child_grants WHERE parent_task_id=? LIMIT 1", (task_id,)
            ).fetchone()
        if delegated:
            return _text("This parent delegated its plan. Child leases own the remaining budget; Supervisor handles verified delivery.", True)
    workspace = _workspace()
    if name == "get_execution_context":
        if args or not hasattr(workspace, "execution_context"):
            return _text("The isolated VM execution context is unavailable.", True)
        from openjarvis.revenue.research import execution_context_for_task
        research = execution_context_for_task(_store(), os.environ["JARVIS_SUPERVISOR_TASK_ID"])
        context = workspace.execution_context()
        if research is not None:
            context["revenue_research"] = research
        evidence = {
            "os": context["os"], "architecture": context["architecture"],
            "cwd": context["cwd"], "uid": context["uid"], "username": context["username"],
            "pid": context["pid"], "task_id": os.environ["JARVIS_SUPERVISOR_TASK_ID"],
            "host_only_marker_visible": context["host_only_marker_visible"],
            "host_only_marker_access": context["host_only_marker_access"],
            "vm_marker_sha256": hashlib.sha256(context["vm_marker"].encode("utf-8")).hexdigest(),
        }
        _record_task_event("development.execution_context_verified", evidence)
        _audit("vm_execution_context_verified", **evidence)
        return _text(json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    if name == "list_project_files":
        directory = str(args.get("dir", "."))
        files, staged = _registered_snapshot()
        entries = workspace.list_dir(directory) if staged else _snapshot_directory(files, directory)
        return _text(json.dumps(entries, ensure_ascii=False))
    if name == "read_project_file":
        path = str(args.get("path", ""))
        files, staged = _registered_snapshot()
        if staged:
            return _text(workspace.read_text(path))
        if path not in files:
            return _text("File was not included in the owner-authorized snapshot.", True)
        try:
            return _text(files[path].decode("utf-8", "strict"))
        except UnicodeDecodeError:
            return _text("Selected project file is not UTF-8 text.", True)
    if name == "approve_plan":
        approved_dispatch = os.environ.get("JARVIS_SUPERVISOR_APPROVED_OPERATION") == "1"
        if approved_dispatch:
            canonical_plan = args.get("plan")
            canonical_keys = {
                "plan_id", "device_id", "user_id", "workspace_root", "allowed_ops", "allowed_paths",
                "max_file_bytes", "max_total_bytes", "max_writes", "max_test_runs", "max_repairs",
                "max_duration_s", "ttl_s",
            }
            if set(args) != {"plan", "plan_digest"} or not isinstance(canonical_plan, dict) or set(canonical_plan) != canonical_keys:
                return _text("The stored approved plan arguments are malformed.", True)
            plan = {key: canonical_plan[key] for key in (
                "plan_id", "allowed_ops", "allowed_paths", "max_file_bytes", "max_total_bytes",
                "max_writes", "max_test_runs", "max_repairs",
            )}
            reason = "The supervisor is issuing the exact approved development plan."
        else:
            plan = _plan_from_args(args.get("plan"))
            reason = args.get("reason")
            if not isinstance(reason, str):
                return _text("approval reason must be text", True)
        adapter = _capability_adapter()
        if not approved_dispatch:
            # The Web task submission already authorized this exact owner, scope,
            # and immutable file snapshot. Stage that read-only input, then let the
            # adapter decide whether this bounded plan fits the granted task scope.
            from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
            registry = WorkspaceRegistry(_store())
            try:
                workspace_id, snapshot, manifest = registry.snapshot_for_task(
                    adapter.task_id, adapter.user_id
                )
                if not registry.is_staged(adapter.task_id, adapter.user_id):
                    staging = workspace.stage_snapshot(snapshot, manifest)
                    registry.mark_staged(adapter.task_id, workspace_id)
                    _record_task_event("development.snapshot_staged", {
                        "workspace_id": workspace_id, "files": staging["files"],
                        "total_bytes": staging["total_bytes"],
                        "manifest_sha256": hashlib.sha256(
                            json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
                        ).hexdigest(),
                    })
            except CapabilityError as exc:
                return _text(f"Owner-authorized project snapshot unavailable ({exc.code}).", True)
            scoped_plan = adapter.authorize_task_scoped_plan(plan)
            if scoped_plan is not None:
                _record_task_event("development.plan_authorized_with_task_scope", {
                    "plan_digest": scoped_plan.plan_digest,
                    "args_digest": scoped_plan.args_digest,
                    "workspace_id": workspace_id,
                    "capability_id_digest": hashlib.sha256(
                        (scoped_plan.capability_id or "").encode("utf-8")
                    ).hexdigest(),
                })
                return _text(
                    "The bounded plan is authorized by the owner-selected task scope. "
                    "No approval record was created. Use the capability only for its "
                    f"listed paths and operations. capability_id={scoped_plan.capability_id}"
                )
        approval = adapter.request_plan_approval(plan, reason=reason)
        if not approved_dispatch:
            _record_task_event("development.plan_approval_requested", {
                "approval_id": approval.approval_id,
                "plan_digest": approval.plan_digest,
                "args_digest": approval.args_digest,
                "status": approval.status,
            })
            return _text(
                f"Waiting for your one-time approval of the bounded project plan (approval_id={approval.approval_id}). "
                "No project files were changed."
            )
        if args.get("plan_digest") != approval.plan_digest:
            return _text("The approved plan digest does not match the registered plan.", True)
        approval_id = os.environ.get("JARVIS_SUPERVISOR_APPROVAL_ID", "")
        with adapter.capability_store._lock:
            binding = adapter.capability_store._db.execute(
                "SELECT spec_json FROM dev_plan_approval_bindings WHERE task_id=?",
                (adapter.task_id,),
            ).fetchone()
        if binding is None:
            return _text("This task has no registered development plan. No capability was issued.", True)
        spec = adapter._decode_spec(binding["spec_json"])
        expected_target = plan_approval_target(spec)
        expected_digest = operation_digest(PLAN_APPROVAL_OPERATION, expected_target, plan_approval_arguments(spec))
        if (
            approval.approval_id != approval_id
            or os.environ.get("JARVIS_SUPERVISOR_OPERATION") != PLAN_APPROVAL_OPERATION
            or os.environ.get("JARVIS_SUPERVISOR_TARGET") != expected_target
            or os.environ.get("JARVIS_SUPERVISOR_OPERATION_DIGEST") != expected_digest
        ):
            return _text("The consumed approval did not match this exact plan. No capability was issued.", True)
        # The owner-selected source snapshot is staged read-only as task input.
        # Plan paths and byte quotas constrain model writes and artifact export;
        # the transfer itself is bounded by the snapshot and guest hard limits.
        from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
        registry = WorkspaceRegistry(_store())
        workspace_id, snapshot, manifest = registry.snapshot_for_task(adapter.task_id, adapter.user_id)
        if not registry.is_staged(adapter.task_id, adapter.user_id):
            staging = workspace.stage_snapshot(snapshot, manifest)
            registry.mark_staged(adapter.task_id, workspace_id)
            _record_task_event("development.snapshot_staged", {
                "workspace_id": workspace_id, "files": staging["files"],
                "total_bytes": staging["total_bytes"],
                "manifest_sha256": hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            })
        capability_id = adapter.issue_approved_plan(approval_id)
        _record_task_event("development.plan_capability_issued", {
            "approval_id": approval_id,
            "plan_digest": approval.plan_digest,
            "capability_id_digest": hashlib.sha256(capability_id.encode("utf-8")).hexdigest(),
        })
        return _text(f"The exact approved plan is active. Use capability_id={capability_id} only for its bounded operations.")
    if name == "write_project_file":
        path = str(args.get("path", ""))
        capability_id = args.get("capability_id")
        if capability_id is not None:
            content = args.get("content")
            if not isinstance(content, str):
                return _text("content must be UTF-8 text", True)
            adapter = _capability_adapter()
            try:
                authorization = adapter.authorize_write(
                    capability_id, op_id=uuid.uuid4().hex, rel_path=path, content=content,
                )
                _record_task_event("development.operation_started", {"operation": "write_file"})
                write_started_ns = time.perf_counter_ns()
                receipt = workspace.write_text(path, content)
            except CapabilityError as exc:
                return _text(f"Development capability refused this write ({exc.code}).", True)
            _record_task_event("development.file_written", {
                "path": path, "bytes": receipt["bytes"], "sha256": receipt["sha256"],
                "plan_target": authorization["target"],
                "duration_ms": round((time.perf_counter_ns() - write_started_ns) / 1_000_000, 3),
            })
            _audit("capability_write", path=path, bytes=receipt["bytes"], sha256=receipt["sha256"])
            return _text(f"Wrote {receipt['path']} ({receipt['bytes']} bytes, sha256 {receipt['sha256'][:12]}).")
        approved = os.environ.get("JARVIS_SUPERVISOR_APPROVED_OPERATION") == "1"
        if approved:
            # Execution uses only the approved immutable identifiers; the content comes from the staged copy.
            sha = str(args.get("content_sha256", ""))
            size = args.get("size")
            if not __import__("re").fullmatch(r"[0-9a-f]{64}", sha) or not isinstance(size, int):
                return _text("approved write arguments are invalid", True)
            exact = {"path": path, "content_sha256": sha, "size": size}
            target = f"taskflow:{path}"
            _claim_approved(name, exact, target)
            workspace.resolve(path, for_write=True)  # containment is enforced again at execution
            staged = _stage_path(sha)
            if not staged.is_file():
                return _text("approved content is no longer staged", True)
            data_now = staged.read_bytes()
            if hashlib.sha256(data_now).hexdigest() != sha or len(data_now) != size:
                return _text("staged content does not match the approval", True)
            receipt = workspace.write_text(path, data_now.decode("utf-8"))
            staged.unlink(missing_ok=True)
            _audit("write", path=path, sha256=receipt["sha256"], bytes=receipt["bytes"])
            return _text(f"Wrote {receipt['path']} ({receipt['bytes']} bytes, sha256 {receipt['sha256'][:12]}).")
        content = args.get("content")
        if not isinstance(content, str):
            return _text("content must be a string", True)
        workspace.resolve(path, for_write=True)  # refuse early; the same check runs again at execution
        data = content.encode("utf-8")
        if len(data) > dw.MAX_FILE_BYTES:
            return _text("content is too large", True)
        sha = hashlib.sha256(data).hexdigest()
        target = f"taskflow:{path}"
        exact = {"path": path, "content_sha256": sha, "size": len(data)}
        _stage_path(sha).write_bytes(data)
        os.chmod(_stage_path(sha), 0o600)
        approval_id = _request_approval(name, exact, target)
        return _text(f"Waiting for exact approval of this file change (approval_id={approval_id}). Nothing was written.")
    if name == "run_project_tests":
        capability_id = args.get("capability_id")
        if capability_id is not None:
            adapter = _capability_adapter()
            try:
                argv = adapter.authorize_test(capability_id, op_id=uuid.uuid4().hex, command="unittest-tests")
            except CapabilityError as exc:
                return _text(f"Development capability refused this test run ({exc.code}).", True)
            _record_task_event("development.operation_started", {"operation": "run_tests"})
            if getattr(workspace, "is_remote", False):
                result = workspace.run_tests()
            else:
                result = dw.run_bounded(list(argv), cwd=workspace.root, timeout_s=min(600, dw.TEST_TIMEOUT_S))
                result.update(dw.parse_unittest_summary(result["output"]))
            _record_task_event("development.tests_completed", {
                "passed": result["passed"], "tests_ran": result["tests_ran"],
                "failures": result["failures"], "errors": result["errors"],
                "timed_out": result["timed_out"], "duration_s": result["duration_s"],
            })
            summary = (f"Tests: ran {result['tests_ran']}, failures {result['failures']}, errors {result['errors']}, "
                       f"passed={result['passed']}, timed_out={result['timed_out']}, duration {result['duration_s']}s.")
            return _text(summary + "\n" + result["output"][-3000:], error=not result["passed"])
        manifest = manifest_sha256(workspace)
        exact = {"command": "unittest-tests", "manifest_sha256": manifest}
        target = "taskflow:tests"
        if os.environ.get("JARVIS_SUPERVISOR_APPROVED_OPERATION") == "1":
            _claim_approved(name, exact, target)
            if manifest_sha256(workspace) != manifest:
                return _text("Project files changed after approval; the test run was refused.", True)
            result = workspace.run_tests()
            _audit("tests", passed=result["passed"], tests_ran=result["tests_ran"], failures=result["failures"],
                   errors=result["errors"], timed_out=result["timed_out"], returncode=result["returncode"])
            summary = (f"Tests: ran {result['tests_ran']}, failures {result['failures']}, errors {result['errors']}, "
                       f"passed={result['passed']}, timed_out={result['timed_out']}, duration {result['duration_s']}s.")
            return _text(summary + "\n" + result["output"][-3000:], error=not result["passed"])
        approval_id = _request_approval(name, exact, target)
        return _text(f"Waiting for exact approval to run the project tests (approval_id={approval_id}). Nothing was run.")
    if name == "consume_repair":
        adapter = _capability_adapter()
        capability_id = args.get("capability_id")
        reason = args.get("reason")
        if not isinstance(capability_id, str) or not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            return _text("A capability ID and concise repair reason are required.", True)
        try:
            attempt = adapter.consume_repair(capability_id, op_id=uuid.uuid4().hex)
        except CapabilityError as exc:
            return _text(f"Repair allowance refused ({exc.code}). Request a new bounded plan if needed.", True)
        _record_task_event("development.repair_started", {"attempt": attempt, "reason_digest": hashlib.sha256(reason.encode("utf-8")).hexdigest()})
        return _text(f"Repair attempt {attempt} of the approved budget is now available.")
    if name == "artifact_manifest":
        adapter = _capability_adapter()
        capability_id = args.get("capability_id")
        paths = args.get("paths")
        if not isinstance(capability_id, str) or not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
            return _text("A capability ID and explicit relative artifact paths are required.", True)
        _record_task_event("development.operation_started", {"operation": "artifact_manifest"})
        try:
            if getattr(workspace, "is_remote", False):
                manifest = adapter.artifact_manifest(
                    capability_id, op_id=uuid.uuid4().hex, rel_paths=paths,
                    file_reader=lambda path, max_bytes: workspace.read_bytes(path, max_bytes=max_bytes),
                )
            else:
                manifest = adapter.artifact_manifest(capability_id, op_id=uuid.uuid4().hex, rel_paths=paths)
        except CapabilityError as exc:
            return _text(f"Artifact collection refused ({exc.code}).", True)
        _record_task_event("development.artifacts_collected", {
            "files": len(manifest["files"]), "bytes": manifest["total_bytes"],
            "manifest_sha256": manifest["manifest_sha256"],
        })
        return _text(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
    if name == "export_project_artifacts":
        adapter = _capability_adapter()
        capability_id = args.get("capability_id")
        paths = args.get("paths")
        if not isinstance(capability_id, str) or not isinstance(paths, list) or not paths or any(not isinstance(path, str) for path in paths):
            return _text("A capability ID and explicit relative artifact paths are required.", True)
        if not getattr(workspace, "is_remote", False):
            return _text("Artifact delivery is available only from the isolated VM workspace.", True)
        export_started_ns = time.perf_counter_ns()
        _record_task_event("development.artifact_export_started", {"files_requested": len(paths)})
        try:
            export = adapter.artifact_export(
                capability_id, op_id=uuid.uuid4().hex, rel_paths=paths,
                file_reader=lambda path, max_bytes: workspace.read_bytes(path, max_bytes=max_bytes),
            )
            _task_id, _source, _scope = _bound_task()
            _task, _link, owner_device = adapter._task_binding()
            with _artifact_store() as artifacts:
                artifact = artifacts.create_bundle(task_id=_task_id, device_id=owner_device, export=export)
        except CapabilityError as exc:
            _record_task_event("development.artifact_export_refused", {"error_code": exc.code})
            return _text(f"Artifact export refused ({exc.code}).", True)
        except Exception as exc:
            _record_task_event("development.artifact_export_failed", {"error_type": type(exc).__name__})
            return _text("Artifact packaging failed; no download was published.", True)
        _record_task_event("development.artifact_export_completed", {
            "artifact_id": artifact.artifact_id, "archive_sha256": artifact.archive_sha256,
            "size_bytes": artifact.size_bytes, "manifest_sha256": artifact.manifest_sha256,
            "duration_ms": round((time.perf_counter_ns() - export_started_ns) / 1_000_000, 3),
        })
        return _text(json.dumps(artifact.to_wire(), ensure_ascii=False, separators=(",", ":")))
    if name == "export_project_patch":
        capability_id = args.get("capability_id")
        if not isinstance(capability_id, str) or not getattr(workspace, "is_remote", False):
            return _text("Patch export requires an active capability and the isolated VM workspace.", True)
        adapter = _capability_adapter()
        task_id, _, _ = _bound_task()
        try:
            from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
            registry = WorkspaceRegistry(_store())
            patch = registry.build_patch(
                task_id, adapter.user_id,
                lambda path, max_bytes: workspace.read_bytes(path, max_bytes=max_bytes),
            )
            changed = sorted(patch["_contents"])
            if not changed:
                return _text(json.dumps({"changed": False, "workspace_id": patch["workspace_id"]}, separators=(",", ":")))
            # Consume the approved artifact-export quota and re-read each changed file
            # through the bounded VM reader before persisting the patch for review.
            export = adapter.artifact_export(
                capability_id, op_id=uuid.uuid4().hex, rel_paths=changed,
                file_reader=lambda path, max_bytes: workspace.read_bytes(path, max_bytes=max_bytes),
            )
            _task_id, _source, owner_device = adapter._task_binding()
            with _artifact_store() as artifacts:
                artifact = artifacts.create_bundle(
                    task_id=task_id, device_id=owner_device, export=export
                )
            _record_task_event("development.artifact_export_completed", {
                "artifact_id": artifact.artifact_id,
                "archive_sha256": artifact.archive_sha256,
                "size_bytes": artifact.size_bytes,
                "manifest_sha256": artifact.manifest_sha256,
            })
            if adapter.allows_task_scoped_patch_import(
                capability_id,
                changed,
                workspace_id=patch["workspace_id"],
                patch_sha256=patch["patch_sha256"],
            ):
                imported = registry.apply_task_scoped_patch(
                    task_id,
                    adapter.user_id,
                    patch,
                    capability_store=adapter.capability_store,
                    capability_id=capability_id,
                )
                _record_task_event("development.patch_imported_with_task_scope", {
                    "patch_id": patch["patch_id"],
                    "patch_sha256": patch["patch_sha256"],
                    "workspace_id": patch["workspace_id"],
                    "files": changed,
                })
                return _text(json.dumps({
                    "changed": True,
                    "status": "imported_with_task_scope",
                    "patch_id": patch["patch_id"],
                    "patch_sha256": patch["patch_sha256"],
                    "files": patch["files"],
                    "unified_diff": patch["patch"],
                    "artifact": artifact.to_wire(),
                    "import": imported,
                }, ensure_ascii=False, separators=(",", ":")))
            approval_id, digest = registry.request_patch_approval(task_id, adapter.user_id, patch)
            _record_task_event("development.patch_approval_requested", {
                "approval_id": approval_id, "patch_id": patch["patch_id"],
                "patch_sha256": patch["patch_sha256"], "files": changed,
                "artifact_id": artifact.artifact_id,
                "archive_sha256": artifact.archive_sha256,
            })
            return _text(json.dumps({
                "changed": True, "workspace_id": patch["workspace_id"],
                "patch_id": patch["patch_id"], "patch_sha256": patch["patch_sha256"],
                "files": patch["files"], "unified_diff": patch["patch"],
                "approval_id": approval_id, "operation_digest": digest,
                "artifact": artifact.to_wire(),
                "status": "waiting_for_owner_approval",
            }, ensure_ascii=False, separators=(",", ":")))
        except CapabilityError as exc:
            return _text(f"Patch export refused ({exc.code}).", True)
    if name == "import_project_patch":
        required = {"patch_id", "workspace_id", "patch_sha256"}
        if set(args) != required or any(not isinstance(args.get(key), str) for key in required):
            return _text("Patch import identity is invalid.", True)
        target = f"workspace:{args['workspace_id']}:patch:{args['patch_sha256']}"
        try:
            _claim_approved(name, args, target)
            task_id, _, _ = _bound_task()
            task = _store().get_task(task_id) or {}
            owner = json.loads(task.get("recovery_json") or "{}").get("owner_actor", "")
            from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
            result = WorkspaceRegistry(_store()).apply_approved_patch(
                task_id, owner, args, approval_id=os.environ.get("JARVIS_SUPERVISOR_APPROVAL_ID", ""),
            )
            return _text(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        except CapabilityError as exc:
            return _text(f"Patch import refused ({exc.code}).", True)
    return _text(f"Unknown tool: {name}", True)


def handle(message: dict[str, Any]):
    method, rid = message.get("method"), message.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                                                          "serverInfo": {"name": "jarvis-dev", "version": "0.1.0"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = message.get("params") or {}
        tool_name = str(params.get("name", "")) if isinstance(params, dict) else ""
        operation_started_ns = time.perf_counter_ns()
        safe_tool_name = tool_name if tool_name in {tool.get("name") for tool in TOOLS} else "unknown"
        try:
            _bound_task()
            result = call_tool(tool_name, params.get("arguments") or {})
        except CapabilityError as exc:
            try:
                _record_task_event("development.authorization_refused", {
                    "tool": tool_name, "error_code": exc.code, "reason": exc.message,
                })
                _audit("authorization_refused", tool=tool_name, error_code=exc.code, reason=exc.message)
            except Exception:
                pass
            result = _text(f"Refused: {exc.code}: {exc.message}", True)
        except (PermissionError, dw.WorkspaceError) as exc:
            result = _text(f"Refused: {exc}", True)
        except Exception as exc:  # never leak internals; the type is enough for the audit trail
            try:
                _record_task_event("development.tool_failed", {
                    "tool": tool_name, "error_type": type(exc).__name__,
                })
                _audit("tool_failed", tool=tool_name, error_type=type(exc).__name__)
            except Exception:
                pass
            result = _text(f"Development tool failed: {type(exc).__name__}", True)
        try:
            _record_task_event("development.tool_performance", {
                "tool": safe_tool_name,
                "duration_ms": round((time.perf_counter_ns() - operation_started_ns) / 1_000_000, 3),
                "success": not bool(result.get("isError")),
                "remote_worker": os.environ.get("JARVIS_DEV_EXECUTION_MODE") == "vm",
            })
        except Exception:
            pass
        return {"jsonrpc": "2.0", "id": rid, "result": result}
    if rid is not None:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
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
