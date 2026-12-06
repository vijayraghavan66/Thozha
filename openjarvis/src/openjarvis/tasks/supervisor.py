"""Durable task lifecycle and exact-operation approvals.

Approval decisions are bound to the operation name, target, and canonical
argument digest. The tool executor consumes the decision atomically exactly
once; model-authored labels and approval IDs in tool arguments are ignored.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from openjarvis.core.paths import get_config_dir
from openjarvis.tasks.research_evidence import repository_source_evidence

TASK_STATES = {"CREATED", "PLANNING", "RUNNING", "VERIFYING", "WAITING_APPROVAL", "PAUSED", "COMPLETED", "FAILED", "REJECTED", "CANCELLED"}
ACTIVE_STATES = {"PLANNING", "RUNNING", "VERIFYING"}
# Aliases t/r are shared by owner-scoped queries. Link ownership must agree in
# both durable rows. Server-created review/goal tasks have no Link execution
# record; only their explicit device owner can see or decide their approvals.
# CASE protects malformed legacy JSON, which remains admin-only.
_TASK_DEVICE_OWNER_SQL = """
CASE WHEN json_valid(t.recovery_json) THEN
  CASE
    WHEN json_extract(t.recovery_json, '$.source')='jarvis_link'
      AND json_extract(t.recovery_json, '$.owner_actor')=r.owner_actor
    THEN r.owner_actor
    WHEN r.task_id IS NULL
      AND json_extract(t.recovery_json, '$.source') IN ('agent_chat','revenue')
    THEN json_extract(t.recovery_json, '$.owner_actor')
  END
END
"""
LINK_SCOPE_CAPABILITIES = {
    # Restricted development scope: bounded project files and the fixed test runner only, inside one
    # allowlisted workspace. Granted only to allowlisted companion devices by the Link host.
    "development": frozenset({"file:read", "file:write", "code:execute", "tool:invoke"}),
    # The Link owner may delegate bounded context-only or public-research work.
    "read_only": frozenset({"file:read", "agent:spawn"}),
    "read_only_research": frozenset({"file:read", "agent:spawn", "network:fetch"}),
    # Context-only children have no tool or filesystem capability.
    "child_read_only": frozenset(),
    # Research children can use one fixed public GitHub reader bound to URLs
    # inherited as a strict subset of the owner's explicit task scope.
    "research_child": frozenset({"network:fetch"}),
    # Verification children independently re-read only the same owner-scoped
    # public GitHub sources; they cannot edit code or execute project tests.
    "verification_child": frozenset({"network:fetch"}),
    # Internal roles receive a separate, bounded lease from an already active
    # development plan. Neither can import host patches, approve, or delegate.
    "coding_child": frozenset({"file:read", "file:write", "code:execute"}),
    "code_verification_child": frozenset({"file:read", "code:execute"}),
    "computer_child": frozenset({"tool:invoke"}),
    # Narrow, read-only Mac diagnostics. This remains distinct from assistant
    # control scope so version/uptime probes cannot discover screen or control tools.
    "mac_read": frozenset({"file:read", "tool:read"}),
    "web_research": frozenset({"network:fetch", "file:read"}),
    "desktop_observation": frozenset({"file:read"}),
    # The assistant may request a bounded Mac MCP action, but the Codex bridge
    # turns every state-changing call into an exact supervisor approval.
    "assistant": frozenset({"file:read", "tool:invoke"}),
}
LINK_TASK_SCOPES = frozenset({
    "read_only", "read_only_research", "child_read_only", "research_child",
    "verification_child", "coding_child", "code_verification_child", "computer_child",
    "mac_read", "assistant", "development"
})
MAX_CHILD_TASK_FANOUT = 3
MAX_CHILD_TASK_DEPTH = 1


def is_link_scope(scope) -> bool:
    """A Link task scope is exactly one known scope name in a list (the server-bound form)."""
    return isinstance(scope, list) and len(scope) == 1 and scope[0] in LINK_TASK_SCOPES
_TRANSITIONS = {
    "CREATED": {"PLANNING", "RUNNING", "CANCELLED", "FAILED"},
    "PLANNING": {"RUNNING", "WAITING_APPROVAL", "FAILED", "CANCELLED", "PAUSED"},
    "RUNNING": {"VERIFYING", "WAITING_APPROVAL", "FAILED", "CANCELLED", "PAUSED"},
    "VERIFYING": {"RUNNING", "WAITING_APPROVAL", "COMPLETED", "FAILED", "CANCELLED", "PAUSED"},
    "WAITING_APPROVAL": {"RUNNING", "PAUSED", "FAILED", "REJECTED", "CANCELLED"},
    "PAUSED": {"PLANNING", "RUNNING", "CANCELLED", "FAILED", "REJECTED"},
    "COMPLETED": set(), "FAILED": {"PLANNING"}, "REJECTED": set(), "CANCELLED": set(),
}
APPROVAL_PENDING = "PENDING"
APPROVAL_APPROVED = "APPROVED"
APPROVAL_REJECTED = "REJECTED"
APPROVAL_EXPIRED = "EXPIRED"
APPROVAL_CONSUMED = "CONSUMED"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# Full assistant answers are stored unmodified up to this many UTF-8 bytes. Beyond it the text is cut at a
# character boundary and the cut is stated in the text itself, so a long answer is never silently shortened.
MAX_RESULT_TEXT_BYTES = 256 * 1024
RESULT_TEXT_CUT_NOTICE = "\n\n[Jarvis stopped this answer at 256 KiB on the Mac. The rest was not stored.]"
MAX_LINK_CONVERSATION_MESSAGE_CHARS = 12_000
MAX_LINK_TITLE_CHARS = 72
_LINK_TITLE_STOP_WORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "before", "by", "can", "could",
    "do", "does", "for", "from", "help", "how", "i", "if", "in", "into",
    "is", "it", "me", "my", "of", "on", "or", "our", "please", "should",
    "missing", "task", "that", "the", "their", "this", "to", "us", "we", "what", "when",
    "where", "which", "who", "why", "with", "would", "you", "your",
})
_LINK_TITLE_GENERIC_WORDS = frozenset({"project", "request", "task", "feature", "thing"})
_LINK_TITLE_ACTIONS = frozenset({
    "add", "build", "check", "create", "explain", "fix", "implement", "list",
    "make", "open", "repair", "review", "run", "show", "summarize", "update",
    "verify", "write",
})
_LINK_TITLE_PRIMARY_ACTIONS = frozenset({"add", "build", "create", "fix", "implement", "make", "repair", "write"})


def link_task_title(objective: str) -> str:
    """Create a short deterministic title without retaining a raw prompt or path.

    Titles are a UI label, not an execution instruction. The complete objective is
    separately protected in the existing owner-bound task store.
    """
    if not isinstance(objective, str):
        return "New request"
    text = re.sub(r"[\x00-\x1f\x7f]", " ", objective).strip()
    text = re.sub(r"(?i)^\s*/task\b\s*", "", text)
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    # File paths and code identifiers are not useful conversation titles and may
    # contain host-specific directory names.
    text = re.sub(r"(?<![A-Za-z0-9])(?:/[A-Za-z0-9_.-]+)+/?", " ", text)
    text = re.sub(r"\b[A-Za-z0-9_.-]+\.(?:py|kt|java|json|md|txt|yaml|yml|toml|sh)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:api[_-]?key|token|password|secret)\s*[:=]\s*\S+", " ", text, flags=re.IGNORECASE)

    clauses = [part.strip(" \t-—") for part in re.split(r"[.!?;,\n]+", text) if part.strip()]
    best_tokens: list[str] = []
    best_score = -1.0
    for clause in clauses[:12]:
        raw_tokens = re.findall(r"[\w][\w'’+#-]*", clause, flags=re.UNICODE)
        tokens = [token for token in raw_tokens if token.casefold() not in _LINK_TITLE_STOP_WORDS]
        if not tokens:
            continue
        meaningful = [token for token in tokens if token.casefold() not in _LINK_TITLE_GENERIC_WORDS]
        if not meaningful:
            meaningful = tokens
        first_word = meaningful[0].casefold()
        if first_word in _LINK_TITLE_PRIMARY_ACTIONS:
            action_score = 2.25
        elif first_word in _LINK_TITLE_ACTIONS:
            action_score = 0.75
        else:
            action_score = 0
        score = min(len(meaningful), 7) + action_score
        # Prefer a specific short follow-up clause over a generic "build a project" lead-in.
        score += 0.25 * min(sum(token.casefold() not in _LINK_TITLE_ACTIONS for token in meaningful), 4)
        if score > best_score:
            best_score = score
            best_tokens = meaningful[:7]

    if not best_tokens:
        return "New request"
    title = " ".join(best_tokens).strip(" -—'’")
    if not title:
        return "New request"
    title = title[0].upper() + title[1:]
    if len(title) > MAX_LINK_TITLE_CHARS:
        title = title[: MAX_LINK_TITLE_CHARS - 1].rsplit(" ", 1)[0].rstrip(" -—") or title[: MAX_LINK_TITLE_CHARS - 1]
        title += "…"
    return title
MAX_LINK_CONVERSATION_MESSAGES = 100


def bounded_result_text(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_RESULT_TEXT_BYTES:
        return text
    budget = MAX_RESULT_TEXT_BYTES - len(RESULT_TEXT_CUT_NOTICE.encode("utf-8"))
    kept = encoded[:budget].decode("utf-8", errors="ignore")
    return kept + RESULT_TEXT_CUT_NOTICE


def _synthesis_evidence_text(value: Any, *, limit: int = 8_000) -> str:
    """Bound and redact child/draft text before passing it to a synthesis turn."""
    text = str(value or "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    text = re.sub(
        r"(?i)\b(?:password|passcode|secret|token|api[_ -]?key|access[_ -]?token|"
        r"authorization|cookie)\s*(?:is|=|:|#)\s*[^\s,;]{4,}",
        "[credential redacted]",
        text,
    )
    text = re.sub(
        r"(?i)\b(?:one[- ]time password|otp|upi\s*pin|pin)\s*[:=]?\s*\d{4,8}\b",
        "[credential redacted]",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{8,}", "Bearer [redacted]", text)
    text = re.sub(r"\b(?:sk|ojd|ghp|xox[baprs])-[-A-Za-z0-9_]{8,}\b", "[token redacted]", text)
    text = re.sub(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "[email redacted]", text, flags=re.I)
    text = re.sub(r"(?<!\d)\+?\d[\d .()-]{7,}\d(?!\d)", "[number redacted]", text)
    text = re.sub(
        r"(?<![\w])/(?:Users|private|tmp|var|home)/[^\s,;!?]+",
        "[path redacted]",
        text,
    )
    text = re.sub(r"(?i)(https?://[^\s?#]+)\?[^\s#]+", r"\1?[query redacted]", text)
    return text[:limit]


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _valid_synthesis_child_scope(scope_json: str, capabilities_json: str, parent_scope: str) -> bool:
    """Check the exact child role and capability set before including its evidence."""
    try:
        scope = json.loads(scope_json)
        capabilities = json.loads(capabilities_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return False
    if scope == ["child_read_only"]:
        expected = LINK_SCOPE_CAPABILITIES["child_read_only"]
    elif scope in (["research_child"], ["verification_child"]) and parent_scope == "read_only_research":
        expected = LINK_SCOPE_CAPABILITIES[scope[0]]
    elif scope in (["coding_child"], ["code_verification_child"]) and parent_scope == "development":
        expected = LINK_SCOPE_CAPABILITIES[scope[0]]
    elif scope == ["computer_child"] and parent_scope == "assistant":
        expected = LINK_SCOPE_CAPABILITIES["computer_child"]
    else:
        return False
    return capabilities == sorted(expected)


def operation_digest(operation: str, target: str, arguments: dict[str, Any]) -> str:
    body = canonical_json({"operation": operation, "target": target, "arguments": arguments})
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _display_args(args: Any) -> Any:
    secret_key = re.compile(r"(password|secret|token|api.?key|credential|authorization|cookie)", re.I)
    if isinstance(args, dict):
        return {k: ("[redacted]" if secret_key.search(str(k)) else _display_args(v)) for k, v in args.items()}
    if isinstance(args, list):
        return [_display_args(v) for v in args]
    return args


def _target(tool: str, args: dict[str, Any]) -> str:
    for key in ("target", "path", "file_path", "url", "recipient", "app", "name", "working_dir"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:500]
    if tool == "shell_exec":
        return str(args.get("working_dir") or "current working directory")[:500]
    return tool


_SAFE_READONLY_BINARIES = {
    # Require PATH resolution to one of the expected system binaries; basename
    # matching alone would let ./git or /tmp/diskutil inherit a safe verdict.
    "df": ("/bin/df", "/usr/bin/df"),
    "pwd": ("/bin/pwd", "/usr/bin/pwd"),
    "ls": ("/bin/ls", "/usr/bin/ls"),
    "stat": ("/usr/bin/stat", "/bin/stat"),
    "du": ("/usr/bin/du", "/bin/du"),
    "whoami": ("/usr/bin/whoami", "/bin/whoami"),
    "uname": ("/usr/bin/uname", "/bin/uname"),
    "system_profiler": ("/usr/sbin/system_profiler",),
    "diskutil": ("/usr/sbin/diskutil",),
    "date": ("/bin/date", "/usr/bin/date"),
}


def _trusted_readonly_executable(token: str) -> bool:
    expected = _SAFE_READONLY_BINARIES.get(token)
    if not expected or "/" in token or "\\" in token:
        return False
    resolved = shutil.which(token)
    if not resolved:
        return False
    try:
        actual = Path(resolved).resolve(strict=True)
        expected_paths = {
            Path(path).resolve(strict=True) for path in expected if Path(path).exists()
        }
    except (OSError, RuntimeError):
        return False
    return actual in expected_paths


def requires_approval(tool: str, args: dict[str, Any], declared: bool = False) -> bool:
    """Classify from the registered tool and actual parameters, never its label."""
    if not isinstance(tool, str) or not isinstance(args, dict):
        return True
    name = tool.lower()
    # Read-only shell operations are safe by command semantics even though the
    # generic shell tool is marked confirmation-required. Never trust a
    # model-authored "safe" flag; inspect the actual parsed command instead.
    if name in {"file_write", "apply_patch", "git_commit", "git_push", "browser_click", "browser_type", "open_app", "shell_exec"}:
        if name == "shell_exec":
            command = args.get("command", "")
            # The shell tool is invoked with shell=True, so recognizing only
            # the first parsed word is unsafe: `df -h; rm ...` and
            # `df -h $(...)` both begin with an apparently read-only binary.
            # Conservatively require a single simple command before applying
            # the read-only executable allowlist. False positives merely ask
            # for approval.
            if not isinstance(command, str) or any(
                marker in command for marker in (";", "&", "|", ">", "<", "`", "$")
            ) or "\n" in command or "\r" in command:
                return True
            try:
                parts = shlex.split(command) if isinstance(command, str) else []
            except ValueError:
                return True
            if not parts:
                return True
            executable = parts[0]
            # Generic Git invokes repository-controlled pagers, fsmonitor and
            # external diff hooks. Use typed, separately reviewed Git adapters.
            if executable == "git":
                return True
            if not _trusted_readonly_executable(executable):
                return True
            if executable == "diskutil":
                if len(parts) == 2 and parts[1] == "list":
                    return False
                if (
                    len(parts) == 3
                    and parts[1] == "info"
                    and re.fullmatch(r"disk[0-9]+(?:s[0-9]+)?", parts[2])
                ):
                    return False
                return True
            if executable == "date":
                return len(parts) != 1
            if executable in _SAFE_READONLY_BINARIES:
                return False
            return True
        return True
    if declared:
        return True
    if name in {"http_request", "webhook_send"}:
        return str(args.get("method", "GET")).upper() not in {"GET", "HEAD", "OPTIONS"}
    if any(word in name for word in ("send_email", "send_message", "delete", "purchase", "payment", "transfer", "publish", "submit", "post_message")):
        return True
    return False


@dataclass(frozen=True)
class TaskContext:
    task_id: str
    approval_id: str | None = None
    source: str = ""
    scope: str = ""
    allowed_capabilities: frozenset[str] | None = None

_CURRENT: contextvars.ContextVar[TaskContext | None] = contextvars.ContextVar("jarvis_task_context", default=None)

@contextmanager
def bind_task(
    task_id: str,
    approval_id: str | None = None,
    *,
    source: str = "",
    scope: str = "",
    allowed_capabilities: frozenset[str] | None = None,
) -> Iterator[None]:
    token = _CURRENT.set(TaskContext(task_id, approval_id, source, scope, allowed_capabilities))
    try:
        yield
    finally:
        _CURRENT.reset(token)


def current_task_context() -> TaskContext | None:
    return _CURRENT.get()


def operation_target(tool: str, args: dict[str, Any]) -> str:
    """Return the canonical resource identifier used by the approval digest."""
    return _target(tool, args)


_STORE_LOCK = threading.Lock()
_STORE_INSTANCE: "SupervisorStore | None" = None


def get_supervisor_store() -> "SupervisorStore":
    """Return one process-wide store so constructing executors is not recovery."""
    global _STORE_INSTANCE
    with _STORE_LOCK:
        if _STORE_INSTANCE is None:
            _STORE_INSTANCE = SupervisorStore()
        return _STORE_INSTANCE


class SupervisorStore:
    def __init__(self, db_path: str | None = None, *, run_recovery: bool = True) -> None:
        self.db_path = str(db_path or (get_config_dir() / "supervisor.db"))
        Path(self.db_path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA busy_timeout=30000")
        self._create_schema()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        if run_recovery:
            self.recover_after_restart()

    def _create_schema(self) -> None:
        with self._lock:
            self._db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks(
              id TEXT PRIMARY KEY, request_digest TEXT NOT NULL, state TEXT NOT NULL,
              current_step TEXT NOT NULL DEFAULT '', capabilities_json TEXT NOT NULL DEFAULT '[]',
              recovery_json TEXT NOT NULL DEFAULT '{}', verification_json TEXT NOT NULL DEFAULT '{}',
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_error TEXT
            );
            CREATE TABLE IF NOT EXISTS task_events(
              seq INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
              task_seq INTEGER,
              event_type TEXT NOT NULL, created_at TEXT NOT NULL, payload_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operation_approvals(
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
              operation TEXT NOT NULL, target TEXT NOT NULL, args_digest TEXT NOT NULL,
              safe_args_json TEXT NOT NULL, arguments_json TEXT NOT NULL DEFAULT '{}', reason TEXT NOT NULL, status TEXT NOT NULL,
              created_at TEXT NOT NULL, expires_at TEXT NOT NULL, decided_at TEXT,
              decided_by TEXT, decision_nonce TEXT, consumed_at TEXT, last_error TEXT
            );
            CREATE TABLE IF NOT EXISTS fast_command_requests(
              request_id TEXT PRIMARY KEY, requester TEXT NOT NULL,
              command TEXT NOT NULL, target TEXT NOT NULL, state TEXT NOT NULL,
              executed INTEGER NOT NULL DEFAULT 0, success INTEGER NOT NULL DEFAULT 0,
              summary TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS link_task_runs(
              task_id TEXT PRIMARY KEY REFERENCES tasks(id), idempotency_key TEXT NOT NULL UNIQUE,
              objective_digest TEXT NOT NULL, scope TEXT NOT NULL, scope_digest TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
              title TEXT NOT NULL DEFAULT '', objective_text TEXT, result_digest TEXT, result_summary TEXT, created_at TEXT NOT NULL,
              conversation_id TEXT NOT NULL DEFAULT '', owner_actor TEXT NOT NULL DEFAULT '',
              started_at TEXT, completed_at TEXT, last_error TEXT,
              parent_task_id TEXT REFERENCES tasks(id)
            );
            CREATE TABLE IF NOT EXISTS link_task_syntheses(
              task_id TEXT PRIMARY KEY REFERENCES link_task_runs(task_id) ON DELETE CASCADE,
              state TEXT NOT NULL CHECK(state IN ('WAITING_CHILDREN','RUNNING','COMPLETED','FAILED','CANCELLED','PAUSED')),
              provisional_result_text TEXT NOT NULL,
              conversation_user_text TEXT NOT NULL DEFAULT '',
              attempts INTEGER NOT NULL DEFAULT 0,
              deadline_at TEXT NOT NULL,
              last_error TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS development_child_grants(
              task_id TEXT PRIMARY KEY REFERENCES tasks(id),
              lease_id TEXT NOT NULL UNIQUE, parent_task_id TEXT NOT NULL REFERENCES tasks(id),
              owner_actor TEXT NOT NULL, role TEXT NOT NULL, parent_capability_id TEXT NOT NULL,
              dependency_task_id TEXT REFERENCES tasks(id), ready INTEGER NOT NULL DEFAULT 0,
              max_writes INTEGER NOT NULL, max_tests INTEGER NOT NULL,
              writes INTEGER NOT NULL DEFAULT 0, test_runs INTEGER NOT NULL DEFAULT 0,
              repair_needed INTEGER NOT NULL DEFAULT 0,
              source_digest TEXT NOT NULL, candidate_json TEXT, candidate_digest TEXT,
              verification_json TEXT, created_at TEXT NOT NULL,
              UNIQUE(parent_task_id,role)
            );
            CREATE TABLE IF NOT EXISTS development_child_writes(
              task_id TEXT NOT NULL REFERENCES tasks(id), path TEXT NOT NULL,
              sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL,
              PRIMARY KEY(task_id,path)
            );
            CREATE TABLE IF NOT EXISTS development_child_deliveries(
              parent_task_id TEXT PRIMARY KEY REFERENCES tasks(id),
              state TEXT NOT NULL, result_json TEXT, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS link_conversations(
              owner_actor TEXT NOT NULL, conversation_id TEXT NOT NULL,
              title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              PRIMARY KEY(owner_actor,conversation_id)
            );
            CREATE TABLE IF NOT EXISTS link_conversation_messages(
              seq INTEGER PRIMARY KEY AUTOINCREMENT,
              owner_actor TEXT NOT NULL, conversation_id TEXT NOT NULL,
              idempotency_key TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','assistant')),
              content TEXT NOT NULL, created_at TEXT NOT NULL,
              UNIQUE(owner_actor,conversation_id,idempotency_key,role)
            );
            CREATE TABLE IF NOT EXISTS mcp_approval_dispatches(
              approval_id TEXT PRIMARY KEY REFERENCES operation_approvals(id),
              task_id TEXT NOT NULL REFERENCES tasks(id), operation TEXT NOT NULL,
              target TEXT NOT NULL, args_digest TEXT NOT NULL, claimed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS task_process_cleanup(
              task_id TEXT PRIMARY KEY REFERENCES tasks(id),
              state TEXT NOT NULL CHECK(state IN ('PENDING','CONFIRMED')),
              attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS device_pairings(
              id TEXT PRIMARY KEY, challenge TEXT NOT NULL, created_at TEXT NOT NULL,
              expires_at TEXT NOT NULL, used_at TEXT,
              status TEXT NOT NULL DEFAULT 'INVITED', device_name TEXT NOT NULL DEFAULT '',
              public_key_b64 TEXT, device_fingerprint TEXT, requested_at TEXT,
              confirmed_at TEXT, claim_challenge TEXT, claim_expires_at TEXT,
              claim_used_at TEXT, device_id TEXT, web_owner_id TEXT
            );
            CREATE TABLE IF NOT EXISTS paired_devices(
              id TEXT PRIMARY KEY, public_key_b64 TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
              created_at TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT,
              device_name TEXT NOT NULL DEFAULT 'Android companion'
            );
            CREATE TABLE IF NOT EXISTS web_device_mappings(
              web_owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
              pairing_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
              PRIMARY KEY(web_owner_id,device_id)
            );
            CREATE TABLE IF NOT EXISTS web_local_owner_devices(
              web_owner_id TEXT PRIMARY KEY, device_id TEXT NOT NULL UNIQUE,
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state, updated_at);
            CREATE INDEX IF NOT EXISTS idx_approvals_task ON operation_approvals(task_id, status, created_at);
            CREATE INDEX IF NOT EXISTS idx_link_conversation_messages ON link_conversation_messages(owner_actor,conversation_id,seq);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_approval_decision_nonce ON operation_approvals(decision_nonce) WHERE decision_nonce IS NOT NULL;
            """)
            columns = {row["name"] for row in self._db.execute("PRAGMA table_info(operation_approvals)")}
            event_columns = {row["name"] for row in self._db.execute("PRAGMA table_info(task_events)")}
            if "task_seq" not in event_columns:
                self._db.execute("ALTER TABLE task_events ADD COLUMN task_seq INTEGER")
                self._db.execute(
                    "UPDATE task_events AS event SET task_seq=(SELECT COUNT(*) FROM task_events AS prior "
                    "WHERE prior.task_id=event.task_id AND prior.seq<=event.seq)"
                )
            self._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_task_events_task_sequence ON task_events(task_id,task_seq)")
            if "arguments_json" not in columns:
                self._db.execute("ALTER TABLE operation_approvals ADD COLUMN arguments_json TEXT NOT NULL DEFAULT '{}'")
            link_columns = {row["name"] for row in self._db.execute("PRAGMA table_info(link_task_runs)")}
            if link_columns and "scope_digest" not in link_columns:
                self._db.execute("ALTER TABLE link_task_runs ADD COLUMN scope_digest TEXT NOT NULL DEFAULT ''")
            if link_columns and "objective_text" not in link_columns:
                self._db.execute("ALTER TABLE link_task_runs ADD COLUMN objective_text TEXT")
            if link_columns and "result_text" not in link_columns:
                # Canonical full answer. result_summary stays a 1000-character preview for Activity cards.
                self._db.execute("ALTER TABLE link_task_runs ADD COLUMN result_text TEXT")
            if link_columns and "conversation_id" not in link_columns:
                self._db.execute("ALTER TABLE link_task_runs ADD COLUMN conversation_id TEXT NOT NULL DEFAULT ''")
            if link_columns and "owner_actor" not in link_columns:
                self._db.execute("ALTER TABLE link_task_runs ADD COLUMN owner_actor TEXT NOT NULL DEFAULT ''")
            if link_columns and "title" not in link_columns:
                self._db.execute("ALTER TABLE link_task_runs ADD COLUMN title TEXT NOT NULL DEFAULT ''")
            if link_columns and "parent_task_id" not in link_columns:
                self._db.execute("ALTER TABLE link_task_runs ADD COLUMN parent_task_id TEXT REFERENCES tasks(id)")
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS idx_link_task_parent ON link_task_runs(parent_task_id,created_at)"
            )
            legacy_link_rows = self._db.execute(
                "SELECT task_id,title,objective_text,created_at,conversation_id,owner_actor "
                "FROM link_task_runs WHERE title='' ORDER BY created_at ASC"
            ).fetchall()
            for link_row in legacy_link_rows:
                task_id = str(link_row["task_id"])
                task_title = link_task_title(str(link_row["objective_text"] or ""))
                conversation_title = task_title
                owner = str(link_row["owner_actor"] or "")
                conversation_id = str(link_row["conversation_id"] or "")
                if owner and conversation_id:
                    conversation = self._db.execute(
                        "SELECT title FROM link_conversations WHERE owner_actor=? AND conversation_id=?",
                        (owner, conversation_id),
                    ).fetchone()
                    if conversation is not None:
                        conversation_title = str(conversation["title"] or task_title)
                    else:
                        first_turn = self._db.execute(
                            "SELECT content FROM link_conversation_messages WHERE owner_actor=? AND conversation_id=? AND role='user' ORDER BY seq LIMIT 1",
                            (owner, conversation_id),
                        ).fetchone()
                        if first_turn:
                            conversation_title = link_task_title(str(first_turn["content"]))
                        self._db.execute(
                            "INSERT OR IGNORE INTO link_conversations(owner_actor,conversation_id,title,created_at,updated_at) VALUES(?,?,?,?,?)",
                            (owner, conversation_id, conversation_title, link_row["created_at"], link_row["created_at"]),
                        )
                self._db.execute("UPDATE link_task_runs SET title=? WHERE task_id=?", (task_title, task_id))
                task_row = self._db.execute("SELECT recovery_json FROM tasks WHERE id=?", (task_id,)).fetchone()
                if task_row:
                    try:
                        metadata = json.loads(task_row["recovery_json"] or "{}")
                    except (TypeError, json.JSONDecodeError):
                        metadata = {}
                    metadata.setdefault("title", task_title)
                    if conversation_id:
                        metadata.setdefault("conversation_title", conversation_title)
                    self._db.execute(
                        "UPDATE tasks SET recovery_json=? WHERE id=?",
                        (canonical_json(metadata), task_id),
                    )
            pairing_columns = {row["name"] for row in self._db.execute("PRAGMA table_info(device_pairings)")}
            pairing_migrations = {
                "status": "TEXT NOT NULL DEFAULT 'INVITED'",
                "device_name": "TEXT NOT NULL DEFAULT ''",
                "public_key_b64": "TEXT",
                "device_fingerprint": "TEXT",
                "requested_at": "TEXT",
                "confirmed_at": "TEXT",
                "claim_challenge": "TEXT",
                "claim_expires_at": "TEXT",
                "claim_used_at": "TEXT",
                "device_id": "TEXT",
                "web_owner_id": "TEXT",
            }
            for name, definition in pairing_migrations.items():
                if name not in pairing_columns:
                    self._db.execute(f"ALTER TABLE device_pairings ADD COLUMN {name} {definition}")
            device_columns = {row["name"] for row in self._db.execute("PRAGMA table_info(paired_devices)")}
            if "device_name" not in device_columns:
                self._db.execute("ALTER TABLE paired_devices ADD COLUMN device_name TEXT NOT NULL DEFAULT 'Android companion'")
            self._db.commit()

    @contextmanager
    def _tx(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    def _event(self, db: sqlite3.Connection, task_id: str, event_type: str, payload: dict[str, Any]) -> None:
        row = db.execute("SELECT COALESCE(MAX(task_seq),0)+1 FROM task_events WHERE task_id=?", (task_id,)).fetchone()
        task_seq = int(row[0])
        db.execute("INSERT INTO task_events(task_id,task_seq,event_type,created_at,payload_json) VALUES(?,?,?,?,?)", (task_id, task_seq, event_type, utc_now(), canonical_json(_display_args(payload))))
        if event_type == "task.state" and payload.get("from") != payload.get("to"):
            self._publish_child_state(db, task_id, payload.get("to"))
            if payload.get("to") in {"COMPLETED", "FAILED", "CANCELLED", "REJECTED"}:
                delegated = db.execute(
                    "SELECT 1 FROM development_child_grants WHERE task_id=? OR parent_task_id=? LIMIT 1",
                    (task_id, task_id),
                ).fetchone()
                if delegated and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_task_snapshots'"
                ).fetchone():
                    if db.execute(
                        "UPDATE workspace_task_snapshots SET state='CLEANUP_PENDING',updated_at=? "
                        "WHERE task_id=? AND state IN ('SNAPSHOTTED','STAGED')",
                        (utc_now(), task_id),
                    ).rowcount:
                        self._event(db, task_id, "workspace.guest_cleanup_pending", {"reason": "development_execution_terminal"})

    def _publish_child_state(self, db: sqlite3.Connection, task_id: str, state: Any) -> None:
        """Project committed child lifecycle changes without exposing child content.

        Called within the state-change transaction, including direct queue claims,
        cancellation and recovery. Clients can refresh the owner-scoped child API
        immediately instead of waiting for the polling fallback.
        """
        if not isinstance(state, str) or state not in TASK_STATES:
            return
        child = db.execute(
            "SELECT r.parent_task_id,r.owner_actor,r.scope,r.result_digest,"
            "t.state,t.recovery_json,t.capabilities_json FROM link_task_runs r "
            "JOIN tasks t ON t.id=r.task_id WHERE r.task_id=?", (task_id,),
        ).fetchone()
        if child is None or not child["parent_task_id"] or child["state"] != state:
            return
        parent = db.execute(
            "SELECT t.recovery_json,t.capabilities_json,r.owner_actor,r.scope "
            "FROM tasks t JOIN link_task_runs r ON r.task_id=t.id WHERE t.id=?",
            (child["parent_task_id"],),
        ).fetchone()
        if parent is None:
            return
        try:
            metadata = json.loads(parent["recovery_json"] or "{}")
            child_metadata = json.loads(child["recovery_json"] or "{}")
            parent_scope = metadata.get("scope")
            valid = (
                metadata.get("source") == child_metadata.get("source") == "jarvis_link"
                and parent_scope in {"read_only", "read_only_research", "development", "assistant"}
                and metadata.get("owner_actor") == child_metadata.get("owner_actor")
                == parent["owner_actor"] == child["owner_actor"]
                and bool(child["owner_actor"])
                and child_metadata.get("parent_task_id") == child["parent_task_id"]
                and parent["scope"] == canonical_json([parent_scope])
                and json.loads(parent["capabilities_json"] or "[]")
                == sorted(LINK_SCOPE_CAPABILITIES[parent_scope])
                and _valid_synthesis_child_scope(
                    child["scope"], child["capabilities_json"], parent_scope
                )
            )
        except (TypeError, ValueError, KeyError):
            return
        if not valid:
            return
        public = {"child_task_id": task_id, "state": state}
        digest = child["result_digest"]
        if state == "COMPLETED" and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            public["result_digest"] = digest
        self._event(db, child["parent_task_id"], "agent.child_task.updated", public)
        db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (utc_now(), child["parent_task_id"]))

    def create_task(self, request: str, *, capabilities: list[str] | None = None, metadata: dict[str, Any] | None = None) -> str:
        task_id = uuid.uuid4().hex
        now = utc_now()
        req_digest = hashlib.sha256(request.encode("utf-8")).hexdigest()
        metadata_value = dict(metadata or {})
        from openjarvis.security.authorization_policy import derive_task_authorization_scope

        authorization_scope = derive_task_authorization_scope(
            request,
            owner_actor=metadata_value.get("owner_actor"),
            source=str(metadata_value.get("source") or ""),
        )
        if authorization_scope is not None:
            scoped_rules, scoped_digest = authorization_scope
            metadata_value["authorization_scope"] = scoped_rules
            metadata_value["authorization_scope_digest"] = scoped_digest
        with self._tx() as db:
            db.execute("INSERT INTO tasks(id,request_digest,state,capabilities_json,recovery_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (task_id, req_digest, "CREATED", canonical_json(capabilities or []), canonical_json(metadata_value), now, now))
            self._event(db, task_id, "task.created", {"request_digest": req_digest})
            if authorization_scope is not None:
                self._event(db, task_id, "authorization.scope.created", {
                    "scope_id": scoped_digest[:24],
                    "scope_digest": scoped_digest,
                    "source": metadata_value.get("source"),
                    "apps": scoped_rules.get("apps", []),
                    "public_domains": [scoped_rules["public_browser"]["domain"]] if isinstance(scoped_rules.get("public_browser"), dict) else [],
                    "public_operations": scoped_rules["public_browser"].get("operations", []) if isinstance(scoped_rules.get("public_browser"), dict) else [],
                })
        return task_id

    def transition(self, task_id: str, new_state: str, *, expected: str | None = None, step: str | None = None, error: str | None = None, evidence: dict[str, Any] | None = None) -> None:
        if new_state not in TASK_STATES:
            raise ValueError(f"Unknown task state: {new_state}")
        with self._tx() as db:
            row = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            old = row["state"]
            if expected is not None and old != expected:
                raise RuntimeError(f"Task state changed: expected {expected}, found {old}")
            if new_state != old and new_state not in _TRANSITIONS[old]:
                raise RuntimeError(f"Invalid task transition {old} -> {new_state}")
            now = utc_now()
            db.execute(
                "UPDATE tasks SET state=?,current_step=COALESCE(?,current_step),"
                "updated_at=?,last_error=? WHERE id=?",
                (new_state, step, now, error, task_id),
            )
            self._event(db, task_id, "task.state", {"from": old, "to": new_state, "step": step, "error": error, "verification": evidence or {}})

    def record_event(self, task_id: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        with self._tx() as db:
            self._event(db, task_id, event_type, payload or {})
            db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (utc_now(), task_id))

    def create_link_task(
        self,
        objective: str,
        *,
        capability_scope: list[str],
        idempotency_key: str,
        owner_actor: str | None = None,
        conversation_id: str | None = None,
        goal_id: str | None = None,
        parent_task_id: str | None = None,
        authorization_digest: str | None = None,
        child_app: str | None = None,
        child_action_required: bool = False,
    ) -> dict[str, Any]:
        """Create a one-shot Link task or return the prior run for a retry."""
        objective = objective.strip()
        if not objective:
            raise ValueError("objective is required")
        if capability_scope == ["read_only"] and parent_task_id is None and owner_actor:
            from openjarvis.security.authorization_policy import derive_task_authorization_scope

            derived = derive_task_authorization_scope(
                objective, owner_actor=owner_actor, source="jarvis_link"
            )
            rules = derived[0] if derived else {}
            repository_research = rules.get("repository_research")
            if (
                isinstance(repository_research, dict)
                and isinstance(repository_research.get("projects"), list)
                and repository_research["projects"]
            ):
                capability_scope = ["read_only_research"]
        if capability_scope == ["read_only_research"]:
            if parent_task_id is not None or not owner_actor:
                raise ValueError("read_only_research requires an owner-bound top-level task")
            from openjarvis.security.authorization_policy import derive_task_authorization_scope

            derived = derive_task_authorization_scope(
                objective, owner_actor=owner_actor, source="jarvis_link"
            )
            rules = derived[0] if derived else {}
            research = rules.get("repository_research")
            if not isinstance(research, dict) or not research.get("projects"):
                raise ValueError("read_only_research requires owner-named public GitHub sources")
        if not is_link_scope(capability_scope):
            raise ValueError("Only read_only, supervisor-gated assistant, or allowlisted development Link scope is enabled")
        if not re.fullmatch(r"[A-Za-z0-9._~-]{16,128}", idempotency_key or ""):
            raise ValueError("idempotency_key must be URL-safe and 16–128 characters")
        if conversation_id is None:
            conversation_id = ""
        if not isinstance(conversation_id, str):
            raise ValueError("conversation_id must be a string")
        if conversation_id and not re.fullmatch(r"[0-9a-f]{32}", conversation_id):
            raise ValueError("conversation_id must be a 32-character lowercase conversation ID")
        if goal_id is not None and not re.fullmatch(r"[0-9a-f]{32}", goal_id):
            raise ValueError("goal_id must be a 32-character lowercase goal ID")
        is_child = parent_task_id is not None
        if is_child:
            if capability_scope not in (
                ["child_read_only"], ["research_child"], ["verification_child"],
                ["coding_child"], ["code_verification_child"], ["computer_child"]
            ):
                raise ValueError("child Link task role is unsupported")
            if len(objective) > 4000:
                raise ValueError("child objective exceeds the 4000 character limit")
            if not isinstance(authorization_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", authorization_digest):
                raise ValueError("child task authorization digest is invalid")
        elif capability_scope in (
            ["child_read_only"], ["research_child"], ["verification_child"],
                ["coding_child"], ["code_verification_child"], ["computer_child"]
        ):
            raise ValueError("child scope requires a parent task")
        scope = capability_scope[0]
        scope_json = canonical_json(capability_scope)
        scope_digest = hashlib.sha256(scope_json.encode("utf-8")).hexdigest()
        objective_digest = hashlib.sha256(objective.encode("utf-8")).hexdigest()
        title = link_task_title(objective)
        now = utc_now()
        with self._tx() as db:
            parent_metadata: dict[str, Any] = {}
            if is_child:
                parent = db.execute(
                    "SELECT * FROM tasks WHERE id=?",
                    (parent_task_id,),
                ).fetchone()
                parent_run = db.execute(
                    "SELECT owner_actor,scope FROM link_task_runs WHERE task_id=?",
                    (parent_task_id,),
                ).fetchone()
                if parent is None or parent_run is None:
                    raise PermissionError("child parent is not a persisted Link task")
                parent_metadata = json.loads(parent["recovery_json"] or "{}")
                parent_scope = parent_metadata.get("scope")
                parent_owner = str(parent_metadata.get("owner_actor") or "")
                if (
                    parent["state"] not in ACTIVE_STATES
                    or parent_metadata.get("source") != "jarvis_link"
                    or parent_scope not in {"read_only", "read_only_research", "development", "assistant"}
                    or parent_run["scope"] != canonical_json([parent_scope])
                    or json.loads(parent["capabilities_json"] or "[]")
                    != sorted(LINK_SCOPE_CAPABILITIES[parent_scope])
                    or not owner_actor
                    or owner_actor != parent_owner
                    or str(parent_run["owner_actor"] or "") != owner_actor
                ):
                    raise PermissionError("child task must inherit the active read-only parent's owner")
                if not _valid_synthesis_child_scope(
                    scope_json, canonical_json(sorted(LINK_SCOPE_CAPABILITIES[scope])), parent_scope
                ):
                    raise PermissionError("child role is outside its parent's exact capability scope")
                if scope == "computer_child" and db.execute(
                    "SELECT 1 FROM link_task_runs WHERE parent_task_id=? AND scope=? AND idempotency_key!=?",
                    (parent_task_id, '["computer_child"]', idempotency_key),
                ).fetchone():
                    raise PermissionError("one computer child per parent is permitted")
                parent_depth = parent_metadata.get("child_depth", 0)
                if not isinstance(parent_depth, int) or parent_depth >= MAX_CHILD_TASK_DEPTH:
                    raise PermissionError("child task recursion depth limit reached")
                fanout = int(
                    db.execute(
                        "SELECT COUNT(*) FROM link_task_runs WHERE parent_task_id=?",
                        (parent_task_id,),
                    ).fetchone()[0]
                )
                if fanout >= MAX_CHILD_TASK_FANOUT:
                    raise PermissionError("child task fanout limit reached")
            existing = db.execute(
                "SELECT * FROM link_task_runs WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing:
                if existing["objective_digest"] != objective_digest or existing["scope"] != scope_json or existing["scope_digest"] != scope_digest:
                    raise ValueError("idempotency key was already used for a different Link request")
                if str(existing["conversation_id"] or "") != conversation_id:
                    raise ValueError("idempotency key was already used in a different conversation")
                if str(existing["parent_task_id"] or "") != str(parent_task_id or ""):
                    raise ValueError("idempotency key was already used for a different parent")
                task_row = db.execute("SELECT recovery_json FROM tasks WHERE id=?", (existing["task_id"],)).fetchone()
                prior_metadata = json.loads(task_row["recovery_json"] or "{}") if task_row else {}
                prior_owner = prior_metadata.get("owner_actor")
                if prior_owner and owner_actor and prior_owner != owner_actor:
                    raise PermissionError("idempotency key belongs to another paired device")
                if prior_metadata.get("goal_id") != goal_id:
                    raise ValueError("idempotency key belongs to a different goal")
                existing_title = str(existing["title"] or "") if "title" in existing.keys() else ""
                if not existing_title:
                    existing_title = title
                    db.execute("UPDATE link_task_runs SET title=? WHERE task_id=?", (existing_title, existing["task_id"]))
                conversation_title = existing_title
                if owner_actor and conversation_id:
                    conversation = db.execute(
                        "SELECT title FROM link_conversations WHERE owner_actor=? AND conversation_id=?",
                        (owner_actor, conversation_id),
                    ).fetchone()
                    if conversation is not None:
                        conversation_title = str(conversation["title"] or existing_title)
                    else:
                        first_turn = db.execute(
                            "SELECT content FROM link_conversation_messages WHERE owner_actor=? AND conversation_id=? AND role='user' ORDER BY seq LIMIT 1",
                            (owner_actor, conversation_id),
                        ).fetchone()
                        conversation_title = link_task_title(str(first_turn["content"])) if first_turn else existing_title
                        db.execute(
                            "INSERT OR IGNORE INTO link_conversations(owner_actor,conversation_id,title,created_at,updated_at) VALUES(?,?,?,?,?)",
                            (owner_actor, conversation_id, conversation_title, now, now),
                        )
                return {**dict(existing), "title": existing_title, "conversation_title": conversation_title, "created": False}

            conversation_title = title
            if owner_actor and conversation_id:
                conversation = db.execute(
                    "SELECT title FROM link_conversations WHERE owner_actor=? AND conversation_id=?",
                    (owner_actor, conversation_id),
                ).fetchone()
                if conversation is not None:
                    conversation_title = str(conversation["title"] or title)
                else:
                    first_turn = db.execute(
                        "SELECT content FROM link_conversation_messages WHERE owner_actor=? AND conversation_id=? AND role='user' ORDER BY seq LIMIT 1",
                        (owner_actor, conversation_id),
                    ).fetchone()
                    if first_turn:
                        conversation_title = link_task_title(str(first_turn["content"]))
                    db.execute(
                        "INSERT OR IGNORE INTO link_conversations(owner_actor,conversation_id,title,created_at,updated_at) VALUES(?,?,?,?,?)",
                        (owner_actor, conversation_id, conversation_title, now, now),
                    )

            task_id = uuid.uuid4().hex
            metadata = {
                "source": "jarvis_link",
                "scope": scope,
                "capability_scope": capability_scope,
                "scope_digest": scope_digest,
                "idempotency_key": idempotency_key,
                "conversation_id": conversation_id,
                "title": title,
                "conversation_title": conversation_title,
            }
            authorization_scope = None
            if is_child:
                # The generated child prompt cannot expand the owner's source
                # set. Research children receive only the exact repository
                # subset repeated in their bounded objective.
                metadata["parent_task_id"] = parent_task_id
                metadata["owner_actor"] = owner_actor
                metadata["child_depth"] = int(parent_metadata.get("child_depth", 0)) + 1
                metadata["authorization_digest"] = authorization_digest
                if scope == "computer_child":
                    from openjarvis.tasks.computer_children import child_authorization
                    child_rules, child_digest = child_authorization(dict(parent), child_app, objective_digest)
                    metadata["computer_app"] = child_app
                    if not isinstance(child_action_required, bool):
                        raise ValueError("computer evidence requirement is invalid")
                    metadata["computer_action_required"] = child_action_required
                    metadata["computer_parent_scope_digest"] = parent_metadata.get("authorization_scope_digest")
                    metadata["authorization_scope"] = child_rules
                    metadata["authorization_scope_digest"] = child_digest
                if scope in {"research_child", "verification_child"}:
                    from openjarvis.security.authorization_policy import derive_task_authorization_scope

                    authorization_scope = derive_task_authorization_scope(
                        objective,
                        owner_actor=owner_actor,
                        source="jarvis_link",
                    )
                    parent_authorization = parent_metadata.get("authorization_scope")
                    parent_research = (
                        parent_authorization.get("repository_research")
                        if isinstance(parent_authorization, dict)
                        else None
                    )
                    child_research = (
                        authorization_scope[0].get("repository_research")
                        if authorization_scope
                        else None
                    )
                    parent_projects = (
                        set(parent_research.get("projects", []))
                        if isinstance(parent_research, dict)
                        else set()
                    )
                    child_projects = (
                        set(child_research.get("projects", []))
                        if isinstance(child_research, dict)
                        else set()
                    )
                    if (
                        not parent_projects
                        or not child_projects
                        or not child_projects.issubset(parent_projects)
                        or child_research.get("write_report") is not False
                    ):
                        raise PermissionError(
                            "research child sources must be a subset of owner-authorized repositories"
                        )
                    if authorization_scope is not None:
                        child_rules, child_digest = authorization_scope
                        metadata["authorization_scope"] = child_rules
                        metadata["authorization_scope_digest"] = child_digest
            elif owner_actor:
                metadata["owner_actor"] = owner_actor
                from openjarvis.security.authorization_policy import derive_task_authorization_scope

                authorization_scope = derive_task_authorization_scope(
                    objective,
                    owner_actor=owner_actor,
                    source="jarvis_link",
                )
                if authorization_scope is not None:
                    scoped_rules, scoped_digest = authorization_scope
                    metadata["authorization_scope"] = scoped_rules
                    metadata["authorization_scope_digest"] = scoped_digest
            if goal_id is not None:
                metadata["goal_id"] = goal_id
            db.execute(
                "INSERT INTO tasks(id,request_digest,state,capabilities_json,recovery_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (task_id, objective_digest, "CREATED", canonical_json(sorted(LINK_SCOPE_CAPABILITIES[scope])), canonical_json(metadata), now, now),
            )
            db.execute(
                "INSERT INTO link_task_runs(task_id,idempotency_key,objective_digest,scope,scope_digest,status,title,objective_text,created_at,conversation_id,owner_actor,parent_task_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, idempotency_key, objective_digest, scope_json, scope_digest, "CREATED", title, objective, now, conversation_id, owner_actor or "", parent_task_id),
            )
            self._event(db, task_id, "task.created", {"request_digest": objective_digest, "source": "jarvis_link", "scope": scope})
            if authorization_scope is not None:
                scoped_rules, scoped_digest = authorization_scope
                public_browser = scoped_rules.get("public_browser")
                self._event(
                    db,
                    task_id,
                    "authorization.scope.created",
                    {
                        "scope_id": scoped_digest[:24],
                        "scope_digest": scoped_digest,
                        "owner_actor": owner_actor,
                        "apps": scoped_rules.get("apps", []),
                        "public_domains": [public_browser["domain"]] if isinstance(public_browser, dict) else [],
                        "public_operations": public_browser.get("operations", []) if isinstance(public_browser, dict) else [],
                    },
                )
            self._event(db, task_id, "link_task.created", {"idempotency_key": idempotency_key, "scope": scope})
            self._event(db, task_id, "link_task.queued", {"state": "CREATED", "scope": scope})
            if is_child:
                self._event(db, task_id, "agent.child_task.linked", {
                    "parent_task_id": parent_task_id,
                    "operation_digest": authorization_digest,
                    "child_scope_digest": scope_digest,
                })
                self._event(db, parent_task_id, "agent.child_task.authorized", {
                    "child_task_id": task_id,
                    "operation_digest": authorization_digest,
                    "child_scope_digest": scope_digest,
                    "child_depth": metadata["child_depth"],
                })
        return {
            "task_id": task_id, "idempotency_key": idempotency_key,
            "objective_digest": objective_digest, "scope": scope,
            "status": "CREATED", "title": title,
            "conversation_title": conversation_title, "created": True,
        }

    def start_link_task(self, task_id: str, *, objective_digest: str, objective_text_digest: str, capability_scope: list[str], idempotency_key: str) -> dict[str, Any]:
        """Atomically claim one existing CREATED jarvis_link task for execution."""
        now = utc_now()
        with self._tx() as db:
            task = db.execute("SELECT request_digest,state,recovery_json,capabilities_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise KeyError(task_id)
            metadata = json.loads(task["recovery_json"] or "{}")
            scope = metadata.get("scope", "")
            stored_scope = metadata.get("capability_scope", [])
            scope_json = canonical_json(capability_scope)
            scope_digest = hashlib.sha256(scope_json.encode("utf-8")).hexdigest()
            if metadata.get("source") != "jarvis_link" or scope not in LINK_TASK_SCOPES:
                raise PermissionError("Task is not an approved jarvis_link task")
            if not is_link_scope(capability_scope) or stored_scope != capability_scope or metadata.get("scope_digest") != scope_digest:
                raise PermissionError("Link task capability scope does not match its server-bound scope")
            if task["request_digest"] != objective_digest or task["request_digest"] != objective_text_digest:
                raise PermissionError("Link task objective digest does not match")
            if metadata.get("idempotency_key") != idempotency_key:
                raise PermissionError("Link task idempotency key does not match")
            if json.loads(task["capabilities_json"] or "[]") != sorted(LINK_SCOPE_CAPABILITIES[scope]):
                raise PermissionError("Link task capability scope was modified")
            run = db.execute("SELECT * FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
            if run is None:
                db.execute(
                    "INSERT INTO link_task_runs(task_id,idempotency_key,objective_digest,scope,scope_digest,status,objective_text,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (task_id, idempotency_key, objective_digest, scope_json, scope_digest, "CREATED", "", now),
                )
                status = "CREATED"
            else:
                if run["idempotency_key"] != idempotency_key or run["objective_digest"] != objective_digest or run["scope"] != scope_json or run["scope_digest"] != scope_digest:
                    raise PermissionError("Link task run record does not match")
                status = run["status"]
                if status == "COMPLETED":
                    return {**dict(run), "replay": True}
                if status != "CREATED":
                    raise RuntimeError("Link task has already been claimed")
            if scope in {"child_read_only", "research_child", "verification_child", "coding_child", "code_verification_child", "computer_child"}:
                if not run["parent_task_id"]:
                    raise PermissionError("child task has no durable parent relationship")
                parent = db.execute(
                    "SELECT recovery_json,capabilities_json,state FROM tasks WHERE id=?",
                    (run["parent_task_id"],),
                ).fetchone()
                if parent is None:
                    raise PermissionError("child task parent is missing")
                parent_metadata = json.loads(parent["recovery_json"] or "{}")
                parent_scope = parent_metadata.get("scope")
                child_capabilities = set(json.loads(task["capabilities_json"] or "[]"))
                parent_capabilities = set(json.loads(parent["capabilities_json"] or "[]"))
                if (
                    parent_metadata.get("source") != "jarvis_link"
                    or parent_scope not in {"read_only", "read_only_research", "development", "assistant"}
                    or (scope in {"research_child", "verification_child"} and parent_scope != "read_only_research")
                    or not parent_metadata.get("owner_actor")
                    or parent_metadata.get("owner_actor") != metadata.get("owner_actor")
                    or parent_metadata.get("owner_actor") != run["owner_actor"]
                    or parent_capabilities
                    != set(LINK_SCOPE_CAPABILITIES.get(parent_scope, ()))
                    or not child_capabilities < parent_capabilities
                    or not _valid_synthesis_child_scope(
                        scope_json, task["capabilities_json"], parent_scope
                    )
                ):
                    raise PermissionError("child task is not a strict owner-matched capability subset")
                if scope in {"research_child", "verification_child"}:
                    parent_authorization = parent_metadata.get("authorization_scope")
                    child_authorization = metadata.get("authorization_scope")
                    parent_research = (
                        parent_authorization.get("repository_research")
                        if isinstance(parent_authorization, dict)
                        else None
                    )
                    child_research = (
                        child_authorization.get("repository_research")
                        if isinstance(child_authorization, dict)
                        else None
                    )
                    parent_projects = (
                        set(parent_research.get("projects", []))
                        if isinstance(parent_research, dict)
                        else set()
                    )
                    child_projects = (
                        set(child_research.get("projects", []))
                        if isinstance(child_research, dict)
                        else set()
                    )
                    if (
                        not parent_projects
                        or not child_projects
                        or not child_projects.issubset(parent_projects)
                        or child_research.get("write_report") is not False
                    ):
                        raise PermissionError(
                            "research child sources must be a strict subset of owner-approved public repositories"
                        )
            if run["parent_task_id"]:
                parent = db.execute(
                    "SELECT state FROM tasks WHERE id=?", (run["parent_task_id"],)
                ).fetchone()
                if parent is None or parent["state"] not in ACTIVE_STATES:
                    db.execute(
                        "UPDATE tasks SET state='CANCELLED',current_step='parent_cancelled',updated_at=?,last_error='parent_cancelled' WHERE id=? AND state='CREATED'",
                        (now, task_id),
                    )
                    db.execute(
                        "UPDATE link_task_runs SET status='CANCELLED',objective_text=NULL,completed_at=?,last_error='parent_cancelled' WHERE task_id=? AND status='CREATED'",
                        (now, task_id),
                    )
                    self._event(db, task_id, "task.state", {
                        "from": "CREATED", "to": "CANCELLED", "step": "parent_cancelled",
                    })
                    self._event(db, task_id, "link_task.cancelled", {"reason": "parent_cancelled"})
                    return {"task_id": task_id, "status": "CANCELLED", "replay": True}
            if scope in {"coding_child", "code_verification_child"}:
                if not self._development_child_ready(db, task_id):
                    raise PermissionError("development child grant or verified dependency is not ready")
            if scope == "computer_child":
                from openjarvis.tasks.computer_children import validate_computer_child
                validate_computer_child(self, task_id, allow_created=True)
            if task["state"] != "CREATED":
                raise RuntimeError("Link task is not in CREATED state")
            execution_step = (
                "codex_research"
                if scope == "research_child"
                else "codex_verification"
                if scope == "verification_child"
                else "codex_coding"
                if scope == "coding_child"
                else "codex_code_verification"
                if scope == "code_verification_child"
                else "codex_computer"
                if scope == "computer_child"
                else "codex_link"
            )
            db.execute("UPDATE tasks SET state='RUNNING',updated_at=?,current_step=? WHERE id=? AND state='CREATED'", (now, execution_step, task_id))
            # Clear the queued prompt in the same transaction that claims execution.
            # If the process dies after this point, restart recovery pauses the task
            # and does not replay an operation whose execution may have started.
            db.execute("UPDATE link_task_runs SET status='RUNNING',started_at=?,objective_text=NULL WHERE task_id=? AND status='CREATED'", (now, task_id))
            self._event(db, task_id, "task.state", {"from": "CREATED", "to": "RUNNING", "step": execution_step})
            self._event(db, task_id, "link_task.started", {"scope": scope, "objective_digest": objective_digest})
        return {"task_id": task_id, "idempotency_key": idempotency_key, "objective_digest": objective_digest, "scope": scope, "capability_scope": capability_scope, "scope_digest": scope_digest, "status": "RUNNING", "replay": False}

    def queued_link_tasks(self, limit: int = 32) -> list[dict[str, Any]]:
        """Return persisted, not-yet-claimed Link submissions in FIFO order.

        Only tasks still in CREATED are returned. On restart, in-flight tasks
        are paused by recover_after_restart and are deliberately not replayed.
        """
        if not 1 <= limit <= 128:
            raise ValueError("queued Link task limit must be between 1 and 128")
        self._fail_blocked_development_children()
        with self._lock:
            rows = self._db.execute(
                """SELECT r.task_id,r.idempotency_key,r.objective_digest,r.scope,
                          r.scope_digest,r.objective_text,r.created_at
                   FROM link_task_runs AS r JOIN tasks AS t ON t.id=r.task_id
                   WHERE r.status='CREATED' AND t.state='CREATED' AND r.objective_text IS NOT NULL
                   AND (json_extract(r.scope,'$[0]') NOT IN ('coding_child','code_verification_child')
                        OR EXISTS(SELECT 1 FROM development_child_grants g
                          WHERE g.task_id=r.task_id AND g.ready=1
                          AND (g.dependency_task_id IS NULL OR EXISTS(
                            SELECT 1 FROM development_child_grants d
                            JOIN tasks dt ON dt.id=d.task_id
                            JOIN link_task_runs dr ON dr.task_id=d.task_id
                            WHERE d.task_id=g.dependency_task_id AND dt.state='COMPLETED'
                            AND dr.status='COMPLETED' AND d.candidate_digest IS NOT NULL))))
                   ORDER BY r.created_at,r.task_id LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _development_child_ready(db: sqlite3.Connection, task_id: str) -> bool:
        row = db.execute(
            "SELECT g.*,r.parent_task_id AS run_parent,r.owner_actor AS run_owner,"
            "json_extract(r.scope,'$[0]') AS run_role FROM development_child_grants g "
            "JOIN link_task_runs r ON r.task_id=g.task_id WHERE g.task_id=?", (task_id,),
        ).fetchone()
        if (row is None or row["ready"] != 1 or row["parent_task_id"] != row["run_parent"]
                or row["owner_actor"] != row["run_owner"] or row["role"] != row["run_role"]):
            return False
        if row["role"] == "coding_child":
            return row["dependency_task_id"] is None
        dependency = db.execute(
            "SELECT g.parent_task_id,g.owner_actor,g.role,g.candidate_digest,t.state,r.status "
            "FROM development_child_grants g JOIN tasks t ON t.id=g.task_id "
            "JOIN link_task_runs r ON r.task_id=g.task_id WHERE g.task_id=?",
            (row["dependency_task_id"],),
        ).fetchone()
        return bool(
            row["role"] == "code_verification_child" and dependency
            and dependency["parent_task_id"] == row["parent_task_id"]
            and dependency["owner_actor"] == row["owner_actor"]
            and dependency["role"] == "coding_child"
            and dependency["state"] == dependency["status"] == "COMPLETED"
            and re.fullmatch(r"[0-9a-f]{64}", dependency["candidate_digest"] or "")
        )

    def _fail_blocked_development_children(self) -> None:
        """An unsuccessful dependency cannot leave its verifier queued forever."""
        with self._lock:
            rows = self._db.execute(
                "SELECT g.task_id,t.state,d.candidate_digest FROM development_child_grants g "
                "JOIN tasks t ON t.id=g.dependency_task_id "
                "LEFT JOIN development_child_grants d ON d.task_id=g.dependency_task_id "
                "JOIN tasks child ON child.id=g.task_id WHERE child.state='CREATED' "
                "AND (t.state IN ('FAILED','REJECTED','CANCELLED','PAUSED') "
                "OR (t.state='COMPLETED' AND d.candidate_digest IS NULL))"
            ).fetchall()
        for row in rows:
            self.fail_queued_link_task(row["task_id"], error_code="coding_dependency_unavailable")

    def fail_queued_link_task(self, task_id: str, *, error_code: str) -> bool:
        """Fail a corrupt/unrunnable queued task without claiming or replaying it."""
        if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", error_code):
            raise ValueError("invalid queued task error code")
        now = utc_now()
        with self._tx() as db:
            task = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            run = db.execute("SELECT status FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
            if task is None or run is None or task["state"] != "CREATED" or run["status"] != "CREATED":
                return False
            db.execute(
                "UPDATE tasks SET state='FAILED',current_step='dispatch_failed',updated_at=?,last_error=? WHERE id=? AND state='CREATED'",
                (now, error_code, task_id),
            )
            db.execute(
                "UPDATE link_task_runs SET status='FAILED',objective_text=NULL,completed_at=?,last_error=? WHERE task_id=? AND status='CREATED'",
                (now, error_code, task_id),
            )
            self._event(db, task_id, "link_task.failed", {"error": error_code})
            self._event(db, task_id, "task.state", {"from": "CREATED", "to": "FAILED", "step": "dispatch_failed", "error": error_code})
        return True

    def finish_link_task(
        self,
        task_id: str,
        *,
        result_text: str | None = None,
        error: str | None = None,
        needs_review_reason: str | None = None,
        conversation_user_text: str | None = None,
        complete_task: bool = False,
    ) -> None:
        now = utc_now()
        success = error is None
        needs_review = success and isinstance(needs_review_reason, str) and bool(needs_review_reason)
        digest = hashlib.sha256((result_text or "").encode("utf-8")).hexdigest() if success else None
        summary = (result_text or "")[:1000] if success else ""
        full_text = bounded_result_text(result_text or "") if success else None
        with self._tx() as db:
            task_row = db.execute(
                "SELECT state FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if task_row is None:
                raise KeyError(task_id)
            if complete_task and (not success or task_row["state"] != "RUNNING"):
                raise RuntimeError("synthesized Link task is no longer running")
            run = db.execute(
                "SELECT status,idempotency_key,conversation_id,owner_actor FROM link_task_runs WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if run is None or run["status"] != "RUNNING":
                raise RuntimeError("Link task is not running")
            db.execute(
                "UPDATE link_task_runs SET status=?,result_digest=?,result_summary=?,result_text=?,completed_at=?,last_error=? WHERE task_id=?",
                (
                    "NEEDS_REVIEW" if needs_review else "COMPLETED" if success else "FAILED",
                    digest,
                    summary,
                    full_text,
                    now,
                    (needs_review_reason if needs_review else error or "")[:200] or None,
                    task_id,
                ),
            )
            owner = str(run["owner_actor"] or "")
            conversation_id = str(run["conversation_id"] or "")
            if success and not needs_review and owner and conversation_id and conversation_user_text and full_text:
                conversation_user_text = conversation_user_text.strip()
                if conversation_user_text:
                    db.execute(
                        """INSERT OR IGNORE INTO link_conversation_messages
                           (owner_actor,conversation_id,idempotency_key,role,content,created_at)
                           VALUES(?,?,?,?,?,?)""",
                        (
                            owner, conversation_id, run["idempotency_key"], "user",
                            conversation_user_text[:MAX_LINK_CONVERSATION_MESSAGE_CHARS], now,
                        ),
                    )
                    db.execute(
                        """INSERT OR IGNORE INTO link_conversation_messages
                           (owner_actor,conversation_id,idempotency_key,role,content,created_at)
                           VALUES(?,?,?,?,?,?)""",
                        (
                            owner, conversation_id, run["idempotency_key"], "assistant",
                            (full_text or "")[:MAX_LINK_CONVERSATION_MESSAGE_CHARS], now,
                        ),
                    )
                    db.execute(
                        """DELETE FROM link_conversation_messages WHERE seq IN (
                             SELECT seq FROM link_conversation_messages
                             WHERE owner_actor=? AND conversation_id=?
                             ORDER BY seq DESC LIMIT -1 OFFSET ?
                           )""",
                        (owner, conversation_id, MAX_LINK_CONVERSATION_MESSAGES),
                    )
                    db.execute(
                        "UPDATE link_conversations SET updated_at=? WHERE owner_actor=? AND conversation_id=?",
                        (now, owner, conversation_id),
                    )
            event_type = "link_task.needs_review" if needs_review else "link_task.completed" if success else "link_task.failed"
            event_error = needs_review_reason if needs_review else error
            self._event(db, task_id, event_type, {"result_digest": digest, "error": (event_error or "")[:200] or None})
            synthesis = db.execute(
                "SELECT state FROM link_task_syntheses WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if synthesis is not None and synthesis["state"] == "RUNNING":
                final_synthesis_state = "COMPLETED" if success and not needs_review else "FAILED"
                db.execute(
                    "UPDATE link_task_syntheses SET state=?,provisional_result_text='',"
                    "conversation_user_text='',updated_at=?,last_error=? "
                    "WHERE task_id=? AND state='RUNNING'",
                    (
                        final_synthesis_state,
                        now,
                        None if final_synthesis_state == "COMPLETED" else (event_error or error or "synthesis_failed")[:120],
                        task_id,
                    ),
                )
                self._event(
                    db,
                    task_id,
                    "agent.synthesis.completed" if final_synthesis_state == "COMPLETED" else "agent.synthesis.failed",
                    {
                        "state": final_synthesis_state,
                        "result_digest": digest,
                        "error_code": None if final_synthesis_state == "COMPLETED" else "synthesis_failed",
                    },
                )
            if complete_task:
                db.execute(
                    "UPDATE tasks SET state='COMPLETED',current_step='agent_synthesis_complete',"
                    "updated_at=?,last_error=NULL WHERE id=? AND state='RUNNING'",
                    (now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "task.state",
                    {
                        "from": "RUNNING",
                        "to": "COMPLETED",
                        "step": "agent_synthesis_complete",
                        "verification": {"response_returned": True, "synthesis": True},
                    },
                )

    def link_task_synthesis(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT task_id,state,attempts,deadline_at,last_error,created_at,updated_at "
                "FROM link_task_syntheses WHERE task_id=?",
                (task_id,),
            ).fetchone()
        return dict(row) if row else None

    def begin_link_task_synthesis(
        self,
        task_id: str,
        *,
        provisional_result_text: str,
        conversation_user_text: str,
        wait_seconds: int = 3600,
    ) -> bool:
        """Persist a parent checkpoint when its read-only children are still running."""
        if not 30 <= wait_seconds <= 4 * 3600:
            raise ValueError("child synthesis wait must be between 30 seconds and 4 hours")
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        deadline = (now + timedelta(seconds=wait_seconds)).isoformat()
        safe_draft = _synthesis_evidence_text(provisional_result_text, limit=12_000)
        safe_user_text = _synthesis_evidence_text(
            conversation_user_text, limit=MAX_LINK_CONVERSATION_MESSAGE_CHARS
        )
        with self._tx() as db:
            task = db.execute(
                "SELECT state,recovery_json,capabilities_json FROM tasks WHERE id=?",
                (task_id,),
            ).fetchone()
            run = db.execute(
                "SELECT status,scope,scope_digest,owner_actor FROM link_task_runs WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if task is None or run is None:
                raise KeyError(task_id)
            metadata = json.loads(task["recovery_json"] or "{}")
            owner = str(metadata.get("owner_actor") or "")
            parent_scope = metadata.get("scope")
            if (
                metadata.get("source") != "jarvis_link"
                or parent_scope not in {"read_only", "read_only_research", "development", "assistant"}
                or run["scope"] != canonical_json([parent_scope])
                or metadata.get("capability_scope") != [parent_scope]
                or metadata.get("scope_digest") != run["scope_digest"]
                or json.loads(task["capabilities_json"] or "[]")
                != sorted(LINK_SCOPE_CAPABILITIES[parent_scope])
                or not owner
                or run["owner_actor"] != owner
            ):
                raise PermissionError("only an owner-bound parent can synthesize its scoped children")
            if task["state"] != "VERIFYING" or run["status"] != "RUNNING":
                return False
            children = db.execute(
                "SELECT r.owner_actor,r.scope,r.parent_task_id,t.capabilities_json "
                "FROM link_task_runs AS r JOIN tasks AS t ON t.id=r.task_id "
                "WHERE r.parent_task_id=?",
                (task_id,),
            ).fetchall()
            if not children:
                return False
            if any(
                row["owner_actor"] != owner
                or not _valid_synthesis_child_scope(
                    row["scope"], row["capabilities_json"], parent_scope
                )
                or row["parent_task_id"] != task_id
                for row in children
            ):
                raise PermissionError("child task relationship or owner does not match its parent")
            current = db.execute(
                "SELECT state FROM link_task_syntheses WHERE task_id=?", (task_id,)
            ).fetchone()
            if current is not None:
                return current["state"] == "WAITING_CHILDREN"
            db.execute(
                "INSERT INTO link_task_syntheses(task_id,state,provisional_result_text,"
                "conversation_user_text,deadline_at,created_at,updated_at) "
                "VALUES(?,'WAITING_CHILDREN',?,?,?,?,?)",
                (task_id, safe_draft, safe_user_text, deadline, now_text, now_text),
            )
            db.execute(
                "UPDATE tasks SET current_step='waiting_children',updated_at=? WHERE id=? AND state='VERIFYING'",
                (now_text, task_id),
            )
            self._event(
                db,
                task_id,
                "agent.synthesis.waiting_for_children",
                {"state": "WAITING_CHILDREN"},
            )
        return True

    def ready_link_task_syntheses(self, limit: int = 8) -> list[str]:
        """List persisted parent aggregations whose children are all terminal."""
        if not 1 <= limit <= 32:
            raise ValueError("synthesis queue limit is invalid")
        terminal = ("COMPLETED", "FAILED", "REJECTED", "CANCELLED", "NEEDS_REVIEW")
        marks = ",".join("?" for _ in terminal)
        now = utc_now()
        with self._lock:
            rows = self._db.execute(
                f"""SELECT s.task_id FROM link_task_syntheses AS s
                    JOIN tasks AS p ON p.id=s.task_id
                    JOIN link_task_runs AS pr ON pr.task_id=s.task_id
                    WHERE s.state='WAITING_CHILDREN' AND s.deadline_at>?
                      AND p.state='VERIFYING' AND pr.status='RUNNING'
                      AND EXISTS(SELECT 1 FROM link_task_runs c WHERE c.parent_task_id=s.task_id)
                      AND NOT EXISTS(SELECT 1 FROM task_process_cleanup pc WHERE pc.task_id=s.task_id AND pc.state='PENDING')
                      AND NOT EXISTS(
                        SELECT 1 FROM link_task_runs AS c JOIN tasks AS ct ON ct.id=c.task_id
                        WHERE c.parent_task_id=s.task_id
                          AND (c.status NOT IN ({marks}) OR ct.state NOT IN ({marks}))
                      )
                    ORDER BY s.created_at,s.task_id LIMIT ?""",
                (now, *terminal, *terminal, limit),
            ).fetchall()
        return [str(row["task_id"]) for row in rows]

    def claim_link_task_synthesis(self, task_id: str) -> dict[str, Any] | None:
        """Atomically claim one ready synthesis and return bounded child evidence."""
        now = utc_now()
        terminal = {"COMPLETED", "FAILED", "REJECTED", "CANCELLED", "NEEDS_REVIEW"}
        with self._tx() as db:
            task = db.execute(
                "SELECT state,recovery_json,capabilities_json FROM tasks WHERE id=?",
                (task_id,),
            ).fetchone()
            run = db.execute(
                "SELECT status,scope,scope_digest,owner_actor FROM link_task_runs WHERE task_id=?",
                (task_id,),
            ).fetchone()
            synthesis = db.execute(
                "SELECT * FROM link_task_syntheses WHERE task_id=?", (task_id,)
            ).fetchone()
            if task is None or run is None or synthesis is None:
                return None
            if (
                task["state"] != "VERIFYING"
                or run["status"] != "RUNNING"
                or synthesis["state"] != "WAITING_CHILDREN"
                or synthesis["deadline_at"] <= now
                or db.execute(
                    "SELECT 1 FROM task_process_cleanup WHERE task_id=? AND state='PENDING'",
                    (task_id,),
                ).fetchone()
            ):
                return None
            metadata = json.loads(task["recovery_json"] or "{}")
            owner = str(metadata.get("owner_actor") or "")
            parent_scope = metadata.get("scope")
            if (
                metadata.get("source") != "jarvis_link"
                or parent_scope not in {"read_only", "read_only_research", "development", "assistant"}
                or metadata.get("capability_scope") != [parent_scope]
                or run["scope"] != canonical_json([parent_scope])
                or metadata.get("scope_digest") != run["scope_digest"]
                or json.loads(task["capabilities_json"] or "[]")
                != sorted(LINK_SCOPE_CAPABILITIES[parent_scope])
                or not owner
                or run["owner_actor"] != owner
            ):
                raise PermissionError("parent synthesis owner or scope binding is invalid")
            children = db.execute(
                "SELECT r.task_id,r.owner_actor,r.parent_task_id,r.scope,r.status,r.title,"
                "r.result_digest,r.result_text,t.state AS task_state,t.capabilities_json "
                "FROM link_task_runs AS r JOIN tasks AS t ON t.id=r.task_id "
                "WHERE r.parent_task_id=? ORDER BY r.created_at,r.task_id LIMIT ?",
                (task_id, MAX_CHILD_TASK_FANOUT),
            ).fetchall()
            if not children or any(
                child["owner_actor"] != owner
                or child["parent_task_id"] != task_id
                or not _valid_synthesis_child_scope(
                    child["scope"], child["capabilities_json"], parent_scope
                )
                or child["status"] not in terminal
                or child["task_state"] not in terminal
                for child in children
            ):
                return None
            parent_authorization = metadata.get("authorization_scope")
            parent_research = (
                parent_authorization.get("repository_research")
                if isinstance(parent_authorization, dict)
                else None
            )
            parent_projects = (
                set(parent_research.get("projects", []))
                if isinstance(parent_research, dict)
                and isinstance(parent_research.get("projects"), list)
                else set()
            )
            if parent_scope == "read_only_research" and not parent_projects:
                raise PermissionError("research parent has no persisted repository allowlist")
            evidence_by_child: dict[str, list[dict[str, Any]]] = {}
            read_projects: set[str] = set()
            existing_parent_evidence: set[str] = set()
            existing_rows = db.execute(
                "SELECT payload_json FROM task_events "
                "WHERE task_id=? AND event_type='research.repository_read'",
                (task_id,),
            ).fetchall()
            for row in existing_rows:
                payload = json.loads(row["payload_json"] or "{}")
                source = repository_source_evidence(payload, projects=parent_projects)
                if source:
                    existing_parent_evidence.add(canonical_json({
                        **source, "child_task_id": str(payload.get("child_task_id") or "")
                    }))
            for child in children:
                if json.loads(child["scope"]) not in (
                    ["research_child"], ["verification_child"]
                ):
                    continue
                child_task = db.execute(
                    "SELECT recovery_json FROM tasks WHERE id=?", (child["task_id"],)
                ).fetchone()
                child_metadata = json.loads(child_task["recovery_json"] or "{}") if child_task else {}
                child_authorization = child_metadata.get("authorization_scope")
                child_research = (
                    child_authorization.get("repository_research")
                    if isinstance(child_authorization, dict)
                    else None
                )
                child_projects = (
                    set(child_research.get("projects", []))
                    if isinstance(child_research, dict)
                    and isinstance(child_research.get("projects"), list)
                    else set()
                )
                if (
                    not child_projects
                    or not child_projects.issubset(parent_projects)
                    or child_metadata.get("parent_task_id") != task_id
                    or child_metadata.get("owner_actor") != owner
                ):
                    raise PermissionError("research child source scope no longer matches its parent")
                sources: list[dict[str, Any]] = []
                event_rows = db.execute(
                    "SELECT event_type,payload_json FROM task_events WHERE task_id=? "
                    "AND event_type='research.repository_read' ORDER BY task_seq",
                    (child["task_id"],),
                ).fetchall()
                for event_row in event_rows:
                    payload = json.loads(event_row["payload_json"] or "{}")
                    source = repository_source_evidence(
                        payload, projects=child_projects & parent_projects
                    )
                    if source:
                        sources.append(source)
                        read_projects.add(source["url"])
                        event_key = canonical_json({
                            **source, "child_task_id": str(child["task_id"])
                        })
                        if event_key not in existing_parent_evidence:
                            self._event(
                                db,
                                task_id,
                                "research.repository_read",
                                {**source, "child_task_id": str(child["task_id"])},
                            )
                            existing_parent_evidence.add(event_key)
                evidence_by_child[str(child["task_id"])] = sources
            attempts = int(synthesis["attempts"]) + 1
            db.execute(
                "UPDATE link_task_syntheses SET state='RUNNING',attempts=?,updated_at=?,last_error=NULL "
                "WHERE task_id=? AND state='WAITING_CHILDREN'",
                (attempts, now, task_id),
            )
            db.execute(
                "UPDATE tasks SET state='RUNNING',current_step='agent_synthesis',updated_at=? "
                "WHERE id=? AND state='VERIFYING'",
                (now, task_id),
            )
            self._event(
                db,
                task_id,
                "task.state",
                {"from": "VERIFYING", "to": "RUNNING", "step": "agent_synthesis"},
            )
            self._event(db, task_id, "agent.synthesis.started", {"state": "RUNNING", "attempt": attempts})
            return {
                "task_id": task_id,
                "owner_actor": owner,
                "attempt": attempts,
                "provisional_result_text": synthesis["provisional_result_text"],
                "conversation_user_text": synthesis["conversation_user_text"],
                "research_evidence_complete": (
                    not parent_projects or parent_projects.issubset(read_projects)
                ),
                "children": [
                    {
                        "task_id": child["task_id"],
                        "title": _synthesis_evidence_text(child["title"], limit=160),
                        "state": child["task_state"],
                        "run_status": child["status"],
                        "result_digest": child["result_digest"]
                        if isinstance(child["result_digest"], str)
                        and re.fullmatch(r"[0-9a-f]{64}", child["result_digest"])
                        else None,
                        "result_text": _synthesis_evidence_text(
                            child["result_text"], limit=8_000
                        )
                        if child["task_state"] == "COMPLETED"
                        else "",
                        "sources_read": evidence_by_child.get(str(child["task_id"]), []),
                    }
                    for child in children
                ],
            }

    def retry_link_task_synthesis(
        self, task_id: str, *, error_code: str, max_attempts: int = 2
    ) -> bool:
        """Schedule one bounded retry; return False when the retry budget is exhausted."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", error_code):
            raise ValueError("invalid synthesis error code")
        if not 1 <= max_attempts <= 3:
            raise ValueError("synthesis retry limit is invalid")
        now = utc_now()
        with self._tx() as db:
            row = db.execute(
                "SELECT state,attempts FROM link_task_syntheses WHERE task_id=?",
                (task_id,),
            ).fetchone()
            task = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            run = db.execute(
                "SELECT status FROM link_task_runs WHERE task_id=?", (task_id,)
            ).fetchone()
            if row is None or task is None or run is None or run["status"] != "RUNNING":
                return False
            if task["state"] not in {"VERIFYING", "RUNNING"}:
                db.execute(
                    "UPDATE link_task_syntheses SET state='CANCELLED',"
                    "provisional_result_text='',conversation_user_text='',updated_at=?,"
                    "last_error='parent_not_active' WHERE task_id=?",
                    (now, task_id),
                )
                return False
            if row["state"] == "WAITING_CHILDREN":
                db.execute(
                    "UPDATE link_task_syntheses SET state='FAILED',"
                    "provisional_result_text='',conversation_user_text='',"
                    "updated_at=?,last_error=? WHERE task_id=?",
                    (now, error_code, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "agent.synthesis.failed",
                    {"state": "FAILED", "error_code": error_code},
                )
                return False
            if row["state"] != "RUNNING":
                return False
            retry = int(row["attempts"]) < max_attempts
            state = "WAITING_CHILDREN" if retry else "FAILED"
            db.execute(
                "UPDATE link_task_syntheses SET state=?,"
                "provisional_result_text=CASE WHEN ?='FAILED' THEN '' ELSE provisional_result_text END,"
                "conversation_user_text=CASE WHEN ?='FAILED' THEN '' ELSE conversation_user_text END,"
                "updated_at=?,last_error=? WHERE task_id=?",
                (state, state, state, now, error_code, task_id),
            )
            if retry and task["state"] == "RUNNING":
                db.execute(
                    "UPDATE tasks SET state='VERIFYING',current_step='waiting_children',"
                    "updated_at=?,last_error=NULL WHERE id=? AND state='RUNNING'",
                    (now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "task.state",
                    {"from": "RUNNING", "to": "VERIFYING", "step": "waiting_children"},
                )
            self._event(
                db,
                task_id,
                "agent.synthesis.retry_scheduled" if retry else "agent.synthesis.failed",
                {"state": state, "error_code": error_code},
            )
            return retry

    def expire_link_task_syntheses(self, limit: int = 8) -> list[dict[str, Any]]:
        """Pause overdue parent synthesis and cancel its unfinished read-only children."""
        if not 1 <= limit <= 32:
            raise ValueError("synthesis expiry limit is invalid")
        now = utc_now()
        paused: list[dict[str, Any]] = []
        with self._tx() as db:
            rows = db.execute(
                "SELECT s.task_id FROM link_task_syntheses AS s "
                "JOIN tasks AS t ON t.id=s.task_id "
                "JOIN link_task_runs AS r ON r.task_id=s.task_id "
                "WHERE s.state='WAITING_CHILDREN' AND s.deadline_at<=? "
                "AND t.state='VERIFYING' AND r.status='RUNNING' "
                "ORDER BY s.deadline_at,s.task_id LIMIT ?",
                (now, limit),
            ).fetchall()
            for row in rows:
                task_id = str(row["task_id"])
                children = db.execute(
                    "SELECT r.task_id,r.status,t.state FROM link_task_runs AS r "
                    "JOIN tasks AS t ON t.id=r.task_id WHERE r.parent_task_id=?",
                    (task_id,),
                ).fetchall()
                active_child_ids: list[str] = []
                for child in children:
                    child_id = str(child["task_id"])
                    child_state = str(child["state"])
                    if child_state in {"COMPLETED", "FAILED", "REJECTED", "CANCELLED"}:
                        continue
                    if child_state in {"PLANNING", "RUNNING", "VERIFYING"}:
                        active_child_ids.append(child_id)
                        db.execute(
                            "INSERT OR IGNORE INTO task_process_cleanup(task_id,state,updated_at) "
                            "VALUES(?,'PENDING',?)",
                            (child_id, now),
                        )
                        self._event(
                            db,
                            child_id,
                            "task.model_process_cleanup_pending",
                            {"reason": "child_wait_timeout"},
                        )
                    pending = db.execute(
                        "SELECT id FROM operation_approvals WHERE task_id=? "
                        "AND status IN ('PENDING','APPROVED')",
                        (child_id,),
                    ).fetchall()
                    db.execute(
                        "UPDATE operation_approvals SET status='EXPIRED',last_error='child_wait_timeout' "
                        "WHERE task_id=? AND status IN ('PENDING','APPROVED')",
                        (child_id,),
                    )
                    db.execute(
                        "UPDATE tasks SET state='CANCELLED',current_step='child_wait_timeout',"
                        "updated_at=?,last_error='child_wait_timeout' WHERE id=?",
                        (now, child_id),
                    )
                    db.execute(
                        "UPDATE link_task_runs SET status='CANCELLED',objective_text=NULL,"
                        "completed_at=?,last_error='child_wait_timeout' WHERE task_id=?",
                        (now, child_id),
                    )
                    self._event(
                        db,
                        child_id,
                        "task.cancelled",
                        {"reason": "parent_child_wait_timeout", "revoked_approval_count": len(pending)},
                    )
                    self._event(
                        db,
                        child_id,
                        "task.state",
                        {"from": child_state, "to": "CANCELLED", "step": "child_wait_timeout"},
                    )
                db.execute(
                    "UPDATE tasks SET state='PAUSED',current_step='child_wait_timeout',"
                    "updated_at=?,last_error='child_wait_timeout' WHERE id=? AND state='VERIFYING'",
                    (now, task_id),
                )
                db.execute(
                    "UPDATE link_task_runs SET status='NEEDS_REVIEW',completed_at=?,"
                    "last_error='child_wait_timeout' WHERE task_id=? AND status='RUNNING'",
                    (now, task_id),
                )
                db.execute(
                    "UPDATE link_task_syntheses SET state='PAUSED',updated_at=?,"
                    "provisional_result_text='',conversation_user_text='',"
                    "last_error='child_wait_timeout' WHERE task_id=? AND state='WAITING_CHILDREN'",
                    (now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "task.state",
                    {"from": "VERIFYING", "to": "PAUSED", "step": "child_wait_timeout"},
                )
                self._event(
                    db,
                    task_id,
                    "agent.synthesis.blocked",
                    {"state": "PAUSED", "reason": "child_wait_timeout"},
                )
                paused.append(
                    {"task_id": task_id, "active_child_task_ids": active_child_ids}
                )
        return paused

    def waiting_link_task_syntheses(self, limit: int = 1) -> list[str]:
        if not 1 <= limit <= 32:
            raise ValueError("synthesis wait limit is invalid")
        with self._lock:
            rows = self._db.execute(
                "SELECT task_id FROM link_task_syntheses "
                "WHERE state IN ('WAITING_CHILDREN','RUNNING') ORDER BY created_at,task_id LIMIT ?",
                (limit,),
            ).fetchall()
        return [str(row["task_id"]) for row in rows]

    def mark_link_task_waiting_approval(self, task_id: str, approval_id: str) -> None:
        now = utc_now()
        with self._tx() as db:
            task = db.execute("SELECT state,recovery_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            run = db.execute("SELECT status FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
            approval = db.execute("SELECT task_id,status,operation,target,arguments_json FROM operation_approvals WHERE id=?", (approval_id,)).fetchone()
            if task is None or run is None or approval is None:
                raise KeyError("Link approval task record is missing")
            metadata = json.loads(task["recovery_json"] or "{}")
            allowed_approval = (
                metadata.get("scope") == "assistant"
                or self._is_computer_child_approval(metadata, approval)
                or (
                    metadata.get("scope") == "development"
                    and approval["operation"] == "mcp:jarvis_dev:approve_plan"
                    and approval["target"].startswith("taskflow:plan:")
                )
                or self._is_registered_patch_approval(db, task_id, metadata, approval)
            )
            if metadata.get("source") != "jarvis_link" or not allowed_approval:
                raise PermissionError("This Link task and approval type cannot enter the approval wait state")
            if task["state"] != "WAITING_APPROVAL" or approval["task_id"] != task_id or approval["status"] != "PENDING":
                raise RuntimeError("Link task approval is not pending for this task")
            if run["status"] not in {"RUNNING", "WAITING_APPROVAL"}:
                raise RuntimeError("Link task is not in a resumable state")
            db.execute("UPDATE link_task_runs SET status='WAITING_APPROVAL',last_error=NULL WHERE task_id=?", (task_id,))
            self._event(db, task_id, "link_task.waiting_approval", {"approval_id": approval_id})

    def resume_link_task_after_approval(self, task_id: str, approval_id: str) -> None:
        now = utc_now()
        with self._tx() as db:
            task = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            run = db.execute("SELECT status FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
            approval = db.execute("SELECT task_id,status,operation,target,arguments_json FROM operation_approvals WHERE id=?", (approval_id,)).fetchone()
            if task is None or run is None or approval is None:
                raise KeyError("Link approval task record is missing")
            if task["state"] != "RUNNING" or run["status"] != "WAITING_APPROVAL":
                raise RuntimeError("Link task did not resume through the approval boundary")
            if approval["task_id"] != task_id or approval["status"] != "CONSUMED":
                raise PermissionError("Link approval was not consumed for this task")
            db.execute("UPDATE link_task_runs SET status='RUNNING',last_error=NULL WHERE task_id=?", (task_id,))
            self._event(db, task_id, "link_task.approval_consumed", {"approval_id": approval_id, "resumed_at": now})

    def reject_link_task_after_approval(self, task_id: str, approval_id: str) -> None:
        with self._tx() as db:
            task = db.execute("SELECT state,recovery_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            run = db.execute("SELECT status FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
            approval = db.execute("SELECT task_id,status,operation,target,arguments_json FROM operation_approvals WHERE id=?", (approval_id,)).fetchone()
            if task is None or run is None or approval is None:
                raise KeyError("Link approval task record is missing")
            metadata = json.loads(task["recovery_json"] or "{}")
            allowed_approval = (
                metadata.get("scope") == "assistant"
                or self._is_computer_child_approval(metadata, approval)
                or (
                    metadata.get("scope") == "development"
                    and approval["operation"] == "mcp:jarvis_dev:approve_plan"
                    and approval["target"].startswith("taskflow:plan:")
                )
                or self._is_registered_patch_approval(db, task_id, metadata, approval)
            )
            if metadata.get("source") != "jarvis_link" or not allowed_approval:
                raise PermissionError("This Link task and approval type cannot record plan rejection")
            if task["state"] not in {"PAUSED", "WAITING_APPROVAL"} or run["status"] != "WAITING_APPROVAL":
                raise RuntimeError("Link task is not waiting for this approval")
            if approval["task_id"] != task_id or approval["status"] != "REJECTED":
                raise PermissionError("Supervisor did not record this task approval as rejected")
            now = utc_now()
            db.execute(
                "UPDATE link_task_runs SET status='REJECTED',objective_text=NULL,"
                "last_error='approval_rejected',result_summary=? WHERE task_id=?",
                ("Rejected by owner; no approved action was executed.", task_id),
            )
            db.execute(
                "UPDATE tasks SET state='REJECTED',current_step='approval_rejected',"
                "updated_at=?,last_error='approval_rejected' WHERE id=?",
                (now, task_id),
            )
            self._event(
                db,
                task_id,
                "task.state",
                {
                    "from": task["state"],
                    "to": "REJECTED",
                    "step": "approval_rejected",
                    "error": "approval_rejected",
                    "verification": {},
                },
            )
            self._event(db, task_id, "link_task.approval_rejected", {"approval_id": approval_id})

    @staticmethod
    def _is_computer_child_approval(metadata: dict[str, Any], approval: sqlite3.Row) -> bool:
        """Recognize only the child's one-app native approval lifecycle.

        Execution revalidates the active parent and exact native grant separately.
        Rejection must remain possible after a restart has paused that parent.
        """
        if metadata.get("scope") != "computer_child":
            return False
        from openjarvis.tasks.computer_children import COMPUTER_TOOLS

        operation = str(approval["operation"] or "")
        if operation not in {f"mcp:jarvis_mac:{tool}" for tool in COMPUTER_TOOLS}:
            return False
        try:
            arguments = json.loads(approval["arguments_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            return False
        if not isinstance(arguments, dict):
            return False
        if operation in {"mcp:jarvis_mac:desktop_status", "mcp:jarvis_mac:desktop_apps"}:
            return not arguments
        app = metadata.get("computer_app")
        return isinstance(app, str) and arguments.get("app") == app

    @staticmethod
    def _is_registered_patch_approval(db: sqlite3.Connection, task_id: str, metadata: dict[str, Any], approval: sqlite3.Row) -> bool:
        """Accept a patch-import wait only when the durable patch and owner binding match."""
        if metadata.get("scope") != "development" or approval["operation"] != "mcp:jarvis_dev:import_project_patch":
            return False
        match = re.fullmatch(r"workspace:([0-9a-f]{32}):patch:([0-9a-f]{64})", approval["target"] or "")
        if not match:
            return False
        try:
            arguments = json.loads(approval["arguments_json"] or "null")
        except (TypeError, json.JSONDecodeError):
            return False
        workspace_id, patch_digest = match.groups()
        if arguments != {"patch_id": arguments.get("patch_id") if isinstance(arguments, dict) else None,
                         "workspace_id": workspace_id, "patch_sha256": patch_digest}:
            return False
        patch_id = arguments.get("patch_id") if isinstance(arguments, dict) else None
        if not isinstance(patch_id, str) or not re.fullmatch(r"[0-9a-f]{32}", patch_id):
            return False
        owner = metadata.get("owner_actor", "")
        try:
            bound = db.execute(
                "SELECT 1 FROM workspace_task_snapshots s JOIN authorized_workspaces w USING(workspace_id) "
                "JOIN workspace_patches p ON p.task_id=s.task_id AND p.workspace_id=s.workspace_id "
                "WHERE s.task_id=? AND s.workspace_id=? AND s.state='STAGED' AND w.owner_actor=? AND w.revoked_at IS NULL "
                "AND p.patch_id=? AND p.state='EXPORTED' AND json_extract(p.patch_json,'$.patch_sha256')=?",
                (task_id, workspace_id, owner, patch_id, patch_digest),
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        return bound is not None

    def link_task_run(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def child_link_tasks(
        self, parent_task_id: str, *, owner_actor: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        """List bounded, owner-matched child task status without prompt content."""
        if not owner_actor or not 1 <= limit <= 10:
            raise ValueError("child task owner or limit is invalid")
        limit = min(limit, MAX_CHILD_TASK_FANOUT)
        with self._lock:
            parent = self._db.execute(
                "SELECT recovery_json FROM tasks WHERE id=?", (parent_task_id,)
            ).fetchone()
            if parent is None:
                raise KeyError(parent_task_id)
            metadata = json.loads(parent["recovery_json"] or "{}")
            if metadata.get("owner_actor") != owner_actor:
                raise PermissionError("parent task belongs to another owner")
            rows = self._db.execute(
                """SELECT r.task_id,r.parent_task_id,r.status,r.scope,r.title,r.created_at,
                          r.started_at,r.completed_at,r.result_digest,r.result_summary,
                          t.state AS task_state,t.current_step,
                          (SELECT event_type FROM task_events e WHERE e.task_id=r.task_id
                           ORDER BY e.seq DESC LIMIT 1) AS latest_event_type,
                          (SELECT created_at FROM task_events e WHERE e.task_id=r.task_id
                           ORDER BY e.seq DESC LIMIT 1) AS latest_event_at,
                          (SELECT COUNT(*) FROM task_events e WHERE e.task_id=r.task_id
                           AND (e.event_type LIKE 'mcp.%' OR e.event_type LIKE 'mac.desktop.%'
                                OR e.event_type LIKE 'development.%'
                                OR e.event_type LIKE 'agent.research.tool_activity'
                                OR e.event_type LIKE 'agent.verification.tool_activity')) AS tool_activity_count,
                          (SELECT payload_json FROM task_events e WHERE e.task_id=r.task_id
                           AND e.event_type IN ('agent.research.tool_activity','agent.verification.tool_activity')
                           ORDER BY e.seq DESC LIMIT 1) AS latest_research_tool_json
                   FROM link_task_runs AS r JOIN tasks AS t ON t.id=r.task_id
                   WHERE r.parent_task_id=? AND r.owner_actor=?
                   ORDER BY r.created_at,r.task_id LIMIT ?""",
                (parent_task_id, owner_actor, limit),
            ).fetchall()
        children: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                child_scope = json.loads(item.get("scope") or "[]")
            except (TypeError, json.JSONDecodeError):
                child_scope = []
            is_research = child_scope == ["research_child"]
            is_verification = child_scope == ["verification_child"]
            active_child_role = child_scope in (
                ["coding_child"], ["code_verification_child"], ["computer_child"]
            )
            item["agent_identity"] = (
                "Codex Computer · scoped native app"
                if child_scope == ["computer_child"]
                else "Codex Coding · isolated source"
                if child_scope == ["coding_child"]
                else "Codex Verification · read-only tests"
                if child_scope == ["code_verification_child"]
                else "Codex Research · public GitHub"
                if is_research
                else "Codex Verification · public GitHub"
                if is_verification
                else "Codex Analysis · task context"
            )
            title = item.pop("title", None)
            if isinstance(title, str) and title.strip():
                from openjarvis.goals.models import sanitize_public_summary

                safe_title = sanitize_public_summary(title, limit=72)
                safe_title = re.sub(
                    r"(?<![\w])/(?:Users|private|tmp|var|home)/[^\s,;!?]+",
                    "[path redacted]",
                    safe_title,
                )
                item["assigned_task_title"] = safe_title[:72]
            else:
                item["assigned_task_title"] = (
                    "Delegated task" if active_child_role else "Read-only delegated task"
                )
            state = item.get("task_state")
            step = item.pop("current_step", None)
            terminal_states = {"CREATED", "COMPLETED", "FAILED", "CANCELLED", "REJECTED"}
            step_summary = (
                ({
                    "codex_link": "Running the independent Codex task.",
                    "codex_research": "Reading owner-authorized public GitHub sources.",
                    "codex_verification": "Independently verifying owner-authorized public-source claims.",
                    "approval": "Waiting for owner approval.",
                    "response_verification": "Verifying the child response.",
                    "worker_interrupted": "Paused after the child worker stopped.",
                }.get(step)
                if state not in terminal_states
                else None)
            )
            item["progress_summary"] = step_summary or {
                "CREATED": "Queued for an independent worker.",
                "PLANNING": "Preparing a read-only analysis.",
                "RUNNING": "Executing an independent read-only task.",
                "VERIFYING": "Checking the child result.",
                "WAITING_APPROVAL": "Waiting for owner approval.",
                "PAUSED": "Paused; owner review is required.",
                "COMPLETED": "Child result is ready.",
                "FAILED": "Child execution failed.",
                "CANCELLED": "Child task was cancelled.",
                "REJECTED": "Child task was rejected.",
            }.get(state, "Child task status is unavailable.")
            if active_child_role:
                if state == "CREATED" and child_scope == ["code_verification_child"]:
                    item["progress_summary"] = (
                        "Queued; starts after the coding child seals its result."
                    )
                elif state == "PLANNING":
                    item["progress_summary"] = "Preparing the delegated task."
                elif state == "RUNNING" and not step_summary:
                    item["progress_summary"] = {
                        "coding_child": "Working on the selected source in an isolated worker.",
                        "code_verification_child": "Checking the sealed source with read-only tests.",
                        "computer_child": "Working in the owner-authorized native app.",
                    }[child_scope[0]]
            item["latest_activity"] = {
                "link_task.started": "Child execution started.",
                "link_task.completed": "Child result completed.",
                "link_task.failed": "Child execution failed.",
                "agent.research.tool_activity": "Read an owner-authorized public repository.",
                "agent.verification.tool_activity": "Re-read an owner-authorized source for verification.",
                "task.state": "Child task state updated.",
                "task.model_process_cleanup_pending": "Child process cleanup is pending.",
                "task.model_process_cleanup_confirmed": "Child process cleanup completed.",
                "development.candidate_sealed": "The coding candidate was sealed for verification.",
                "development.independent_verification": "Independent test evidence was recorded.",
                "development.tests_completed": "A bounded test run finished.",
            }.get(item.get("latest_event_type"), "Child task progress updated.")
            item.pop("latest_event_type", None)
            item["latest_activity_at"] = item.pop("latest_event_at", None)
            tool_count = item.pop("tool_activity_count", 0)
            research_tool_json = item.pop("latest_research_tool_json", None)
            research_tool = None
            if is_research and isinstance(research_tool_json, str):
                try:
                    decoded = json.loads(research_tool_json)
                    target = decoded.get("target") if isinstance(decoded, dict) else None
                    if (
                        isinstance(target, str)
                        and re.fullmatch(
                            r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/"
                            r"[A-Za-z0-9_.-]{1,100}",
                            target,
                        )
                    ):
                        research_tool = f"Read public source {target.removeprefix('https://')}"
                except (TypeError, json.JSONDecodeError):
                    pass
            item["tool_activity_summary"] = (
                research_tool
                if research_tool
                else f"{tool_count} supervised tool events recorded."
                if tool_count
                else "No supervised tool events recorded yet."
                if active_child_role
                else "No external tools were used; this child is read-only."
            )
            if item["status"] == "COMPLETED":
                summary = item.get("result_summary")
                if isinstance(summary, str) and summary.strip():
                    from openjarvis.goals.models import sanitize_public_summary

                    safe_summary = sanitize_public_summary(summary, limit=240)
                    safe_summary = re.sub(
                        r"(?<![\w])/(?:Users|private|tmp|var|home)/[^\s,;!?]+",
                        "[path redacted]",
                        safe_summary,
                    )
                    item["result_summary"] = safe_summary[:240]
                else:
                    item["result_summary"] = None
                digest = item.get("result_digest")
                item["result_digest"] = digest if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) else None
            else:
                item["result_summary"] = None
                item["result_digest"] = None
            children.append(item)
        return children

    def link_task_run_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        """Return a safe, persisted Link task status lookup without exposing its objective."""
        with self._lock:
            row = self._db.execute(
                """SELECT r.*, t.state AS task_state
                   FROM link_task_runs AS r JOIN tasks AS t ON t.id=r.task_id
                   WHERE r.idempotency_key=?""",
                (idempotency_key,),
            ).fetchone()
        return dict(row) if row else None

    def link_conversation_context(
        self,
        task_id: str,
        current_objective: str,
        *,
        max_prior_turns: int = 6,
        max_context_chars: int = 32_000,
    ) -> list[dict[str, str]]:
        """Return persisted owner-bound turns and the current prompt for a Link task.

        Older API clients without a conversation ID remain isolated one-turn prompts.
        Only completed turns for the exact owner and conversation are included.
        """
        current = current_objective.strip() if isinstance(current_objective, str) else ""
        if not current:
            raise ValueError("current conversation turn is required")
        max_prior_turns = max(0, min(int(max_prior_turns), 8))
        max_context_chars = max(1_024, min(int(max_context_chars), 64_000))
        with self._lock:
            task = self._db.execute(
                "SELECT recovery_json FROM tasks WHERE id=?", (task_id,),
            ).fetchone()
            run = self._db.execute(
                "SELECT conversation_id,owner_actor,idempotency_key FROM link_task_runs WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if task is None or run is None:
                raise KeyError("Link conversation task is missing")
            metadata = json.loads(task["recovery_json"] or "{}")
            owner = str(run["owner_actor"] or "")
            conversation_id = str(run["conversation_id"] or "")
            if (
                metadata.get("source") != "jarvis_link"
                or not owner
                or metadata.get("owner_actor") != owner
                or metadata.get("conversation_id") != conversation_id
                or not conversation_id
                or max_prior_turns == 0
            ):
                return [{"role": "user", "content": current}]
            rows = self._db.execute(
                """SELECT role,content FROM link_conversation_messages
                   WHERE owner_actor=? AND conversation_id=? AND idempotency_key<>?
                   ORDER BY seq DESC LIMIT ?""",
                (owner, conversation_id, run["idempotency_key"], max_prior_turns * 2),
            ).fetchall()
        prior = [
            {"role": str(row["role"]), "content": str(row["content"])}
            for row in reversed(rows)
        ]
        # The table commits user/assistant pairs atomically. If an old or
        # partially migrated record violates that invariant, keep only complete pairs.
        if len(prior) % 2:
            prior = prior[1:]
        pairs = [prior[index:index + 2] for index in range(0, len(prior), 2)]
        while pairs and sum(len(message["content"]) for pair in pairs for message in pair) + len(current) > max_context_chars:
            pairs.pop(0)
        history = [message for pair in pairs for message in pair]
        history.append({"role": "user", "content": current})
        return history

    def _queue_cancel_cleanup(
        self, db: sqlite3.Connection, task_id: str, *, now: str, reason: str
    ) -> None:
        """Record cleanup intent in the cancellation transaction, without I/O.

        A confirmed cleanup must not become pending again on a repeated cancel
        or restart. The cleanup worker alone records successful termination.
        """
        if db.execute(
            "INSERT OR IGNORE INTO task_process_cleanup(task_id,state,updated_at) "
            "VALUES(?,'PENDING',?)",
            (task_id, now),
        ).rowcount:
            self._event(
                db, task_id, "task.model_process_cleanup_pending", {"reason": reason}
            )
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='workspace_task_snapshots'"
        ).fetchone() and db.execute(
            "UPDATE workspace_task_snapshots SET state='CLEANUP_PENDING',updated_at=? "
            "WHERE task_id=? AND state IN ('SNAPSHOTTED','STAGED')",
            (now, task_id),
        ).rowcount:
            self._event(
                db, task_id, "workspace.guest_cleanup_pending", {"reason": reason}
            )

    def cancel_link_task(self, task_id: str, *, actor: str) -> dict[str, Any]:
        """Cancel a Link task and revoke any not-yet-consumed approval atomically.

        Cancellation cannot reverse a Mac operation whose one-time dispatch was
        already claimed. In that case it stops the remaining task continuation
        and reports that an operation may already have started.
        """
        now = utc_now()
        with self._tx() as db:
            task = db.execute("SELECT state,recovery_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            run = db.execute("SELECT status FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
            if task is None or run is None:
                raise KeyError(task_id)
            metadata = json.loads(task["recovery_json"] or "{}")
            if metadata.get("source") != "jarvis_link":
                raise PermissionError("Task is not a Jarvis Link task")
            owner = metadata.get("owner_actor")
            if owner and actor != owner and not actor.startswith("api:"):
                raise PermissionError("Task belongs to another paired device")
            state = task["state"]
            terminal = state in {"COMPLETED", "FAILED", "CANCELLED"} or run["status"] in {"COMPLETED", "FAILED", "REJECTED", "CANCELLED"}
            children = db.execute(
                """SELECT r.task_id,r.status,t.state FROM link_task_runs AS r
                   JOIN tasks AS t ON t.id=r.task_id WHERE r.parent_task_id=?
                   AND r.status NOT IN ('COMPLETED','FAILED','REJECTED','CANCELLED')
                   AND t.state IN ('CREATED','PLANNING','RUNNING','VERIFYING','WAITING_APPROVAL','PAUSED')
                   ORDER BY r.created_at,r.task_id LIMIT ?""",
                (task_id, MAX_CHILD_TASK_FANOUT),
            ).fetchall()
            claimed = db.execute(
                "SELECT 1 FROM mcp_approval_dispatches WHERE task_id=? OR task_id IN "
                "(SELECT task_id FROM link_task_runs WHERE parent_task_id=?) LIMIT 1",
                (task_id, task_id),
            ).fetchone() is not None
            if not claimed:
                # Exact SupervisorStore tool approvals are marked CONSUMED
                # before ToolExecutor dispatch. Their arguments are cleared
                # atomically, so cancellation cannot assume the action never
                # started merely because no MCP dispatch row exists.
                claimed = db.execute(
                    "SELECT 1 FROM operation_approvals WHERE status='CONSUMED' AND "
                    "(task_id=? OR task_id IN (SELECT task_id FROM link_task_runs WHERE parent_task_id=?)) LIMIT 1",
                    (task_id, task_id),
                ).fetchone() is not None
            if not claimed:
                claimed = db.execute(
                    "SELECT 1 FROM development_child_grants WHERE (task_id=? OR parent_task_id=?) "
                    "AND (writes>0 OR test_runs>0) LIMIT 1", (task_id, task_id),
                ).fetchone() is not None
            if terminal and not children:
                if state == "CANCELLED":
                    self._queue_cancel_cleanup(
                        db, task_id, now=now, reason="task_cancelled"
                    )
                return {
                    "state": state, "cancelled": state == "CANCELLED",
                    "action_may_have_started": claimed if state == "CANCELLED" else False,
                    "child_task_ids": [],
                }
            if not terminal and state not in {"CREATED", "PLANNING", "RUNNING", "VERIFYING", "WAITING_APPROVAL", "PAUSED"}:
                raise RuntimeError(f"Task cannot be cancelled from {state}")
            cancelled = not terminal
            if cancelled:
                db.execute(
                    "UPDATE tasks SET state='CANCELLED',current_step='cancelled',updated_at=?,last_error='cancelled_by_user' WHERE id=?",
                    (now, task_id),
                )
                pending = db.execute(
                    "SELECT id FROM operation_approvals WHERE task_id=? AND status IN ('PENDING','APPROVED')",
                    (task_id,),
                ).fetchall()
                db.execute(
                    "UPDATE operation_approvals SET status='EXPIRED',last_error='task_cancelled' WHERE task_id=? AND status IN ('PENDING','APPROVED')",
                    (task_id,),
                )
                db.execute(
                    "UPDATE link_task_runs SET status='CANCELLED',objective_text=NULL,completed_at=?,last_error='cancelled_by_user' WHERE task_id=? AND status NOT IN ('COMPLETED','FAILED','REJECTED','CANCELLED')",
                    (now, task_id),
                )
                synthesis = db.execute(
                    "UPDATE link_task_syntheses SET state='CANCELLED',"
                    "provisional_result_text='',conversation_user_text='',updated_at=?,"
                    "last_error='parent_cancelled' WHERE task_id=? "
                    "AND state IN ('WAITING_CHILDREN','RUNNING')",
                    (now, task_id),
                )
                if synthesis.rowcount:
                    self._event(
                        db,
                        task_id,
                        "agent.synthesis.cancelled",
                        {"state": "CANCELLED", "reason": "parent_cancelled"},
                    )
                self._event(db, task_id, "task.cancelled", {
                    "actor": actor,
                    "revoked_approval_count": len(pending),
                    "action_may_have_started": claimed,
                })
                self._event(db, task_id, "task.state", {"from": state, "to": "CANCELLED", "step": "cancelled"})
                for approval in pending:
                    self._event(db, task_id, "approval.expired", {"approval_id": approval["id"], "reason": "task_cancelled"})
            if cancelled or state == "CANCELLED":
                self._queue_cancel_cleanup(
                    db, task_id, now=now, reason="task_cancelled"
                )

            child_task_ids: list[str] = []
            for child in children:
                child_id = str(child["task_id"])
                child_state = str(child["state"])
                child_started = db.execute(
                    "SELECT 1 WHERE EXISTS(SELECT 1 FROM development_child_grants "
                    "WHERE task_id=? AND (writes>0 OR test_runs>0)) OR "
                    "EXISTS(SELECT 1 FROM mcp_approval_dispatches WHERE task_id=?) OR "
                    "EXISTS(SELECT 1 FROM operation_approvals WHERE task_id=? AND status='CONSUMED')",
                    (child_id, child_id, child_id),
                ).fetchone() is not None
                pending_child = db.execute(
                    "SELECT id FROM operation_approvals WHERE task_id=? AND status IN ('PENDING','APPROVED')",
                    (child_id,),
                ).fetchall()
                db.execute(
                    "UPDATE tasks SET state='CANCELLED',current_step='parent_cancelled',updated_at=?,last_error='parent_cancelled' WHERE id=? AND state IN ('CREATED','PLANNING','RUNNING','VERIFYING','WAITING_APPROVAL','PAUSED')",
                    (now, child_id),
                )
                db.execute(
                    "UPDATE operation_approvals SET status='EXPIRED',last_error='parent_cancelled' WHERE task_id=? AND status IN ('PENDING','APPROVED')",
                    (child_id,),
                )
                db.execute(
                    "UPDATE link_task_runs SET status='CANCELLED',objective_text=NULL,completed_at=?,last_error='parent_cancelled' WHERE task_id=? AND status NOT IN ('COMPLETED','FAILED','REJECTED','CANCELLED')",
                    (now, child_id),
                )
                self._event(db, child_id, "task.cancelled", {
                    "actor": actor,
                    "parent_task_id": task_id,
                    "revoked_approval_count": len(pending_child),
                    "reason": "parent_cancelled",
                    "action_may_have_started": child_started,
                })
                self._event(db, child_id, "task.state", {
                    "from": child_state, "to": "CANCELLED", "step": "parent_cancelled",
                })
                self._queue_cancel_cleanup(
                    db, child_id, now=now, reason="parent_cancelled"
                )
                child_task_ids.append(child_id)
            if child_task_ids:
                self._event(db, task_id, "agent.child_tasks.cancelled", {
                    "child_task_ids": child_task_ids,
                    "reason": "owner_cancelled_parent",
                })
            return {
                "state": "CANCELLED" if cancelled else state,
                "cancelled": cancelled,
                "action_may_have_started": claimed if cancelled else False,
                "child_task_ids": child_task_ids,
            }

    def _interrupt_link_execution(
        self, db: sqlite3.Connection, task_id: str, previous: str, *,
        state: str, reason: str, now: str,
    ) -> None:
        """Fence an interrupted Link turn and queue cleanup in its transaction."""
        db.execute(
            "UPDATE tasks SET state=?,current_step=?,updated_at=?,last_error=? WHERE id=?",
            (state, reason, now, reason, task_id),
        )
        db.execute(
            "UPDATE link_task_runs SET status='NEEDS_REVIEW',objective_text=NULL,"
            "completed_at=?,last_error=? WHERE task_id=?",
            (now, reason, task_id),
        )
        pending = db.execute(
            "SELECT id FROM operation_approvals WHERE task_id=? AND status IN ('PENDING','APPROVED')",
            (task_id,),
        ).fetchall()
        db.execute(
            "UPDATE operation_approvals SET status='EXPIRED',last_error=?,arguments_json='{}' "
            "WHERE task_id=? AND status IN ('PENDING','APPROVED')",
            (reason, task_id),
        )
        for approval in pending:
            self._event(db, task_id, "approval.expired", {
                "approval_id": approval["id"], "reason": reason,
            })
        db.execute(
            "INSERT OR IGNORE INTO task_process_cleanup(task_id,state,updated_at) "
            "VALUES(?,'PENDING',?)",
            (task_id, now),
        )
        self._event(db, task_id, "task.model_process_cleanup_pending", {"reason": reason})
        workspace_schema = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_task_snapshots'"
        ).fetchone()
        if workspace_schema and db.execute(
            "UPDATE workspace_task_snapshots SET state='CLEANUP_PENDING',updated_at=? "
            "WHERE task_id=? AND state IN ('SNAPSHOTTED','STAGED')",
            (now, task_id),
        ).rowcount:
            self._event(db, task_id, "workspace.guest_cleanup_pending", {"reason": reason})
        self._event(db, task_id, "link_task.needs_review", {"error": reason})
        self._event(db, task_id, "task.state", {
            "from": previous, "to": state, "step": reason, "error": reason,
        })

    def expire_link_worker_turn(self, task_id: str) -> bool:
        """Expire only the initial durable worker turn, if it still owns execution."""
        with self._tx() as db:
            row = db.execute(
                "SELECT t.state,r.status FROM tasks t JOIN link_task_runs r ON r.task_id=t.id "
                "WHERE t.id=?",
                (task_id,),
            ).fetchone()
            if (
                row is None
                or row["status"] != "RUNNING"
                or row["state"] not in {"RUNNING", "VERIFYING", "WAITING_APPROVAL"}
                or db.execute(
                    "SELECT 1 FROM task_events WHERE task_id=? "
                    "AND event_type='approval.consumed' LIMIT 1",
                    (task_id,),
                ).fetchone()
            ):
                return False
            self._interrupt_link_execution(
                db, task_id, row["state"], state="FAILED", reason="worker_timeout",
                now=utc_now(),
            )
            return True

    def record_model_process_cleanup(
        self, task_id: str, *, confirmed: bool, error_type: str | None = None
    ) -> None:
        """Persist host Codex/MCP process cleanup status for restart recovery."""
        now = utc_now()
        state = "CONFIRMED" if confirmed else "PENDING"
        safe_error = (
            error_type[:80]
            if isinstance(error_type, str) and error_type
            else None
        )
        with self._tx() as db:
            task = db.execute("SELECT state,last_error FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise KeyError(task_id)
            cleanup_row = db.execute(
                "SELECT state FROM task_process_cleanup WHERE task_id=?", (task_id,)
            ).fetchone()
            standard_cleanup = (
                task["state"] == "CANCELLED"
                or (task["state"], task["last_error"])
                in {("FAILED", "worker_timeout"), ("PAUSED", "worker_interrupted")}
            )
            if not standard_cleanup and not (
                cleanup_row is not None and cleanup_row["state"] == "PENDING"
            ):
                raise RuntimeError("process cleanup requires cancellation or worker interruption")
            db.execute(
                "INSERT INTO task_process_cleanup(task_id,state,attempts,last_error,updated_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET "
                "state=excluded.state,attempts=task_process_cleanup.attempts+?,"
                "last_error=excluded.last_error,updated_at=excluded.updated_at",
                (task_id, state, 1 if not confirmed else 0, safe_error, now, 1 if not confirmed else 0),
            )
            self._event(
                db,
                task_id,
                "task.model_process_cleanup_confirmed"
                if confirmed
                else "task.model_process_cleanup_pending",
                {"error_type": safe_error},
            )

    def queue_model_process_cleanup(self, task_id: str, *, error_type: str) -> None:
        """Persist cleanup for a timed-out model call whose cancellation was not confirmed."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", error_type):
            raise ValueError("invalid model cleanup error type")
        now = utc_now()
        with self._tx() as db:
            task = db.execute(
                "SELECT recovery_json FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if task is None:
                raise KeyError(task_id)
            metadata = json.loads(task["recovery_json"] or "{}")
            if metadata.get("source") != "jarvis_link":
                raise PermissionError("model cleanup requires a persisted Link task")
            db.execute(
                "INSERT INTO task_process_cleanup(task_id,state,attempts,last_error,updated_at) "
                "VALUES(?,'PENDING',0,?,?) ON CONFLICT(task_id) DO UPDATE SET "
                "state='PENDING',last_error=excluded.last_error,updated_at=excluded.updated_at",
                (task_id, error_type, now),
            )
            self._event(
                db,
                task_id,
                "task.model_process_cleanup_pending",
                {"reason": error_type},
            )

    def pending_model_process_cleanup_tasks(self, limit: int = 100) -> list[str]:
        """Return durable task-bound process cleanup records awaiting a retry."""
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("process cleanup limit must be an integer")
        limit = min(max(limit, 1), 1000)
        with self._lock:
            rows = self._db.execute(
                "SELECT c.task_id FROM task_process_cleanup c "
                "WHERE c.state='PENDING' "
                "ORDER BY c.updated_at,c.task_id LIMIT ?",
                (limit,),
            ).fetchall()
        return [str(row["task_id"]) for row in rows]

    def create_approval(self, task_id: str, operation: str, target: str, arguments: dict[str, Any], reason: str, ttl_seconds: int = 600) -> tuple[str, str]:
        if not self.task_exists(task_id):
            raise KeyError(f"Unknown task: {task_id}")
        digest = operation_digest(operation, target, arguments)
        approval_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=max(1, ttl_seconds))).isoformat()
        safe_args = canonical_json(_display_args(arguments))
        with self._tx() as db:
            task = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise KeyError(f"Unknown task: {task_id}")
            if task["state"] not in {"CREATED", "PLANNING", "RUNNING", "VERIFYING"}:
                raise RuntimeError(f"Cannot request approval while task is {task['state']}")
            db.execute("INSERT INTO operation_approvals(id,task_id,operation,target,args_digest,safe_args_json,arguments_json,reason,status,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (approval_id, task_id, operation, target, digest, safe_args, canonical_json(arguments), reason[:1000], "PENDING", now.isoformat(), expires))
            old_state = task["state"]
            db.execute("UPDATE tasks SET state='WAITING_APPROVAL',updated_at=? WHERE id=?", (now.isoformat(), task_id))
            self._event(db, task_id, "approval.created", {"approval_id": approval_id, "operation": operation, "target": target, "args_digest": digest, "reason": reason[:1000]})
            self._event(db, task_id, "task.state", {"from": old_state, "to": "WAITING_APPROVAL", "step": "approval"})
        self.schedule_approval_notification(approval_id)
        return approval_id, digest

    def schedule_approval_notification(self, approval_id: str) -> None:
        """Best-effort push for a new pending approval; disabled without credentials."""
        try:
            from openjarvis.server.fcm_notifications import dispatch_pending_approval, service_account_path

            if service_account_path() is None:
                return

            def dispatch() -> None:
                try:
                    dispatch_pending_approval(self.db_path, approval_id)
                except Exception:
                    # Never expose credentials, registration tokens, or args.
                    return

            threading.Thread(target=dispatch, name="jarvis-fcm-notification", daemon=True).start()
        except Exception:
            return

    def expire_approval(self, approval_id: str, *, reason: str = "expired") -> None:
        now = utc_now()
        with self._tx() as db:
            row = db.execute("SELECT task_id,status FROM operation_approvals WHERE id=?", (approval_id,)).fetchone()
            if row is None or row["status"] not in {"PENDING", "APPROVED"}:
                return
            db.execute("UPDATE operation_approvals SET status='EXPIRED',last_error=? WHERE id=? AND status IN ('PENDING','APPROVED')", (reason[:500], approval_id))
            self._event(db, row["task_id"], "approval.expired", {"approval_id": approval_id, "reason": reason[:500]})
            self._terminalize_expired_link_approval(db, row["task_id"], approval_id, now=now)

    def _terminalize_expired_link_approval(
        self, db: sqlite3.Connection, task_id: str, approval_id: str, *, now: str,
    ) -> bool:
        """Make an expired Link approval's wait terminal without resuming or dispatching it."""
        task = db.execute("SELECT state,recovery_json FROM tasks WHERE id=?", (task_id,)).fetchone()
        run = db.execute("SELECT status FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
        if task is None or run is None or task["state"] not in {"WAITING_APPROVAL", "PAUSED"} or run["status"] != "WAITING_APPROVAL":
            return False
        try:
            metadata = json.loads(task["recovery_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            return False
        if metadata.get("source") != "jarvis_link":
            return False
        other = db.execute(
            "SELECT 1 FROM operation_approvals WHERE task_id=? AND id<>? AND status IN ('PENDING','APPROVED') AND expires_at>? LIMIT 1",
            (task_id, approval_id, now),
        ).fetchone()
        if other:
            return False
        previous = task["state"]
        db.execute(
            "UPDATE tasks SET state='FAILED',current_step='approval_expired',updated_at=?,last_error='approval_expired' WHERE id=? AND state IN ('WAITING_APPROVAL','PAUSED')",
            (now, task_id),
        )
        db.execute(
            "UPDATE link_task_runs SET status='FAILED',objective_text=NULL,result_summary='',result_text=NULL,completed_at=?,last_error='approval_expired' WHERE task_id=? AND status='WAITING_APPROVAL'",
            (now, task_id),
        )
        self._event(db, task_id, "link_task.failed", {"error": "approval_expired", "approval_id": approval_id})
        self._event(db, task_id, "task.state", {
            "from": previous, "to": "FAILED", "step": "approval_expired", "error": "approval_expired",
        })
        return True

    def decide_approval(self, approval_id: str, *, decision: str, expected_digest: str, task_id: str, actor: str, nonce: str) -> bool:
        status = "APPROVED" if decision == "approve" else "REJECTED" if decision == "reject" else None
        if status is None: raise ValueError("decision must be approve or reject")
        now = datetime.now(timezone.utc).isoformat()
        with self._tx() as db:
            if actor.startswith("device:") and self.task_owner_actor(task_id) != actor:
                return False
            if db.execute("SELECT 1 FROM operation_approvals WHERE decision_nonce=?", (nonce,)).fetchone():
                return False
            row = db.execute("SELECT task_id,operation,target,args_digest,status,expires_at FROM operation_approvals WHERE id=?", (approval_id,)).fetchone()
            if row is None or row["task_id"] != task_id or row["args_digest"] != expected_digest or row["status"] != "PENDING":
                return False
            if row["expires_at"] <= now:
                db.execute("UPDATE operation_approvals SET status='EXPIRED',last_error='approval expired before decision' WHERE id=? AND status='PENDING'", (approval_id,))
                self._event(db, task_id, "approval.expired", {"approval_id": approval_id, "reason": "decision_after_expiry"})
                self._terminalize_expired_link_approval(db, task_id, approval_id, now=now)
                return False
            cur = db.execute("UPDATE operation_approvals SET status=?,decided_at=?,decided_by=?,decision_nonce=? WHERE id=? AND task_id=? AND args_digest=? AND status='PENDING' AND expires_at>?", (status, now, actor, nonce, approval_id, task_id, expected_digest, now))
            if cur.rowcount != 1: return False
            self._event(db, task_id, "approval.decision", {"approval_id": approval_id, "decision": decision, "actor": actor, "args_digest": expected_digest})
            if row["operation"] == "mcp:jarvis_mac:open_app":
                self._event(db, task_id, "mac.open_app.decision", {
                    "task_id": task_id,
                    "approval_id": approval_id,
                    "operation": row["operation"],
                    "requested_application": row["target"][:120],
                    "decision": decision,
                    "dispatch_claim_outcome": "not_attempted",
                    "execution_attempted": False,
                    "result": status.lower(),
                    "timestamp_utc": now,
                    "process_context": {"pid": os.getpid(), "ppid": os.getppid()},
                })
            if status == "REJECTED":
                db.execute("UPDATE tasks SET state='PAUSED',updated_at=? WHERE id=? AND state='WAITING_APPROVAL'", (now, task_id))
                self._event(db, task_id, "task.state", {"from": "WAITING_APPROVAL", "to": "PAUSED", "step": "approval_rejected"})
            return True

    def consume_approval(self, approval_id: str, *, task_id: str, operation: str, target: str, arguments: dict[str, Any]) -> bool:
        digest = operation_digest(operation, target, arguments)
        now = datetime.now(timezone.utc).isoformat()
        with self._tx() as db:
            cur = db.execute("UPDATE operation_approvals SET status='CONSUMED',consumed_at=?,arguments_json='{}' WHERE id=? AND task_id=? AND operation=? AND target=? AND args_digest=? AND status='APPROVED' AND expires_at>? AND consumed_at IS NULL", (now, approval_id, task_id, operation, target, digest, now))
            if cur.rowcount != 1: return False
            self._event(db, task_id, "approval.consumed", {"approval_id": approval_id, "operation": operation, "target": target, "args_digest": digest})
            row = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None or row["state"] != "WAITING_APPROVAL":
                # Do not let a valid but detached approval execute outside the
                # task's expected lifecycle.
                db.execute("UPDATE operation_approvals SET status='EXPIRED',last_error='task state mismatch' WHERE id=?", (approval_id,))
                self._event(db, task_id, "tool.authorization_denied", {"approval_id": approval_id, "reason": "task_state_mismatch"})
                return False
            db.execute("UPDATE tasks SET state='RUNNING',updated_at=? WHERE id=?", (now, task_id))
            self._event(db, task_id, "task.state", {"from": "WAITING_APPROVAL", "to": "RUNNING", "step": "approved_operation"})
            return True

    def claim_mcp_dispatch(
        self,
        approval_id: str,
        *,
        task_id: str,
        operation: str,
        target: str,
        arguments: dict[str, Any],
    ) -> bool:
        """Atomically claim one post-consumption MCP dispatch in the child process."""
        digest = operation_digest(operation, target, arguments)
        now = datetime.now(timezone.utc).isoformat()
        with self._tx() as db:
            approval = db.execute(
                "SELECT task_id,operation,target,args_digest,status,consumed_at,expires_at FROM operation_approvals WHERE id=?",
                (approval_id,),
            ).fetchone()
            task = db.execute("SELECT state,request_digest,recovery_json,capabilities_json FROM tasks WHERE id=?", (task_id,)).fetchone()
            if (
                approval is None or task is None or approval["task_id"] != task_id
                or approval["operation"] != operation or approval["target"] != target
                or approval["args_digest"] != digest or approval["status"] != "CONSUMED"
                or approval["consumed_at"] is None or approval["expires_at"] <= now
                or task["state"] != "RUNNING"
            ):
                return False
            try:
                metadata = json.loads(task["recovery_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                return False
            source = metadata.get("source")
            if source not in {"agent_chat", "jarvis_link"}:
                return False
            if source == "jarvis_link":
                scope = metadata.get("capability_scope")
                try:
                    scope_json = canonical_json(scope)
                    scope_digest = hashlib.sha256(scope_json.encode("utf-8")).hexdigest()
                    capabilities = json.loads(task["capabilities_json"] or "[]")
                    run = db.execute("SELECT objective_digest,scope,scope_digest,idempotency_key,status FROM link_task_runs WHERE task_id=?", (task_id,)).fetchone()
                except (TypeError, ValueError, json.JSONDecodeError):
                    return False
                if (
                    not is_link_scope(scope)
                    or metadata.get("scope") != scope[0]
                    or metadata.get("scope_digest") != scope_digest
                    or capabilities != sorted(LINK_SCOPE_CAPABILITIES[scope[0]])
                    or run is None
                    or run["objective_digest"] != task["request_digest"]
                    or run["scope"] != scope_json
                    or run["scope_digest"] != scope_digest
                    or run["idempotency_key"] != metadata.get("idempotency_key")
                    or run["status"] != "RUNNING"
                ):
                    return False
            cur = db.execute(
                "INSERT OR IGNORE INTO mcp_approval_dispatches(approval_id,task_id,operation,target,args_digest,claimed_at) VALUES(?,?,?,?,?,?)",
                (approval_id, task_id, operation, target, digest, now),
            )
            if cur.rowcount != 1:
                return False
            self._event(db, task_id, "tool.mcp_approval_dispatch_claimed", {
                "approval_id": approval_id,
                "operation": operation,
                "target": target,
                "args_digest": digest,
            })
            return True

    def task_exists(self, task_id: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is not None

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def events(self, task_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT seq,task_seq,event_type,created_at,payload_json FROM task_events WHERE task_id=? ORDER BY seq", (task_id,)).fetchall()
        return [{"seq":r["seq"],"task_seq":r["task_seq"],"event_type":r["event_type"],"created_at":r["created_at"],"payload":json.loads(r["payload_json"])} for r in rows]

    def events_after(self, task_id: str, after_seq: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        if after_seq < 0 or not 1 <= limit <= 200:
            raise ValueError("event cursor or limit is invalid")
        with self._lock:
            rows = self._db.execute(
                "SELECT seq,task_seq,event_type,created_at,payload_json FROM task_events WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?",
                (task_id, after_seq, limit),
            ).fetchall()
        return [{"seq": r["seq"], "task_seq": r["task_seq"], "event_type": r["event_type"], "created_at": r["created_at"],
                 "payload": json.loads(r["payload_json"])} for r in rows]

    def latest_event(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT seq,task_seq,event_type,created_at,payload_json FROM task_events "
                "WHERE task_id=? ORDER BY seq DESC LIMIT 1", (task_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "seq": row["seq"], "task_seq": row["task_seq"],
            "event_type": row["event_type"], "created_at": row["created_at"],
            "payload": json.loads(row["payload_json"]),
        }

    def event_cursor_matches(self, task_id: str, seq: int, task_seq: int) -> bool:
        if seq == 0 and task_seq == 0:
            return True
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM task_events WHERE task_id=? AND seq=? AND task_seq=?",
                (task_id, seq, task_seq),
            ).fetchone()
        return row is not None

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM operation_approvals WHERE id=?", (approval_id,)).fetchone()
        if not row: return None
        data=dict(row); data["safe_args"] = json.loads(data.pop("safe_args_json")); return data

    def claim_fast_command(
        self, *, request_id: str, requester: str, command: str, target: str,
    ) -> tuple[dict[str, Any], bool]:
        """Durably claim one typed fast command; replays never dispatch it twice."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM fast_command_requests WHERE request_id=?", (request_id,),
            ).fetchone()
            if row is not None:
                existing = dict(row)
                if any(existing[key] != value for key, value in {
                    "requester": requester, "command": command, "target": target,
                }.items()):
                    raise ValueError("fast-command idempotency key conflicts with the original request")
                if existing["state"] == "EXECUTING":
                    try:
                        updated = datetime.fromisoformat(existing["updated_at"])
                    except (TypeError, ValueError):
                        updated = now_dt - timedelta(days=1)
                    if updated.tzinfo is None:
                        updated = updated.replace(tzinfo=timezone.utc)
                    if (now_dt - updated).total_seconds() > 30:
                        db.execute(
                            "UPDATE fast_command_requests SET state='INDETERMINATE',executed=0,success=0,"
                            "summary=?,updated_at=? WHERE request_id=? AND state='EXECUTING'",
                            (
                                "The earlier activation did not record a terminal result. "
                                "Check the Mac before retrying.",
                                now,
                                request_id,
                            ),
                        )
                        row = db.execute(
                            "SELECT * FROM fast_command_requests WHERE request_id=?", (request_id,),
                        ).fetchone()
                        existing = dict(row)
                return existing, False
            db.execute(
                "INSERT INTO fast_command_requests(request_id,requester,command,target,state,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (request_id, requester, command, target, "EXECUTING", now, now),
            )
            row = db.execute(
                "SELECT * FROM fast_command_requests WHERE request_id=?", (request_id,),
            ).fetchone()
        return dict(row), True

    def finish_fast_command(
        self, request_id: str, *, state: str, executed: bool, success: bool, summary: str,
    ) -> dict[str, Any] | None:
        """Persist the real outcome of a claimed typed command exactly once."""
        if state not in {"COMPLETED", "FAILED", "INDETERMINATE"}:
            raise ValueError("invalid terminal fast-command state")
        if success and (state != "COMPLETED" or not executed):
            raise ValueError("successful command requires confirmed completion")
        now = utc_now()
        with self._tx() as db:
            cur = db.execute(
                "UPDATE fast_command_requests SET state=?,executed=?,success=?,summary=?,updated_at=? "
                "WHERE request_id=? AND state='EXECUTING'",
                (state, int(executed), int(success), summary[:500], now, request_id),
            )
            row = db.execute(
                "SELECT * FROM fast_command_requests WHERE request_id=?", (request_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def task_owner_actor(self, task_id: str) -> str | None:
        """Return the consistent canonical device owner, or no device access."""
        with self._lock:
            row = self._db.execute(
                f"SELECT {_TASK_DEVICE_OWNER_SQL} AS owner_actor FROM tasks t "
                "LEFT JOIN link_task_runs r ON r.task_id=t.id WHERE t.id=?",
                (task_id,),
            ).fetchone()
        owner = row["owner_actor"] if row is not None else None
        return owner if isinstance(owner, str) and re.fullmatch(r"device:[0-9a-f]{32}", owner) else None

    def pending_approvals(self, limit: int = 100, *, owner_actor: str | None = None) -> list[dict[str, Any]]:
        if owner_actor is not None and not re.fullmatch(r"device:[0-9a-f]{32}", owner_actor):
            return []
        now = utc_now()
        with self._tx() as db:
            stale = db.execute("SELECT id,task_id FROM operation_approvals WHERE status IN ('PENDING','APPROVED') AND expires_at<=?", (now,)).fetchall()
            for row in stale:
                db.execute("UPDATE operation_approvals SET status='EXPIRED',last_error='approval expired' WHERE id=?", (row["id"],))
                self._event(db, row["task_id"], "approval.expired", {"approval_id": row["id"], "reason": "expired_during_listing"})
                self._terminalize_expired_link_approval(db, row["task_id"], row["id"], now=now)
            # Older versions expired the approval row but left its Link task waiting forever.
            # Reconcile that durable state without replaying or consuming the approval.
            expired_waits = db.execute(
                "SELECT a.id,a.task_id FROM operation_approvals a JOIN tasks t ON t.id=a.task_id "
                "JOIN link_task_runs r ON r.task_id=t.id "
                "WHERE a.status='EXPIRED' AND t.state IN ('WAITING_APPROVAL','PAUSED') AND r.status='WAITING_APPROVAL'"
            ).fetchall()
            for row in expired_waits:
                self._terminalize_expired_link_approval(db, row["task_id"], row["id"], now=now)
            if owner_actor is not None:
                rows = db.execute(
                    "SELECT a.* FROM operation_approvals a JOIN tasks t ON t.id=a.task_id "
                    "LEFT JOIN link_task_runs r ON r.task_id=t.id "
                    f"WHERE a.status='PENDING' AND ({_TASK_DEVICE_OWNER_SQL})=? "
                    "ORDER BY a.created_at LIMIT ?",
                    (owner_actor, max(1, min(limit, 500))),
                ).fetchall()
            else:
                rows = db.execute("SELECT * FROM operation_approvals WHERE status='PENDING' ORDER BY created_at LIMIT ?", (max(1, min(limit, 500)),)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["safe_args"] = json.loads(item.pop("safe_args_json"))
            result.append(item)
        return result

    def recent_tasks(self, limit: int = 100, *, owner_actor: str | None = None) -> list[dict[str, Any]]:
        if owner_actor is not None and not re.fullmatch(r"device:[0-9a-f]{32}", owner_actor):
            return []
        with self._lock:
            bounded_limit = max(1, min(limit, 500))
            if owner_actor is not None:
                rows = self._db.execute(
                    "SELECT t.* FROM tasks t LEFT JOIN link_task_runs r ON r.task_id=t.id "
                    f"WHERE ({_TASK_DEVICE_OWNER_SQL})=? ORDER BY t.updated_at DESC LIMIT ?",
                    (owner_actor, bounded_limit),
                ).fetchall()
            else:
                rows = self._db.execute("SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?", (bounded_limit,)).fetchall()
        return [dict(row) for row in rows]

    def begin_device_pairing(self, ttl_seconds: int = 300) -> tuple[str, str, str]:
        pairing_id = uuid.uuid4().hex
        challenge = uuid.uuid4().hex + uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(seconds=max(30, min(ttl_seconds, 600)))).isoformat()
        with self._tx() as db:
            db.execute(
                "INSERT INTO device_pairings(id,challenge,created_at,expires_at,status) VALUES(?,?,?,?, 'INVITED')",
                (pairing_id, challenge, now.isoformat(), expires),
            )
        return pairing_id, challenge, expires

    def complete_device_pairing(
        self,
        pairing_id: str,
        public_key_b64: str,
        signature_b64: str,
        *,
        device_name: str = "Android companion",
    ) -> dict[str, str]:
        """Validate the phone's one-time signature; never issue a token here."""
        import base64
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        try:
            public_key_data = base64.b64decode(public_key_b64, validate=True)
            signature = base64.b64decode(signature_b64, validate=True)
            public_key = serialization.load_der_public_key(public_key_data)
            if not isinstance(public_key, ec.EllipticCurvePublicKey) or public_key.curve.name != "secp256r1":
                raise ValueError("expected a P-256 ECDSA public key")
        except Exception as exc:
            raise ValueError("invalid public key or signature encoding") from exc

        now = datetime.now(timezone.utc)
        safe_name = " ".join(
            "".join(char for char in str(device_name) if char >= " " and char != "\x7f").split()
        )[:80] or "Android companion"
        fingerprint = "SHA256:" + hashlib.sha256(public_key_data).hexdigest()[:24]
        with self._tx() as db:
            pairing = db.execute("SELECT challenge,expires_at,used_at,status FROM device_pairings WHERE id=?", (pairing_id,)).fetchone()
            if pairing is None or pairing["used_at"] is not None or pairing["status"] != "INVITED" or pairing["expires_at"] <= now.isoformat():
                raise ValueError("pairing challenge is missing, expired, or already used")
            try:
                public_key.verify(signature, pairing["challenge"].encode("utf-8"), ec.ECDSA(hashes.SHA256()))
            except Exception as exc:
                raise ValueError("pairing signature verification failed") from exc
            cur = db.execute(
                "UPDATE device_pairings SET used_at=?,status='PENDING_CONFIRMATION',device_name=?,public_key_b64=?,device_fingerprint=?,requested_at=? WHERE id=? AND status='INVITED' AND used_at IS NULL AND expires_at>?",
                (now.isoformat(), safe_name, public_key_b64, fingerprint, now.isoformat(), pairing_id, now.isoformat()),
            )
            if cur.rowcount != 1:
                raise ValueError("pairing invitation was already used or expired")
        return {"status": "PENDING_CONFIRMATION", "invitation_id": pairing_id, "expires_at": pairing["expires_at"]}

    def pending_device_pairings(self, limit: int = 50) -> list[dict[str, str]]:
        """Return only safe review fields for the local Mac confirmation UI."""
        now = utc_now()
        with self._tx() as db:
            expired = db.execute(
                "UPDATE device_pairings SET status='EXPIRED' WHERE status IN ('INVITED','PENDING_CONFIRMATION') AND expires_at<=?",
                (now,),
            )
            rows = db.execute(
                "SELECT id,status,device_name,device_fingerprint,requested_at,expires_at FROM device_pairings WHERE status='PENDING_CONFIRMATION' ORDER BY requested_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def cancel_device_pairing(self, pairing_id: str) -> str:
        """Cancel an unclaimed invitation or pairing request without touching paired devices."""
        now = datetime.now(timezone.utc)
        with self._tx() as db:
            row = db.execute(
                "SELECT status,expires_at,claim_expires_at,claim_used_at FROM device_pairings WHERE id=?",
                (pairing_id,),
            ).fetchone()
            if row is None:
                raise KeyError(pairing_id)
            status = row["status"]
            if status == "CANCELLED":
                return status
            if status in {"INVITED", "PENDING_CONFIRMATION"} and row["expires_at"] <= now.isoformat():
                db.execute(
                    "UPDATE device_pairings SET status='EXPIRED' WHERE id=? AND status=?",
                    (pairing_id, status),
                )
                return "EXPIRED"
            if status == "APPROVED" and (
                row["claim_used_at"] is not None
                or not row["claim_expires_at"]
                or row["claim_expires_at"] <= now.isoformat()
            ):
                db.execute(
                    "UPDATE device_pairings SET status='EXPIRED' WHERE id=? AND status='APPROVED' AND claim_used_at IS NULL",
                    (pairing_id,),
                )
                return "EXPIRED"
            if status == "TOKEN_ISSUED" or row["claim_used_at"] is not None:
                raise RuntimeError("pairing was already claimed; revoke the device instead")
            if status not in {"INVITED", "PENDING_CONFIRMATION", "APPROVED"}:
                return status
            cur = db.execute(
                "UPDATE device_pairings SET status='CANCELLED',claim_challenge=NULL,claim_expires_at=NULL "
                "WHERE id=? AND status=? AND claim_used_at IS NULL",
                (pairing_id, status),
            )
            if cur.rowcount != 1:
                raise RuntimeError("pairing changed before cancellation was recorded")
        return "CANCELLED"

    def decide_device_pairing(
        self, pairing_id: str, decision: str, *, web_owner_id: str | None = None
    ) -> str:
        """Record the local Mac user's decision; approval only creates a claim challenge."""
        if decision not in {"approve", "reject"}:
            raise ValueError("decision must be approve or reject")
        if web_owner_id is not None and (
            not isinstance(web_owner_id, str)
            or not web_owner_id.strip()
            or len(web_owner_id) > 200
            or any(ord(char) < 0x20 or ord(char) == 0x7f for char in web_owner_id)
        ):
            raise ValueError("Web owner identifier is invalid")
        now = datetime.now(timezone.utc)
        status = "APPROVED" if decision == "approve" else "REJECTED"
        claim_challenge = None
        claim_expires = None
        mapped_owner = web_owner_id.strip() if decision == "approve" and web_owner_id else None
        if decision == "approve":
            claim_challenge = f"openjarvis-device-claim:v1:{pairing_id}:{secrets.token_urlsafe(32)}"
            claim_expires = (now + timedelta(minutes=5)).isoformat()
        with self._tx() as db:
            row = db.execute("SELECT status,expires_at FROM device_pairings WHERE id=?", (pairing_id,)).fetchone()
            if row is None:
                raise KeyError(pairing_id)
            if row["status"] != "PENDING_CONFIRMATION":
                raise RuntimeError("device request is not awaiting local confirmation")
            if row["expires_at"] <= now.isoformat():
                db.execute("UPDATE device_pairings SET status='EXPIRED' WHERE id=? AND status='PENDING_CONFIRMATION'", (pairing_id,))
                return "EXPIRED"
            cur = db.execute(
                "UPDATE device_pairings SET status=?,confirmed_at=?,claim_challenge=?,claim_expires_at=?,web_owner_id=? WHERE id=? AND status='PENDING_CONFIRMATION' AND expires_at>?",
                (status, now.isoformat(), claim_challenge, claim_expires, mapped_owner, pairing_id, now.isoformat()),
            )
            if cur.rowcount != 1:
                raise RuntimeError("device request changed before the decision was recorded")
        return status

    def device_pairing_status(self, pairing_id: str) -> dict[str, str]:
        """Expose non-secret pairing state; an approved state includes a claim challenge, never a token."""
        now = datetime.now(timezone.utc)
        with self._tx() as db:
            row = db.execute(
                "SELECT status,expires_at,claim_challenge,claim_expires_at FROM device_pairings WHERE id=?",
                (pairing_id,),
            ).fetchone()
            if row is None:
                raise KeyError(pairing_id)
            status = row["status"]
            if status in {"INVITED", "PENDING_CONFIRMATION"} and row["expires_at"] <= now.isoformat():
                db.execute("UPDATE device_pairings SET status='EXPIRED' WHERE id=? AND status=?", (pairing_id, status))
                status = "EXPIRED"
            if status == "APPROVED" and row["claim_expires_at"] <= now.isoformat():
                db.execute("UPDATE device_pairings SET status='EXPIRED' WHERE id=? AND status='APPROVED'", (pairing_id,))
                status = "EXPIRED"
        result = {"invitation_id": pairing_id, "status": status}
        if status == "APPROVED":
            result["claim_challenge"] = row["claim_challenge"]
            result["claim_expires_at"] = row["claim_expires_at"]
        return result

    def claim_device_token(self, pairing_id: str, signature_b64: str, *, ttl_days: int = 90) -> dict[str, Any]:
        """Verify the phone's post-confirmation proof and issue one revocable token."""
        import base64
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        try:
            signature = base64.b64decode(signature_b64, validate=True)
        except Exception as exc:
            raise ValueError("invalid claim signature encoding") from exc
        now = datetime.now(timezone.utc)
        device_id = uuid.uuid4().hex
        token = "ojd_" + secrets.token_urlsafe(40)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        expires = (now + timedelta(days=max(1, min(ttl_days, 365)))).isoformat()
        with self._tx() as db:
            row = db.execute(
                "SELECT status,public_key_b64,device_name,claim_challenge,claim_expires_at,claim_used_at,web_owner_id FROM device_pairings WHERE id=?",
                (pairing_id,),
            ).fetchone()
            if row is None or row["status"] != "APPROVED" or row["claim_used_at"] is not None or not row["claim_challenge"] or row["claim_expires_at"] <= now.isoformat():
                raise ValueError("pairing is not approved, claim is expired, or token was already issued")
            try:
                public_key_data = base64.b64decode(row["public_key_b64"], validate=True)
                public_key = serialization.load_der_public_key(public_key_data)
                if not isinstance(public_key, ec.EllipticCurvePublicKey) or public_key.curve.name != "secp256r1":
                    raise ValueError("expected a P-256 ECDSA public key")
                public_key.verify(signature, row["claim_challenge"].encode("utf-8"), ec.ECDSA(hashes.SHA256()))
            except Exception as exc:
                raise ValueError("claim signature verification failed") from exc
            cur = db.execute(
                "UPDATE device_pairings SET status='TOKEN_ISSUED',claim_used_at=?,device_id=? WHERE id=? AND status='APPROVED' AND claim_used_at IS NULL AND claim_expires_at>?",
                (now.isoformat(), device_id, pairing_id, now.isoformat()),
            )
            if cur.rowcount != 1:
                raise ValueError("pairing claim was already consumed")
            db.execute(
                "INSERT INTO paired_devices(id,public_key_b64,token_hash,created_at,expires_at,device_name) VALUES(?,?,?,?,?,?)",
                (device_id, row["public_key_b64"], token_hash, now.isoformat(), expires, row["device_name"] or "Android companion"),
            )
            web_owner_id = row["web_owner_id"]
            if isinstance(web_owner_id, str) and web_owner_id:
                db.execute(
                    "INSERT INTO web_device_mappings(web_owner_id,device_id,pairing_id,created_at) VALUES(?,?,?,?)",
                    (web_owner_id, device_id, pairing_id, now.isoformat()),
                )
        return {"device_id": device_id, "access_token": token, "expires_at": expires, "expires_in_days": max(1, min(ttl_days, 365))}

    def web_device_mapping_ids(self, web_owner_id: str) -> set[str]:
        """Return device IDs explicitly attached to one authenticated Web owner."""
        if not isinstance(web_owner_id, str) or not web_owner_id.strip():
            return set()
        with self._lock:
            rows = self._db.execute(
                "SELECT device_id FROM web_device_mappings WHERE web_owner_id=?",
                (web_owner_id.strip(),),
            ).fetchall()
        return {str(row["device_id"]) for row in rows if row["device_id"]}

    def web_local_owner_device(self, web_owner_id: str, *, create: bool = True) -> dict[str, str] | None:
        """Return the stable browser-owner identity used by a local desktop.

        This identity is not a companion credential. Callers must first
        authenticate the configured Web owner; it exists so local tasks and
        exact-operation approvals do not require a paired phone.
        """
        owner = web_owner_id.strip() if isinstance(web_owner_id, str) else ""
        if not owner:
            return None
        with self._lock:
            row = self._db.execute(
                "SELECT device_id,created_at FROM web_local_owner_devices WHERE web_owner_id=?",
                (owner,),
            ).fetchone()
        if row is None and create:
            now = utc_now()
            with self._tx() as db:
                db.execute(
                    "INSERT OR IGNORE INTO web_local_owner_devices(web_owner_id,device_id,created_at) VALUES(?,?,?)",
                    (owner, secrets.token_hex(16), now),
                )
                row = db.execute(
                    "SELECT device_id,created_at FROM web_local_owner_devices WHERE web_owner_id=?",
                    (owner,),
                ).fetchone()
        if row is None:
            return None
        return {"device_id": str(row["device_id"]), "created_at": str(row["created_at"])}

    def revoke_device_by_pairing(self, pairing_id: str) -> bool:
        """Revoke an issued token associated with a pairing; useful for local UI recovery."""
        now = utc_now()
        with self._tx() as db:
            row = db.execute("SELECT device_id FROM device_pairings WHERE id=?", (pairing_id,)).fetchone()
            if row is None or not row["device_id"]:
                return False
            cur = db.execute("UPDATE paired_devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now, row["device_id"]))
            return cur.rowcount == 1

    def authenticate_device_token(self, token: str) -> str | None:
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        now = utc_now()
        with self._lock:
            row = self._db.execute("SELECT id FROM paired_devices WHERE token_hash=? AND revoked_at IS NULL AND expires_at>?", (token_hash, now)).fetchone()
        return row["id"] if row else None

    def revoke_device(self, device_id: str) -> bool:
        now = utc_now()
        with self._tx() as db:
            cur = db.execute("UPDATE paired_devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now, device_id))
            return cur.rowcount == 1

    def resume_approved_task(self, task_id: str, approval_id: str) -> bool:
        """Explicitly resume a task after restart without replaying the old call."""
        now = utc_now()
        with self._tx() as db:
            task = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            approval = db.execute("SELECT task_id,status,expires_at FROM operation_approvals WHERE id=?", (approval_id,)).fetchone()
            if task is None or approval is None or task["state"] != "PAUSED" or approval["task_id"] != task_id:
                return False
            if approval["status"] != "APPROVED" or approval["expires_at"] <= now:
                return False
            db.execute("UPDATE tasks SET state='WAITING_APPROVAL',updated_at=?,last_error=NULL WHERE id=? AND state='PAUSED'", (now, task_id))
            self._event(db, task_id, "task.explicit_resume", {"approval_id": approval_id, "note": "new user turn required; no action replayed"})
            self._event(db, task_id, "task.state", {"from": "PAUSED", "to": "WAITING_APPROVAL", "step": "explicit_resume"})
            return True

    def recover_after_restart(self) -> None:
        """Pause in-flight work and preserve only durably established approval waits."""
        now = utc_now()
        with self._tx() as db:
            # Older versions recorded cancellation before entering the cleanup
            # helper. Recover a crash in that gap without replaying any work or
            # treating missing process handles as confirmed termination.
            workspace_schema = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='workspace_task_snapshots'"
            ).fetchone()
            missing_guest_cleanup = (
                " OR EXISTS(SELECT 1 FROM workspace_task_snapshots s "
                "WHERE s.task_id=t.id AND s.state IN ('SNAPSHOTTED','STAGED'))"
                if workspace_schema else ""
            )
            cancelled = db.execute(
                "SELECT t.id FROM tasks t JOIN link_task_runs r ON r.task_id=t.id "
                "LEFT JOIN task_process_cleanup c ON c.task_id=t.id "
                "WHERE t.state='CANCELLED' AND (c.task_id IS NULL"
                + missing_guest_cleanup + ")"
            ).fetchall()
            for task in cancelled:
                self._queue_cancel_cleanup(
                    db, task["id"], now=now, reason="cancelled_before_cleanup_recorded"
                )
            # Creation and publication span two stores. A crash before the
            # derived lease is published must not leave an immortal queue item.
            orphans = db.execute(
                "SELECT t.id FROM tasks t JOIN link_task_runs r ON r.task_id=t.id "
                "LEFT JOIN development_child_grants g ON g.task_id=t.id "
                "WHERE t.state='CREATED' AND r.status='CREATED' "
                "AND json_extract(r.scope,'$[0]') IN ('coding_child','code_verification_child') "
                "AND (g.task_id IS NULL OR g.ready!=1)"
            ).fetchall()
            for orphan in orphans:
                db.execute(
                    "UPDATE tasks SET state='FAILED',last_error='delegation_setup_interrupted',updated_at=? WHERE id=?",
                    (now, orphan["id"]),
                )
                db.execute(
                    "UPDATE link_task_runs SET status='FAILED',objective_text=NULL,completed_at=?,"
                    "last_error='delegation_setup_interrupted' WHERE task_id=?", (now, orphan["id"]),
                )
                self._event(db, orphan["id"], "task.state", {
                    "from": "CREATED", "to": "FAILED", "step": "delegation_setup_interrupted",
                })
            interrupted_synthesis = db.execute(
                "SELECT s.task_id FROM link_task_syntheses AS s "
                "JOIN tasks AS t ON t.id=s.task_id "
                "JOIN link_task_runs AS r ON r.task_id=s.task_id "
                "WHERE s.state='RUNNING' AND t.state='RUNNING' AND r.status='RUNNING'"
            ).fetchall()
            for synthesis in interrupted_synthesis:
                task_id = str(synthesis["task_id"])
                db.execute(
                    "UPDATE tasks SET state='VERIFYING',current_step='waiting_children',"
                    "updated_at=?,last_error=NULL WHERE id=? AND state='RUNNING'",
                    (now, task_id),
                )
                db.execute(
                    "INSERT OR IGNORE INTO task_process_cleanup(task_id,state,updated_at) "
                    "VALUES(?,'PENDING',?)",
                    (task_id, now),
                )
                db.execute(
                    "UPDATE link_task_syntheses SET state='WAITING_CHILDREN',updated_at=?,"
                    "last_error='synthesis_interrupted; retrying safely' WHERE task_id=?",
                    (now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "task.state",
                    {"from": "RUNNING", "to": "VERIFYING", "step": "waiting_children"},
                )
                self._event(
                    db,
                    task_id,
                    "agent.synthesis.recovered",
                    {"state": "WAITING_CHILDREN"},
                )
                self._event(
                    db,
                    task_id,
                    "task.model_process_cleanup_pending",
                    {"reason": "synthesis_interrupted"},
                )
            rows = db.execute(
                "SELECT t.id,t.state,r.status AS link_status,s.state AS synthesis_state FROM tasks t "
                "LEFT JOIN link_task_runs r ON r.task_id=t.id "
                "LEFT JOIN link_task_syntheses s ON s.task_id=t.id "
                "WHERE t.state IN ('PLANNING','RUNNING','VERIFYING','WAITING_APPROVAL') "
                "OR (t.state='PAUSED' AND t.last_error='service restart; explicit resume required' "
                "AND r.status='RUNNING')"
            ).fetchall()
            for row in rows:
                if row["link_status"] == "RUNNING" and row["synthesis_state"] == "WAITING_CHILDREN":
                    # The parent has no in-flight process; its checkpoint can resume
                    # after its child tasks have either completed or been reviewed.
                    continue
                if row["link_status"] == "RUNNING":
                    self._interrupt_link_execution(
                        db, row["id"], row["state"], state="PAUSED",
                        reason="worker_interrupted", now=now,
                    )
                    continue
                db.execute("UPDATE tasks SET state='PAUSED',updated_at=?,last_error='service restart; explicit resume required' WHERE id=?",(now,row["id"]))
                self._event(db,row["id"],"task.recovered_paused",{"previous_state":row["state"]})
            interrupted_parents = db.execute(
                "SELECT DISTINCT p.id FROM tasks AS p "
                "JOIN link_task_syntheses AS s ON s.task_id=p.id "
                "JOIN link_task_runs AS pr ON pr.task_id=p.id "
                "JOIN link_task_runs AS c ON c.parent_task_id=p.id "
                "JOIN tasks AS ct ON ct.id=c.task_id "
                "WHERE s.state='WAITING_CHILDREN' AND p.state='VERIFYING' "
                "AND pr.status='RUNNING' AND (ct.state='PAUSED' OR c.status='NEEDS_REVIEW')"
            ).fetchall()
            for parent in interrupted_parents:
                task_id = str(parent["id"])
                db.execute(
                    "UPDATE tasks SET state='PAUSED',current_step='child_interrupted',"
                    "updated_at=?,last_error='child_interrupted' WHERE id=? AND state='VERIFYING'",
                    (now, task_id),
                )
                db.execute(
                    "UPDATE link_task_runs SET status='NEEDS_REVIEW',completed_at=?,"
                    "last_error='child_interrupted' WHERE task_id=? AND status='RUNNING'",
                    (now, task_id),
                )
                db.execute(
                    "UPDATE link_task_syntheses SET state='PAUSED',updated_at=?,"
                    "provisional_result_text='',conversation_user_text='',"
                    "last_error='child_interrupted' WHERE task_id=? AND state='WAITING_CHILDREN'",
                    (now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "task.state",
                    {"from": "VERIFYING", "to": "PAUSED", "step": "child_interrupted"},
                )
                self._event(
                    db,
                    task_id,
                    "agent.synthesis.blocked",
                    {"state": "PAUSED", "reason": "child_interrupted"},
                )
            expired = db.execute(
                "SELECT id,task_id FROM operation_approvals "
                "WHERE status='PENDING' AND expires_at<=?", (now,),
            ).fetchall()
            for approval in expired:
                db.execute(
                    "UPDATE operation_approvals SET status='EXPIRED',last_error='expired' WHERE id=?",
                    (approval["id"],),
                )
                self._event(db, approval["task_id"], "approval.expired", {
                    "approval_id": approval["id"], "reason": "expired",
                })
                self._terminalize_expired_link_approval(
                    db, approval["task_id"], approval["id"], now=now,
                )

    def close(self) -> None:
        with self._lock: self._db.close()


__all__ = ["SupervisorStore", "TaskContext", "bind_task", "current_task_context", "get_supervisor_store", "operation_target", "requires_approval", "operation_digest", "canonical_json", "TASK_STATES"]
