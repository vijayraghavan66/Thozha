"""SupervisorPort implementation over OpenJarvis's real SupervisorStore (public methods only).

What it does:
- queues remote task objectives through the canonical owner-bound Link task API;
- forwards approval decisions to the store, which enforces exact digest, expiry, and single use;
- records cancellation and progress events.

What it never does: execute tools, build shell commands, read approval arguments to act on them, or
create approvals. An independently configured Supervisor runner can execute its queued tasks; the adapter
does not start one. The supervisor's own authorization boundary stays authoritative. OpenJarvis code and
its database schema are not modified; the adapter keeps its idempotency records in its own SQLite file.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .supervisor import ApprovalRecord


class SupervisorRefused(RuntimeError):
    """The supervisor refused a request. The message is a fixed, non-secret reason."""


def _to_unix_ms(iso_text: str) -> int:
    parsed = datetime.fromisoformat(iso_text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


class OpenJarvisSupervisorAdapter:
    def __init__(self, store: Any, mapping_db: str | Path, actor: str = "jarvis-link:companion") -> None:
        self.store = store
        self.actor = actor
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(mapping_db), check_same_thread=False)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS submit_keys(idempotency_key TEXT PRIMARY KEY, task_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS decision_keys(idempotency_key TEXT PRIMARY KEY, result_json TEXT NOT NULL);
            """
        )
        self._db.commit()

    # --- SupervisorPort -------------------------------------------------------------------------------
    def submit_task(self, *, objective: str, capability_scope: list[str], idempotency_key: str,
                    requester_device_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f]{32}", requester_device_id or ""):
            raise SupervisorRefused("task requester device ID is invalid")
        owner = "device:" + requester_device_id
        with self._lock:
            row = self._db.execute("SELECT task_id FROM submit_keys WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            prior = self.store.link_task_run_by_idempotency_key(idempotency_key)
            if row is not None and (prior is None or prior["task_id"] != row[0]):
                # Never adopt old create_task-only records or a replaced mapping.
                raise SupervisorRefused("task mapping has no consistent owner-bound Link run")
            if prior is not None and self.store.task_owner_actor(prior["task_id"]) != owner:
                raise SupervisorRefused("task idempotency key belongs to another companion")
            try:
                run = self.store.create_link_task(
                    objective, capability_scope=list(capability_scope),
                    idempotency_key=idempotency_key, owner_actor=owner,
                )
            except (ValueError, PermissionError) as exc:
                raise SupervisorRefused("supervisor refused the task scope, owner, or idempotency binding") from exc
            task_id = run["task_id"]
            if self.store.task_owner_actor(task_id) != owner:
                raise SupervisorRefused("supervisor did not bind the task owner")
            self._db.execute("INSERT OR IGNORE INTO submit_keys(idempotency_key, task_id) VALUES(?, ?)", (idempotency_key, task_id))
            self._db.commit()
            recorded = self._db.execute("SELECT task_id FROM submit_keys WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if recorded is None or recorded[0] != task_id:
                raise SupervisorRefused("task mapping changed during submission")
        task = self.store.get_task(task_id)
        if task is None:
            raise SupervisorRefused("supervisor did not record the task")
        return {"task_id": task_id, "state": task["state"], "simulated": False}

    def get_approval(self, approval_id: str) -> ApprovalRecord | None:
        row = self.store.approval(approval_id)
        if row is None:
            return None
        return ApprovalRecord(
            approval_id=row["id"],
            task_id=row["task_id"],
            operation=row["operation"],
            target=row["target"],
            arguments_digest=row["args_digest"],
            expires_at_unix_ms=_to_unix_ms(row["expires_at"]),
            status=row["status"],
        )

    def list_pending_approvals(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.store.pending_approvals(100)
        return [
            {
                "approval_id": row["id"],
                "task_id": row["task_id"],
                "operation": row["operation"],
                "target": row["target"],
                "canonical_arguments_digest": row["args_digest"],
                "expires_at_unix_ms": _to_unix_ms(row["expires_at"]),
                "redacted_summary": (str(row.get("reason") or "Exact operation requires approval.") + " Arguments: " + str(row.get("safe_args") or {}))[:500],
            }
            for row in rows
            if row["task_id"] == task_id and row["status"] == "PENDING"
        ]

    def decide_approval(self, *, task_id: str, approval_id: str, decision: str,
                        expected_arguments_digest: str, idempotency_key: str,
                        requester_device_id: str,
                        continuation_objective: str | None = None) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-f]{32}", requester_device_id or ""):
            raise SupervisorRefused("approval requester device ID is invalid")
        request_digest = hashlib.sha256(json.dumps({
            "task_id": task_id, "approval_id": approval_id, "decision": decision,
            "expected_arguments_digest": expected_arguments_digest,
            "requester_device_id": requester_device_id,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        with self._lock:
            if self.store.task_owner_actor(task_id) != "device:" + requester_device_id:
                raise SupervisorRefused("approval task belongs to another companion")
            cached = self._db.execute("SELECT result_json FROM decision_keys WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if cached is not None:
                prior = json.loads(cached[0])
                if prior.get("requester_device_id") != requester_device_id:
                    raise SupervisorRefused("approval idempotency key belongs to another companion")
                if prior.get("request_digest") != request_digest:
                    raise SupervisorRefused("approval idempotency key has a different or unbound request")
                prior.pop("requester_device_id", None)
                prior.pop("request_digest", None)
                return prior
            accepted = self.store.decide_approval(
                approval_id, decision=decision, expected_digest=expected_arguments_digest,
                task_id=task_id, actor="device:" + requester_device_id, nonce=idempotency_key,
            )
            if not accepted:
                raise SupervisorRefused("supervisor refused the approval decision (digest, expiry, status, or replay)")
            status = self.store.approval(approval_id)["status"]
            result = {"task_id": task_id, "approval_id": approval_id, "status": status,
                      "simulated": False, "requester_device_id": requester_device_id,
                      "request_digest": request_digest}
            self._db.execute("INSERT INTO decision_keys(idempotency_key, result_json) VALUES(?, ?)", (idempotency_key, json.dumps(result, sort_keys=True)))
            self._db.commit()
            return {k: v for k, v in result.items() if k not in {"requester_device_id", "request_digest"}}

    def cancel_task(self, task_id: str, idempotency_key: str) -> dict[str, Any]:
        with self._lock:
            submitted = self._db.execute("SELECT 1 FROM submit_keys WHERE task_id=?", (task_id,)).fetchone()
            owner = self.store.task_owner_actor(task_id)
            if submitted is None or owner is None:
                raise SupervisorRefused("unknown or unbound task")
            try:
                result = self.store.cancel_link_task(task_id, actor=owner)
            except (KeyError, ValueError, PermissionError, RuntimeError) as exc:
                raise SupervisorRefused("supervisor refused task cancellation") from exc
            return {"task_id": task_id, **result}

    def report_progress(self, task_id: str, stage: str, result_digest: str = "") -> dict[str, Any]:
        if self.store.get_task(task_id) is None:
            raise SupervisorRefused("unknown task")
        self.store.record_event(task_id, "link.progress", {"stage": stage[:64], "result_digest": result_digest[:64]})
        return {"task_id": task_id, "stage": stage[:64]}
