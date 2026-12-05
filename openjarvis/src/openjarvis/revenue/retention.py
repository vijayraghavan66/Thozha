"""Bounded retention for registered Revenue execution copies.

This module never accepts a deletion path from a request. Customer presets,
shared Codex homes, commercial records and provider storage are outside its
cleanup scope. Local deletion is logical removal, not a claim of secure erasure.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openjarvis.core.paths import get_config_dir
from openjarvis.revenue.policy import SERVICE
from openjarvis.revenue.store import (
    RevenueConflict,
    RevenueError,
    RevenueNotFound,
    RevenueStore,
    digest,
)
from openjarvis.security.private_files import (
    check_private_directory,
    delete_private_file,
    private_directory_identity,
    read_private_bytes,
)
from openjarvis.tasks.dev_capability import _check_relative
from openjarvis.tasks.supervisor import canonical_json

_ID = re.compile(r"[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "REJECTED"}
_MAX_ATTEMPTS = 8
_MAX_TASKS = 24
_POLICY_KEYS = {
    "version",
    "customer_id",
    "record_mode",
    "revision",
    "source_retention_days",
    "artifact_retention_days",
    "policy_digest",
    "source_retention_scope",
    "retained_records",
    "provider_retention",
}


def _instant(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _manifest(value) -> dict[str, str]:
    if not isinstance(value, dict) or not 0 < len(value) <= SERVICE["max_files"]:
        raise RevenueConflict("Registered source manifest is invalid")
    for name, sha in value.items():
        if (
            not isinstance(name, str)
            or len(name) > 240
            or not isinstance(sha, str)
            or not _SHA.fullmatch(sha)
        ):
            raise RevenueConflict("Registered source manifest is invalid")
        parts = _check_relative(name)
        if any(part.startswith(".") for part in parts):
            raise RevenueConflict("Registered source paths cannot be hidden")
    return value


def _directory_identity(path: Path) -> list[int]:
    return list(private_directory_identity(path))


class RevenueRetention:
    """Use the Supervisor transaction/owner boundary for policy and cleanup."""

    def __init__(self, supervisor, artifacts=None, *, clock=time.time):
        self.supervisor, self.artifacts, self.clock = supervisor, artifacts, clock
        self.store = RevenueStore(supervisor)
        with supervisor._lock:
            db = supervisor._db
            # Individual statements do not implicitly commit an outer mutation.
            db.execute("""CREATE TABLE IF NOT EXISTS revenue_customer_retention(
                owner_actor TEXT NOT NULL,customer_id TEXT NOT NULL,record_mode TEXT NOT NULL,
                revision INTEGER NOT NULL,policy_json TEXT NOT NULL,policy_digest TEXT NOT NULL,
                created_at TEXT NOT NULL,PRIMARY KEY(owner_actor,customer_id,record_mode,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS revenue_job_retention(
                job_id TEXT PRIMARY KEY,owner_actor TEXT NOT NULL,customer_id TEXT NOT NULL,
                record_mode TEXT NOT NULL,policy_json TEXT NOT NULL,policy_digest TEXT NOT NULL,
                state TEXT NOT NULL,source_started_at TEXT,source_expires_at TEXT,
                blockers_json TEXT NOT NULL DEFAULT '[]',receipts_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,updated_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS revenue_retention_copies(
                attempt_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,owner_actor TEXT NOT NULL,
                customer_id TEXT NOT NULL,record_mode TEXT NOT NULL,task_id TEXT,
                root TEXT NOT NULL,root_identity_json TEXT NOT NULL,manifest_json TEXT NOT NULL,
                input_revision TEXT NOT NULL,registered_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS revenue_retention_files(
                attempt_id TEXT NOT NULL,path TEXT NOT NULL,sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,state TEXT NOT NULL,
                PRIMARY KEY(attempt_id,path))""")

    def _customer(self, db, owner, customer_id, mode):
        row = self.store._row(db, owner, "customer", customer_id)
        if row["record_mode"] != mode:
            raise RevenueNotFound("Customer retention policy not found")
        return row

    @staticmethod
    def _policy(owner, customer_id, mode, revision, days):
        value = {
            "version": 1,
            "customer_id": customer_id,
            "record_mode": mode,
            "revision": revision,
            "source_retention_days": days,
            "artifact_retention_days": 7,
            "source_retention_scope": "registered_execution_file_copies",
            "retained_records": [
                "commercial_review_text",
                "bounded_task_results_and_audit_text",
                "source_hashes_and_filenames",
            ],
            "provider_retention": "outside_local_cleanup",
        }
        return dict(value, policy_digest=digest({"owner_actor": owner, **value}))

    def _current_policy(self, db, owner, customer_id, mode):
        self._customer(db, owner, customer_id, mode)
        row = db.execute(
            "SELECT policy_json FROM revenue_customer_retention WHERE owner_actor=? "
            "AND customer_id=? AND record_mode=? ORDER BY revision DESC LIMIT 1",
            (owner, customer_id, mode),
        ).fetchone()
        return (
            json.loads(row[0]) if row else self._policy(owner, customer_id, mode, 0, 7)
        )

    def customer_policy(self, owner, customer_id, mode):
        with self.supervisor._lock:
            return self._current_policy(self.supervisor._db, owner, customer_id, mode)

    def proposal_snapshot(self, db, owner, customer_id, mode):
        """Called inside proposal creation; preserve this exact approved revision."""
        policy = self._current_policy(db, owner, customer_id, mode)
        db.execute(
            "INSERT OR IGNORE INTO revenue_customer_retention VALUES(?,?,?,?,?,?,?)",
            (
                owner,
                customer_id,
                mode,
                policy["revision"],
                canonical_json(policy),
                policy["policy_digest"],
                _instant(self.clock()),
            ),
        )
        return policy

    def update_customer_policy(
        self,
        owner,
        customer_id,
        mode,
        *,
        key,
        source_retention_days,
        expected_revision,
        expected_policy_digest,
    ):
        if (
            type(source_retention_days) is not int
            or not 1 <= source_retention_days <= 7
            or type(expected_revision) is not int
            or expected_revision < 0
            or not isinstance(expected_policy_digest, str)
            or not _SHA.fullmatch(expected_policy_digest)
        ):
            raise RevenueError(
                "Source retention must be 1–7 days with an exact policy revision"
            )
        body = dict(
            customer_id=customer_id,
            record_mode=mode,
            source_retention_days=source_retention_days,
            expected_revision=expected_revision,
            expected_policy_digest=expected_policy_digest,
        )

        def apply(db):
            current = self.proposal_snapshot(db, owner, customer_id, mode)
            if (current["revision"], current["policy_digest"]) != (
                expected_revision,
                expected_policy_digest,
            ):
                raise RevenueConflict(
                    "Customer retention policy changed; review its current revision"
                )
            value = self._policy(
                owner, customer_id, mode, expected_revision + 1, source_retention_days
            )
            db.execute(
                "INSERT INTO revenue_customer_retention VALUES(?,?,?,?,?,?,?)",
                (
                    owner,
                    customer_id,
                    mode,
                    value["revision"],
                    canonical_json(value),
                    value["policy_digest"],
                    _instant(self.clock()),
                ),
            )
            self.store._event(
                db,
                owner,
                "customer",
                customer_id,
                mode,
                "retention_policy_updated",
                "Source retention policy updated for future proposals; approved snapshots are unchanged.",
            )
            return value

        return self.store._mutate(
            owner, key, "customer.retention:" + customer_id, body, apply
        )

    def freeze_job_policy(self, db, owner, job_id, customer_id, mode, snapshot):
        """Freeze only the persisted policy from this job's exact proposal review."""
        job_row = self.store._row(db, owner, "job", job_id)
        job = json.loads(job_row["payload_json"])
        if job_row["record_mode"] != mode or job.get("customer_id") != customer_id:
            raise RevenueNotFound("Job retention policy not found")
        if not isinstance(snapshot, dict) or set(snapshot) != _POLICY_KEYS:
            raise RevenueConflict(
                "Legacy proposal retention policy requires a new explicit review"
            )
        days, revision = snapshot.get("source_retention_days"), snapshot.get("revision")
        if (
            type(days) is not int
            or not 1 <= days <= 7
            or type(revision) is not int
            or revision < 0
            or snapshot != self._policy(owner, customer_id, mode, revision, days)
        ):
            raise RevenueConflict("Approved retention policy binding is invalid")
        history = db.execute(
            "SELECT policy_json FROM revenue_customer_retention WHERE owner_actor=? AND customer_id=? "
            "AND record_mode=? AND revision=?",
            (owner, customer_id, mode, revision),
        ).fetchone()
        if not history or json.loads(history[0]) != snapshot:
            raise RevenueConflict(
                "Approved retention policy revision is not registered"
            )
        prior = db.execute(
            "SELECT * FROM revenue_job_retention WHERE job_id=?", (job_id,)
        ).fetchone()
        if prior:
            if (
                prior["owner_actor"],
                prior["customer_id"],
                prior["record_mode"],
                prior["policy_json"],
            ) != (owner, customer_id, mode, canonical_json(snapshot)):
                raise RevenueConflict(
                    "The accepted job already has a different retention policy"
                )
            return
        now = _instant(self.clock())
        db.execute(
            "INSERT INTO revenue_job_retention(job_id,owner_actor,customer_id,record_mode,policy_json,"
            "policy_digest,state,created_at,updated_at) VALUES(?,?,?,?,?,?,'ACTIVE',?,?)",
            (
                job_id,
                owner,
                customer_id,
                mode,
                canonical_json(snapshot),
                snapshot["policy_digest"],
                now,
                now,
            ),
        )

    def _bound(self, db, owner, job_id):
        job_row = self.store._row(db, owner, "job", job_id)
        job = json.loads(job_row["payload_json"])
        row = db.execute(
            "SELECT * FROM revenue_job_retention WHERE job_id=?", (job_id,)
        ).fetchone()
        if row and (row["owner_actor"], row["customer_id"], row["record_mode"]) != (
            owner,
            job.get("customer_id"),
            job_row["record_mode"],
        ):
            raise RevenueConflict("The job retention identity changed")
        return row, job_row, job

    def status(self, owner, job_id):
        with self.supervisor._lock:
            row, job_row, job = self._bound(self.supervisor._db, owner, job_id)
            if row is None:
                return {
                    "state": "legacy_policy_review_required",
                    "job_id": job_id,
                    "customer_id": job.get("customer_id"),
                    "record_mode": job_row["record_mode"],
                    "policy": None,
                    "policy_digest": None,
                    "execution_allowed": False,
                    "cleanup_complete": False,
                    "blockers": ["legacy_policy_review_required"],
                }
            expired = bool(
                row["source_expires_at"]
                and row["source_expires_at"] <= _instant(self.clock())
            )
            return {
                "state": row["state"].lower(),
                "job_id": job_id,
                "customer_id": row["customer_id"],
                "record_mode": row["record_mode"],
                "policy": json.loads(row["policy_json"]),
                "policy_digest": row["policy_digest"],
                "source_started_at": row["source_started_at"],
                "source_expires_at": row["source_expires_at"],
                "expired": expired,
                "execution_allowed": row["state"] == "ACTIVE" and not expired,
                "cleanup_complete": row["state"] == "CLEANED",
                "blockers": json.loads(row["blockers_json"]),
                "receipts": json.loads(row["receipts_json"]),
                "scope": "registered_execution_source_copies_and_task_archives",
                "preserved": [
                    "customer_originals",
                    "commercial_records_and_hashes",
                    "shared_codex_home",
                    "bounded_task_results_and_audit_text",
                ],
                "independent_retention": ["proposal_attachments"],
                "erasure_claim": "logical_removal_only_no_provider_backup_or_storage_media_guarantee",
            }

    def register_attempt(self, owner, job_id, attempt_id, *, task_id=None):
        """Register only the deterministic Revenue-owned copy of a persisted attempt."""
        if not isinstance(attempt_id, str) or not _ID.fullmatch(attempt_id):
            raise RevenueError("Execution attempt identity is invalid")
        with self.supervisor._tx() as db:
            policy, job_row, job = self._bound(db, owner, job_id)
            if (
                not policy
                or policy["state"] != "ACTIVE"
                or policy["source_expires_at"]
                and policy["source_expires_at"] <= _instant(self.clock())
            ):
                raise RevenueConflict("Source retention no longer permits execution")
            attempt = db.execute(
                "SELECT * FROM revenue_attempts WHERE id=? AND job_id=? AND owner_actor=?",
                (attempt_id, job_id, owner),
            ).fetchone()
            if not attempt or task_id not in {None, attempt["task_id"]}:
                raise RevenueNotFound("Registered execution attempt not found")
            manifest = _manifest(json.loads(attempt["manifest_json"]))
            if digest(manifest) != attempt["input_revision"]:
                raise RevenueConflict("Execution source manifest changed")
            root = get_config_dir() / "revenue_workspaces" / job_id / attempt_id
            identity = _directory_identity(root)
            observed = self._source_inventory(
                {
                    "root": str(root),
                    "job_id": job_id,
                    "attempt_id": attempt_id,
                    "root_identity_json": canonical_json(identity),
                    "manifest_json": canonical_json(manifest),
                },
                [],
            )
            if (
                sum(item["size_bytes"] for item in observed)
                > SERVICE["max_total_bytes"]
                or attempt["status"] != "STAGING"
                and {item["path"] for item in observed} != set(manifest)
            ):
                raise RevenueConflict(
                    "Execution copy is incomplete or exceeds its registered bounds"
                )
            prior = db.execute(
                "SELECT * FROM revenue_retention_copies WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            if prior:
                if (
                    prior["job_id"],
                    prior["owner_actor"],
                    prior["customer_id"],
                    prior["record_mode"],
                    prior["root"],
                    prior["root_identity_json"],
                    prior["manifest_json"],
                    prior["input_revision"],
                ) != (
                    job_id,
                    owner,
                    job["customer_id"],
                    job_row["record_mode"],
                    str(root),
                    canonical_json(identity),
                    canonical_json(manifest),
                    attempt["input_revision"],
                ):
                    raise RevenueConflict("Registered execution copy identity changed")
                if prior["task_id"] not in {None, attempt["task_id"]}:
                    raise RevenueConflict("Registered execution task identity changed")
                db.execute(
                    "UPDATE revenue_retention_copies SET task_id=? WHERE attempt_id=?",
                    (attempt["task_id"], attempt_id),
                )
                return
            db.execute(
                "INSERT INTO revenue_retention_copies VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    attempt_id,
                    job_id,
                    owner,
                    job["customer_id"],
                    job_row["record_mode"],
                    attempt["task_id"],
                    str(root),
                    canonical_json(identity),
                    canonical_json(manifest),
                    attempt["input_revision"],
                    _instant(self.clock()),
                ),
            )
            if not policy["source_started_at"]:
                now = datetime.fromtimestamp(self.clock(), timezone.utc)
                days = json.loads(policy["policy_json"])["source_retention_days"]
                db.execute(
                    "UPDATE revenue_job_retention SET source_started_at=?,source_expires_at=?,updated_at=? WHERE job_id=?",
                    (
                        now.isoformat(),
                        (now + timedelta(days=days)).isoformat(),
                        now.isoformat(),
                        job_id,
                    ),
                )

    def due_jobs(self, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise RevenueError("Retention cleanup batch must contain 1–100 jobs")
        with self.supervisor._lock:
            rows = self.supervisor._db.execute(
                "SELECT owner_actor,job_id,policy_digest AS expected_policy_digest FROM revenue_job_retention "
                "WHERE state='CLEANUP_PENDING' OR (state='ACTIVE' AND source_expires_at<=?) "
                "ORDER BY updated_at,job_id LIMIT ?",
                (_instant(self.clock()), limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def assert_execution(self, owner, job_id, attempt_id, task_id):
        """Read-only dispatch fence; safe inside an existing Supervisor transaction."""
        with self.supervisor._lock:
            db = self.supervisor._db
            policy, job_row, job = self._bound(db, owner, job_id)
            if (
                not policy
                or policy["state"] != "ACTIVE"
                or not policy["source_started_at"]
                or not policy["source_expires_at"]
                or policy["source_expires_at"] <= _instant(self.clock())
            ):
                raise RevenueConflict("Source retention does not permit this execution")
            attempt = db.execute(
                "SELECT * FROM revenue_attempts WHERE id=?", (attempt_id,)
            ).fetchone()
            copy = db.execute(
                "SELECT * FROM revenue_retention_copies WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            if (
                not attempt
                or not copy
                or not task_id
                or (
                    attempt["owner_actor"],
                    attempt["job_id"],
                    attempt["task_id"],
                    attempt["status"],
                )
                != (owner, job_id, task_id, "RUNNING")
                or (
                    copy["owner_actor"],
                    copy["job_id"],
                    copy["task_id"],
                    copy["customer_id"],
                    copy["record_mode"],
                )
                != (
                    owner,
                    job_id,
                    task_id,
                    job.get("customer_id"),
                    job_row["record_mode"],
                )
                or (
                    job.get("attempt_id"),
                    job.get("task_id"),
                    job.get("input_revision"),
                )
                != (attempt_id, task_id, attempt["input_revision"])
                or copy["input_revision"] != attempt["input_revision"]
                or json.loads(copy["manifest_json"])
                != json.loads(attempt["manifest_json"])
            ):
                raise RevenueConflict(
                    "Registered retention source is not bound to the current execution"
                )
            manifest = _manifest(json.loads(copy["manifest_json"]))
            root = get_config_dir() / "revenue_workspaces" / job_id / attempt_id
            if (
                digest(manifest) != attempt["input_revision"]
                or str(root) != copy["root"]
                or _directory_identity(root) != json.loads(copy["root_identity_json"])
            ):
                raise RevenueConflict("Registered execution source identity changed")
            snapshot = db.execute(
                "SELECT s.state,s.manifest_json,w.owner_actor,w.canonical_root,w.scope,w.revoked_at "
                "FROM workspace_task_snapshots s JOIN authorized_workspaces w USING(workspace_id) "
                "WHERE s.task_id=?",
                (task_id,),
            ).fetchone()
            if (
                not snapshot
                or snapshot["owner_actor"] != owner
                or snapshot["canonical_root"] != str(root)
                or snapshot["scope"] != "development"
                or snapshot["revoked_at"] is not None
                or snapshot["state"] not in {"SNAPSHOTTED", "STAGED"}
                or json.loads(snapshot["manifest_json"]) != manifest
            ):
                raise RevenueConflict(
                    "Registered retention source differs from the authorized task workspace"
                )
            return {
                "policy_digest": policy["policy_digest"],
                "source_expires_at": policy["source_expires_at"],
                "input_revision": attempt["input_revision"],
            }

    def _pending(self, owner, job_id, blockers):
        with self.supervisor._tx() as db:
            self._bound(db, owner, job_id)
            db.execute(
                "UPDATE revenue_job_retention SET state='CLEANUP_PENDING',blockers_json=?,updated_at=? WHERE job_id=?",
                (canonical_json(sorted(set(blockers))), _instant(self.clock()), job_id),
            )
        return self.status(owner, job_id)

    def _request(self, owner, job_id, policy_digest, *, requested, key):
        def apply(db):
            row, _job_row, _job = self._bound(db, owner, job_id)
            if not row or row["policy_digest"] != policy_digest:
                raise RevenueConflict(
                    "The exact frozen job retention policy is required"
                )
            if row["state"] != "CLEANED":
                db.execute(
                    "UPDATE revenue_job_retention SET state='CLEANUP_PENDING',updated_at=? WHERE job_id=?",
                    (_instant(self.clock()), job_id),
                )
            return {
                "job_id": job_id,
                "policy_digest": policy_digest,
                "cleanup_requested": True,
            }

        if requested:
            if not key:
                raise RevenueError(
                    "Explicit retention cleanup requires an idempotency key"
                )
            self.store._mutate(
                owner,
                key,
                "job.retention.cleanup:" + job_id,
                {"job_id": job_id, "expected_policy_digest": policy_digest},
                apply,
            )
        else:
            with self.supervisor._tx() as db:
                row, _job_row, _job = self._bound(db, owner, job_id)
                if not row or row["policy_digest"] != policy_digest:
                    raise RevenueConflict(
                        "The exact frozen job retention policy is required"
                    )
                if row["state"] == "ACTIVE" and (
                    not row["source_expires_at"]
                    or row["source_expires_at"] > _instant(self.clock())
                ):
                    raise RevenueConflict(
                        "Source retention has not expired or been explicitly requested"
                    )
                apply(db)

    def _inventory(self, db, owner, job_id):
        policy, job_row, job = self._bound(db, owner, job_id)
        attempts = db.execute(
            "SELECT * FROM revenue_attempts WHERE job_id=? ORDER BY id LIMIT ?",
            (job_id, _MAX_ATTEMPTS + 1),
        ).fetchall()
        if len(attempts) > _MAX_ATTEMPTS:
            raise RevenueConflict("retention_attempt_limit")
        copies, task_ids = [], set()
        for attempt in attempts:
            copy = db.execute(
                "SELECT * FROM revenue_retention_copies WHERE attempt_id=?",
                (attempt["id"],),
            ).fetchone()
            if not copy or (
                copy["owner_actor"],
                copy["customer_id"],
                copy["record_mode"],
                copy["job_id"],
            ) != (owner, job["customer_id"], job_row["record_mode"], job_id):
                raise RevenueConflict("unregistered_or_foreign_execution_copy")
            if (
                attempt["owner_actor"] != owner
                or copy["input_revision"] != attempt["input_revision"]
                or json.loads(copy["manifest_json"])
                != json.loads(attempt["manifest_json"])
            ):
                raise RevenueConflict("execution_copy_binding_changed")
            if copy["task_id"] not in {None, attempt["task_id"]}:
                raise RevenueConflict("execution_task_binding_changed")
            if attempt["task_id"]:
                task_ids.add(attempt["task_id"])
            elif attempt["status"] not in {"STAGING", "FAILED", "CANCELLED"}:
                raise RevenueConflict("execution_task_identity_unknown")
            copies.append(dict(copy, task_id=attempt["task_id"]))
        # Include every descendant, not only the current job's latest attempt.
        pending = list(task_ids)
        while pending:
            task_id = pending.pop()
            if len(task_ids) > _MAX_TASKS:
                raise RevenueConflict("retention_task_limit")
            task = db.execute(
                "SELECT state,recovery_json FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            run = db.execute(
                "SELECT owner_actor,status FROM link_task_runs WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if not task or not run or run["owner_actor"] != owner:
                raise RevenueConflict("foreign_or_unknown_execution_task")
            metadata = json.loads(task["recovery_json"])
            if (
                metadata.get("owner_actor") != owner
                or metadata.get("source") != "jarvis_link"
            ):
                raise RevenueConflict("foreign_or_unknown_execution_task")
            if task["state"] not in _TERMINAL or run["status"] not in _TERMINAL:
                raise RevenueConflict("execution_task_not_terminal")
            children = db.execute(
                "SELECT task_id,owner_actor FROM link_task_runs WHERE parent_task_id=? LIMIT ?",
                (task_id, _MAX_TASKS + 1),
            ).fetchall()
            for child in children:
                if child["owner_actor"] != owner:
                    raise RevenueConflict("foreign_execution_child")
                if child["task_id"] not in task_ids:
                    task_ids.add(child["task_id"])
                    pending.append(child["task_id"])
        roots = {copy["root"] for copy in copies}
        revisions = {copy["input_revision"] for copy in copies}
        for task_id in task_ids:
            snapshot = db.execute(
                "SELECT w.owner_actor,w.canonical_root FROM workspace_task_snapshots s "
                "JOIN authorized_workspaces w USING(workspace_id) WHERE s.task_id=?",
                (task_id,),
            ).fetchone()
            if (
                not snapshot
                or snapshot["owner_actor"] != owner
                or snapshot["canonical_root"] not in roots
            ):
                raise RevenueConflict("execution_source_workspace_binding_changed")
            grant = db.execute(
                "SELECT * FROM development_child_grants WHERE task_id=?", (task_id,)
            ).fetchone()
            if grant and (
                grant["owner_actor"] != owner
                or grant["parent_task_id"] not in task_ids
                or grant["source_digest"] not in revisions
            ):
                raise RevenueConflict("execution_child_source_binding_changed")
        return copies, sorted(task_ids), policy

    def _quiesce(self, owner, task_ids, *, guest_task_ids):
        from openjarvis.engine.codex_sdk import cancel_active_codex_task
        from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

        registry = WorkspaceRegistry(self.supervisor)
        blockers = []
        for task_id in task_ids:
            # A missing cleanup row is unknown, never proof of process exit.
            try:
                self.supervisor.queue_model_process_cleanup(
                    task_id, error_type="revenue_retention"
                )
                result = cancel_active_codex_task(task_id)
                confirmed = isinstance(result, dict) and result.get("confirmed") is True
                self.supervisor.record_model_process_cleanup(
                    task_id,
                    confirmed=confirmed,
                    error_type=None if confirmed else "termination_unconfirmed",
                )
                if not confirmed:
                    blockers.append("model_process_cleanup_pending")
            except Exception:
                blockers.append("model_process_cleanup_pending")
            snapshot = self.supervisor._db.execute(
                "SELECT s.state,w.owner_actor FROM workspace_task_snapshots s "
                "JOIN authorized_workspaces w USING(workspace_id) WHERE s.task_id=?",
                (task_id,),
            ).fetchone()
            if task_id not in guest_task_ids:
                if snapshot is not None:
                    blockers.append("unexpected_research_workspace")
                continue
            if snapshot is None:
                # A development parent/child without its registered snapshot is
                # incomplete evidence, not proof that no guest was contacted.
                blockers.append("worker_cleanup_identity_unknown")
                continue
            if snapshot["owner_actor"] != owner:
                blockers.append("worker_cleanup_identity_unknown")
                continue
            if snapshot["state"] == "CANCELLED":
                event = self.supervisor._db.execute(
                    "SELECT 1 FROM task_events WHERE task_id=? AND event_type='workspace.guest_cleanup_completed' LIMIT 1",
                    (task_id,),
                ).fetchone()
                if event:
                    continue
            try:
                if registry.complete_unstarted_worker_cleanup(task_id, owner):
                    continue
                registry.mark_cancelled(
                    task_id, cleanup_succeeded=False, error_type="revenue_retention"
                )
            except Exception:
                pass
            blockers.append("worker_cleanup_pending")
        return blockers

    def _source_inventory(self, copy, patches):
        root = (
            get_config_dir()
            / "revenue_workspaces"
            / copy["job_id"]
            / copy["attempt_id"]
        )
        if str(root) != copy["root"]:
            raise RevenueConflict("registered_source_root_changed")
        manifest = _manifest(json.loads(copy["manifest_json"]))
        expected = {name: {sha} for name, sha in manifest.items()}
        for patch_row in patches:
            value = json.loads(patch_row["patch_json"])
            if patch_row["import_journal_json"] or patch_row["state"] not in {
                "EXPORTED",
                "IMPORTED",
            }:
                raise RevenueConflict("patch_recovery_pending")
            if value.get("retention_removed") is True:
                continue
            if (
                value.get("base_manifest") != manifest
                or value.get("patch_id") != patch_row["patch_id"]
            ):
                raise RevenueConflict("patch_source_binding_changed")
            if patch_row["state"] == "IMPORTED":
                contents = value.get("contents")
                if not isinstance(contents, dict) or not set(contents).issubset(
                    manifest
                ):
                    raise RevenueConflict("patch_source_binding_changed")
                for name, encoded in contents.items():
                    if (
                        not isinstance(encoded, str)
                        or len(encoded) > (SERVICE["max_file_bytes"] + 2) // 3 * 4
                    ):
                        raise RevenueConflict("patch_source_binding_changed")
                    data = base64.b64decode(encoded, validate=True)
                    sha = hashlib.sha256(data).hexdigest()
                    if (
                        len(data) > SERVICE["max_file_bytes"]
                        or value.get("files", {}).get(name, {}).get("sha256") != sha
                    ):
                        raise RevenueConflict("patch_source_binding_changed")
                    expected[name].add(sha)
        try:
            identity = _directory_identity(root)
        except FileNotFoundError:
            return []
        if identity != json.loads(copy["root_identity_json"]):
            raise RevenueConflict("registered_source_directory_replaced")
        prefixes = {
            "/".join(name.split("/")[:index])
            for name in manifest
            for index in range(1, len(name.split("/")))
        }
        pending, found, inventory = [(root, "")], set(), []
        while pending:
            directory, relative = pending.pop()
            check_private_directory(directory)
            with os.scandir(directory) as entries:
                for item in entries:
                    rel = f"{relative}/{item.name}" if relative else item.name
                    if len(found) > SERVICE["max_files"] + len(prefixes):
                        raise RevenueConflict("unregistered_source_files")
                    value = item.stat(follow_symlinks=False)
                    if (
                        stat.S_ISDIR(value.st_mode)
                        and not getattr(value, "st_file_attributes", 0) & 0x400
                    ):
                        if rel not in prefixes:
                            raise RevenueConflict("unregistered_source_files")
                        pending.append((Path(item.path), rel))
                        found.add(rel)
                        continue
                    if rel not in manifest or not stat.S_ISREG(value.st_mode):
                        raise RevenueConflict("unregistered_or_unsafe_source_file")
                    data = read_private_bytes(
                        Path(item.path), max_bytes=SERVICE["max_file_bytes"]
                    )
                    sha = hashlib.sha256(data).hexdigest()
                    if sha not in expected[rel]:
                        raise RevenueConflict("registered_source_content_changed")
                    inventory.append(
                        {
                            "attempt_id": copy["attempt_id"],
                            "path": rel,
                            "sha256": sha,
                            "size_bytes": len(data),
                        }
                    )
                    found.add(rel)
        if _directory_identity(root) != identity:
            raise RevenueConflict("registered_source_directory_replaced")
        return inventory

    def cleanup(
        self, owner, job_id, *, expected_policy_digest, requested=False, key=None
    ):
        """Continue a durable cleanup intent; preserve all unknown/active content."""
        if type(requested) is not bool:
            raise RevenueError("Retention cleanup request must be explicit")
        self._request(
            owner, job_id, expected_policy_digest, requested=requested, key=key
        )
        with self.supervisor._lock:
            if self.status(owner, job_id)["cleanup_complete"]:
                return self.status(owner, job_id)
            try:
                copies, task_ids, policy = self._inventory(
                    self.supervisor._db, owner, job_id
                )
                from openjarvis.revenue.research import RevenueResearch

                research_ids = RevenueResearch(self.supervisor).task_ids_for_job(
                    owner, job_id
                )
                if len(research_ids) > _MAX_TASKS or set(research_ids) & set(task_ids):
                    raise RevenueConflict("Research cleanup inventory is invalid")
                for task_id in research_ids:
                    task = self.supervisor.get_task(task_id)
                    run = self.supervisor.link_task_run(task_id)
                    if (
                        not task
                        or not run
                        or run["owner_actor"] != owner
                        or task["state"] not in _TERMINAL
                        or run["status"] not in _TERMINAL
                    ):
                        raise RevenueConflict("Research task cleanup is not terminal")
            except (RevenueConflict, ValueError, TypeError):
                return self._pending(
                    owner,
                    job_id,
                    ["registered_execution_binding_or_task_state_unconfirmed"],
                )
            blockers = self._quiesce(
                owner,
                sorted(set(task_ids) | set(research_ids)),
                guest_task_ids=set(task_ids),
            )
            if blockers:
                return self._pending(owner, job_id, blockers)
            db = self.supervisor._db
            patches = []
            for task_id in task_ids:
                task_patches = db.execute(
                    "SELECT p.*,s.workspace_id AS expected_workspace FROM workspace_patches p "
                    "LEFT JOIN workspace_task_snapshots s ON s.task_id=p.task_id "
                    "WHERE p.task_id=? LIMIT 25",
                    (task_id,),
                ).fetchall()
                if len(task_patches) > 24:
                    return self._pending(
                        owner, job_id, ["patch_inventory_exceeds_bound"]
                    )
                patches.extend(task_patches)
            if any(
                row["import_journal_json"]
                or row["state"] not in {"EXPORTED", "IMPORTED"}
                or row["workspace_id"] != row["expected_workspace"]
                for row in patches
            ):
                return self._pending(owner, job_id, ["patch_recovery_pending"])
            inventory = []
            try:
                for copy in copies:
                    inventory.extend(
                        self._source_inventory(
                            copy,
                            [
                                row
                                for row in patches
                                if row["task_id"] == copy["task_id"]
                            ],
                        )
                    )
                artifact_receipts = {}
                if task_ids and self.artifacts is None:
                    return self._pending(
                        owner, job_id, ["artifact_cleanup_unavailable"]
                    )
                for task_id in task_ids:
                    artifact_receipts[task_id] = [
                        item.to_wire()
                        for item in self.artifacts.retention_inventory(
                            task_id, owner[7:]
                        )
                    ]
            except (OSError, RevenueConflict, ValueError, TypeError):
                return self._pending(
                    owner, job_id, ["registered_source_or_archive_changed"]
                )
            # Persist deletion receipts before any file disappears. Partial
            # cleanup/restarts continue this journal without accepting new paths.
            receipts = json.loads(policy["receipts_json"])
            old_artifacts = receipts.get("artifacts", {})
            for task_id, records in artifact_receipts.items():
                known = {
                    item["artifact_id"]: item for item in old_artifacts.get(task_id, [])
                }
                for record in records:
                    previous = known.get(record["artifact_id"])
                    if previous is None and receipts.get("inventory_registered"):
                        return self._pending(
                            owner, job_id, ["archive_inventory_changed"]
                        )
                    if previous and previous != record:
                        return self._pending(owner, job_id, ["archive_receipt_changed"])
                    known[record["artifact_id"]] = record
                old_artifacts[task_id] = list(known.values())
            receipts.update(
                artifacts=old_artifacts,
                inventory_registered=True,
                input_revisions={
                    item["attempt_id"]: item["input_revision"] for item in copies
                },
                original_manifests={
                    item["attempt_id"]: json.loads(item["manifest_json"])
                    for item in copies
                },
                patch_hashes={
                    row["patch_id"]: json.loads(row["patch_json"]).get("patch_sha256")
                    for row in patches
                },
            )
            for item in inventory:
                prior = db.execute(
                    "SELECT sha256,size_bytes,state FROM revenue_retention_files WHERE attempt_id=? AND path=?",
                    (item["attempt_id"], item["path"]),
                ).fetchone()
                if prior and (prior["sha256"], prior["size_bytes"]) != (
                    item["sha256"],
                    item["size_bytes"],
                ):
                    return self._pending(
                        owner, job_id, ["registered_deletion_receipt_changed"]
                    )
                if prior and prior["state"] == "REMOVED":
                    return self._pending(owner, job_id, ["removed_source_reappeared"])
            with self.supervisor._tx() as tx:
                for item in inventory:
                    tx.execute(
                        "INSERT OR IGNORE INTO revenue_retention_files VALUES(?,?,?,?,'PENDING')",
                        (
                            item["attempt_id"],
                            item["path"],
                            item["sha256"],
                            item["size_bytes"],
                        ),
                    )
                tx.execute(
                    "UPDATE revenue_job_retention SET receipts_json=?,updated_at=? WHERE job_id=?",
                    (canonical_json(receipts), _instant(self.clock()), job_id),
                )
            for item in inventory:
                root = (
                    get_config_dir()
                    / "revenue_workspaces"
                    / job_id
                    / item["attempt_id"]
                )
                try:
                    registered_copy = next(
                        copy
                        for copy in copies
                        if copy["attempt_id"] == item["attempt_id"]
                    )
                    delete_private_file(
                        root.joinpath(*item["path"].split("/")),
                        expected_sha256=item["sha256"],
                        max_bytes=SERVICE["max_file_bytes"],
                        expected_ancestor=(
                            root,
                            tuple(json.loads(registered_copy["root_identity_json"])),
                        ),
                    )
                except OSError:
                    return self._pending(owner, job_id, ["source_deletion_pending"])
                with self.supervisor._tx() as tx:
                    tx.execute(
                        "UPDATE revenue_retention_files SET state='REMOVED' WHERE attempt_id=? AND path=?",
                        (item["attempt_id"], item["path"]),
                    )
            try:
                for copy in copies:
                    if self._source_inventory(
                        copy,
                        [row for row in patches if row["task_id"] == copy["task_id"]],
                    ):
                        return self._pending(
                            owner, job_id, ["removed_source_reappeared"]
                        )
            except (OSError, RevenueConflict, ValueError, TypeError):
                return self._pending(
                    owner, job_id, ["registered_source_changed_during_cleanup"]
                )
            for task_id in task_ids:
                try:
                    result = self.artifacts.delete_for_task(
                        task_id,
                        owner[7:],
                        expected_artifacts={
                            item["artifact_id"]: item["archive_sha256"]
                            for item in old_artifacts[task_id]
                        },
                    )
                    if result["pending"]:
                        return self._pending(
                            owner, job_id, ["archive_deletion_pending"]
                        )
                except Exception:
                    return self._pending(owner, job_id, ["archive_deletion_pending"])
            with self.supervisor._tx() as tx:
                # Retain immutable digests/manifests, identities and financial
                # history. Only registered execution byte payloads are removed.
                for task_id in task_ids:
                    tx.execute(
                        "UPDATE workspace_task_snapshots SET snapshot_json='{}' WHERE task_id=?",
                        (task_id,),
                    )
                    tx.execute(
                        "UPDATE development_child_grants SET candidate_json=NULL WHERE task_id=?",
                        (task_id,),
                    )
                for copy in copies:
                    tx.execute(
                        "UPDATE revenue_retention_files SET state='REMOVED' WHERE attempt_id=?",
                        (copy["attempt_id"],),
                    )
                for row in patches:
                    value = json.loads(row["patch_json"])
                    value.pop("patch", None)
                    value.pop("contents", None)
                    value["retention_removed"] = True
                    tx.execute(
                        "UPDATE workspace_patches SET patch_json=? WHERE patch_id=?",
                        (canonical_json(value), row["patch_id"]),
                    )
                receipts["completed_at"] = _instant(self.clock())
                receipts["logical_deletion_only"] = True
                tx.execute(
                    "UPDATE revenue_job_retention SET state='CLEANED',blockers_json='[]',receipts_json=?,updated_at=? WHERE job_id=?",
                    (canonical_json(receipts), _instant(self.clock()), job_id),
                )
                self.store._event(
                    tx,
                    owner,
                    "job",
                    job_id,
                    policy["record_mode"],
                    "source_retention_cleaned",
                    "Registered execution source copies removed; commercial hashes and customer originals retained.",
                )
            return self.status(owner, job_id)
