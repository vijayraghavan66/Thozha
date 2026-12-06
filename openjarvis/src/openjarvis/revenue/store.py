"""Durable business records in the existing Supervisor transaction boundary.

Business reviews reuse Supervisor tasks, operation digests, decisions, events and
notifications. They have no tool capabilities and cannot dispatch a marketplace
operation. External outcomes are explicit evidence records, never retry jobs.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from openjarvis.revenue.models import (
    AcceptanceEvidence, CommercialReview, CustomerInput, DeliveryInput, LedgerInput,
    OpportunityInput, ProposalInput, ReceiptInput,
)
from openjarvis.revenue.policy import SERVICE, assess
from openjarvis.tasks.supervisor import _display_args, canonical_json, operation_digest, utc_now

OWNER = re.compile(r"device:[0-9a-f]{32}\Z")
KEY = re.compile(r"[A-Za-z0-9._~-]{16,128}\Z")
ID = re.compile(r"[0-9a-f]{32}\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
EXPENSES = {"platform_fee", "infrastructure_expense", "proposal_expense"}
REVIEW_KINDS = {"proposal", "delivery"}
KINDS = {"customer", "opportunity", "proposal", "job", "delivery", "ledger"}


class RevenueError(ValueError):
    pass


class RevenueNotFound(RevenueError):
    pass


class RevenueConflict(RevenueError):
    pass


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _financial_source_key(kind: str, reference: str) -> str:
    # A transaction/line-item ID cannot become another cash flow merely by
    # changing its accounting category. Bank/settlement observations are separate
    # and never affect income a second time. Itemized charges need distinct IDs.
    family = "cash_transaction" if kind in EXPENSES | {"customer_payment", "refund"} else kind
    return digest({"family": family, "reference": reference})


def _owner(owner: str) -> None:
    if not isinstance(owner, str) or not OWNER.fullmatch(owner):
        raise RevenueNotFound("Business workspace not found")


def _future(value: str) -> None:
    if datetime.fromisoformat(value) <= datetime.now(timezone.utc):
        raise RevenueConflict("The proposed deadline has already passed")


class RevenueStore:
    def __init__(self, supervisor):
        self.supervisor = supervisor
        self._db, self._lock = supervisor._db, supervisor._lock
        # The same connection is protected by Supervisor's reentrant lock. No
        # implicit executescript commit is permitted inside an active mutation.
        with self._lock:
            if not getattr(supervisor, "_revenue_schema_ready", False):
                self._db.executescript("""
                CREATE TABLE IF NOT EXISTS revenue_entities(
                  id TEXT PRIMARY KEY, owner_actor TEXT NOT NULL, kind TEXT NOT NULL,
                  record_mode TEXT NOT NULL, revision INTEGER NOT NULL,
                  status TEXT NOT NULL, payload_json TEXT NOT NULL, payload_digest TEXT NOT NULL,
                  source_key TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                  UNIQUE(owner_actor,kind,record_mode,source_key));
                CREATE INDEX IF NOT EXISTS revenue_owner_kind
                  ON revenue_entities(owner_actor,kind,updated_at);
                CREATE TABLE IF NOT EXISTS revenue_requests(
                  owner_actor TEXT NOT NULL, request_key TEXT NOT NULL, operation TEXT NOT NULL,
                  request_digest TEXT NOT NULL, response_json TEXT NOT NULL, created_at TEXT NOT NULL,
                  PRIMARY KEY(owner_actor,request_key));
                CREATE TABLE IF NOT EXISTS revenue_reviews(
                  approval_id TEXT PRIMARY KEY REFERENCES operation_approvals(id),
                  owner_actor TEXT NOT NULL, entity_id TEXT NOT NULL REFERENCES revenue_entities(id),
                  kind TEXT NOT NULL, revision INTEGER NOT NULL, record_mode TEXT NOT NULL,
                  payload_digest TEXT NOT NULL, review_json TEXT NOT NULL,
                  task_id TEXT NOT NULL REFERENCES tasks(id), expires_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS revenue_reviews_entity ON revenue_reviews(entity_id);
                CREATE TABLE IF NOT EXISTS revenue_activity(
                  id INTEGER PRIMARY KEY AUTOINCREMENT, owner_actor TEXT NOT NULL,
                  entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, event TEXT NOT NULL,
                  record_mode TEXT NOT NULL, summary TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS revenue_activity_owner ON revenue_activity(owner_actor,id);
                CREATE TABLE IF NOT EXISTS revenue_policy(
                  owner_actor TEXT PRIMARY KEY, review_json TEXT NOT NULL, reviewed_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS revenue_attempts(
                  id TEXT PRIMARY KEY, owner_actor TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES revenue_entities(id),
                  task_id TEXT UNIQUE, input_revision TEXT NOT NULL, manifest_json TEXT NOT NULL,
                  test_manifest_json TEXT NOT NULL, baseline_json TEXT, status TEXT NOT NULL,
                  request_key TEXT NOT NULL, created_at TEXT NOT NULL,
                  UNIQUE(owner_actor,request_key));
                CREATE TABLE IF NOT EXISTS revenue_execution_usage(
                  job_id TEXT PRIMARY KEY REFERENCES revenue_entities(id),
                  writes INTEGER NOT NULL DEFAULT 0, tests INTEGER NOT NULL DEFAULT 0,
                  repairs INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS revenue_receipts(
                  id TEXT PRIMARY KEY, owner_actor TEXT NOT NULL, entity_id TEXT NOT NULL,
                  kind TEXT NOT NULL, record_mode TEXT NOT NULL, revision INTEGER NOT NULL,
                  payload_digest TEXT NOT NULL, approval_id TEXT NOT NULL,
                  provider TEXT NOT NULL, reference TEXT NOT NULL, outcome TEXT NOT NULL,
                  receipt_json TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS revenue_receipt_reference
                  ON revenue_receipts(owner_actor,record_mode,provider,reference);
                CREATE TABLE IF NOT EXISTS revenue_ledger_confirmations(
                  id TEXT PRIMARY KEY, owner_actor TEXT NOT NULL, entry_id TEXT NOT NULL,
                  prior_digest TEXT NOT NULL, prior_json TEXT NOT NULL, confirmation_json TEXT NOT NULL,
                  confirmed_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS revenue_attachments(
                  artifact_id TEXT PRIMARY KEY, owner_actor TEXT NOT NULL,
                  customer_id TEXT NOT NULL REFERENCES revenue_entities(id), record_mode TEXT NOT NULL,
                  filename TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL,
                  status TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                  request_key TEXT NOT NULL, request_digest TEXT NOT NULL,
                  UNIQUE(owner_actor,request_key));
                CREATE INDEX IF NOT EXISTS revenue_attachments_owner
                  ON revenue_attachments(owner_actor,customer_id,status);
                """)
                supervisor._revenue_schema_ready = True

    def _row(self, db, owner: str, kind: str, entity_id: str):
        _owner(owner)
        if kind not in KINDS or not isinstance(entity_id, str) or not ID.fullmatch(entity_id):
            raise RevenueNotFound("Business record not found")
        row = db.execute("SELECT * FROM revenue_entities WHERE id=? AND owner_actor=? AND kind=?",
                         (entity_id, owner, kind)).fetchone()
        if row is None:
            raise RevenueNotFound("Business record not found")
        return row

    @staticmethod
    def _wire(row) -> dict:
        value = json.loads(row["payload_json"])
        value.update({key: row[key] for key in (
            "id", "record_mode", "revision", "status", "payload_digest", "created_at", "updated_at"
        )})
        return value

    def get(self, owner: str, kind: str, entity_id: str) -> dict:
        with self._lock:
            return self._wire(self._row(self._db, owner, kind, entity_id))

    def list(self, owner: str, kind: str, limit: int = 200) -> list[dict]:
        _owner(owner)
        if kind not in KINDS or type(limit) is not int or not 1 <= limit <= 1000:
            raise RevenueError("Invalid business list")
        with self._lock:
            rows = self._db.execute("SELECT * FROM revenue_entities WHERE owner_actor=? AND kind=? "
                                    "ORDER BY updated_at DESC,id LIMIT ?", (owner, kind, limit)).fetchall()
            return [self._wire(row) for row in rows]

    def _event(self, db, owner, kind, entity_id, mode, event, summary):
        db.execute("INSERT INTO revenue_activity(owner_actor,entity_type,entity_id,event,record_mode,summary,created_at) "
                   "VALUES(?,?,?,?,?,?,?)", (owner, kind, entity_id, event, mode, summary, utc_now()))

    def _insert(self, db, owner, kind, mode, payload, *, status="draft", source_key=None,
                entity_id=None, payload_digest=None):
        entity_id, now = entity_id or uuid.uuid4().hex, utc_now()
        db.execute("INSERT INTO revenue_entities VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (entity_id, owner, kind, mode, 1, status, canonical_json(payload),
                    payload_digest or digest(payload), source_key, now, now))
        self._event(db, owner, kind, entity_id, mode, "created", f"{kind.capitalize()} recorded.")
        return self._wire(self._row(db, owner, kind, entity_id))

    def _update(self, db, row, *, payload=None, status=None, revision=None, payload_digest=None):
        db.execute("UPDATE revenue_entities SET payload_json=?,status=?,revision=?,payload_digest=?,updated_at=? WHERE id=?",
                   (canonical_json(payload) if payload is not None else row["payload_json"],
                    status or row["status"], revision or row["revision"], payload_digest or row["payload_digest"],
                    utc_now(), row["id"]))
        return self._wire(self._row(db, row["owner_actor"], row["kind"], row["id"]))

    def _mutate(self, owner: str, key: str, operation: str, body: dict, apply: Callable) -> dict:
        _owner(owner)
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise RevenueError("A 16–128 character URL-safe idempotency key is required")
        request_digest = digest(body)
        with self.supervisor._tx() as db:
            attachment_request = db.execute(
                "SELECT request_digest FROM revenue_attachments WHERE owner_actor=? AND request_key=?", (owner, key)
            ).fetchone()
            if attachment_request and (operation != "attachment.import" or attachment_request[0] != request_digest):
                raise RevenueConflict("The idempotency key is already bound to a different attachment import")
            prior = db.execute("SELECT * FROM revenue_requests WHERE owner_actor=? AND request_key=?", (owner, key)).fetchone()
            if prior is not None:
                if prior["operation"] != operation or prior["request_digest"] != request_digest:
                    raise RevenueConflict("The idempotency key is already bound to a different request")
                return json.loads(prior["response_json"])
            response = apply(db)
            db.execute("INSERT INTO revenue_requests VALUES(?,?,?,?,?,?)",
                       (owner, key, operation, request_digest, canonical_json(response), utc_now()))
            return response

    def create_customer(self, owner: str, key: str, body: dict) -> dict:
        value = CustomerInput.model_validate(body).model_dump()
        return self._mutate(owner, key, "customer.create", value, lambda db: self._insert(
            db, owner, "customer", value["record_mode"], value, status="active"))

    def create_opportunity(self, owner: str, key: str, body: dict) -> dict:
        value = OpportunityInput.model_validate(body).model_dump()
        def apply(db):
            customer = self._row(db, owner, "customer", value["customer_id"])
            if customer["record_mode"] != value["record_mode"]:
                raise RevenueConflict("Customer and opportunity modes differ")
            source_key = digest({"source": value["source"], "reference": value["source_ref"]})
            prior = db.execute("SELECT * FROM revenue_entities WHERE owner_actor=? AND kind='opportunity' "
                               "AND record_mode=? AND source_key=?", (owner, value["record_mode"], source_key)).fetchone()
            if prior:
                stored = json.loads(prior["payload_json"])
                if any(stored.get(name) != item for name, item in value.items()):
                    raise RevenueConflict("This opportunity reference already has different input; review the existing record")
                return self._wire(prior)
            payload = dict(value, assessment=assess(value), customer_name=json.loads(customer["payload_json"])["name"])
            return self._insert(db, owner, "opportunity", value["record_mode"], payload, status="new", source_key=source_key)
        return self._mutate(owner, key, "opportunity.create", value, apply)

    def _proposal_value(self, db, owner, opportunity_id, body):
        value = ProposalInput.model_validate(body).model_dump(exclude_none=True)
        _future(value["deadline_at"])
        opportunity = self._wire(self._row(db, owner, "opportunity", opportunity_id))
        assessment = assess(opportunity)
        if not assessment["eligible"]:
            raise RevenueConflict("Opportunity is outside the supported service: " + " ".join(assessment["reasons"]))
        if value["expected_test_count"] != opportunity["expected_test_count"]:
            raise RevenueConflict("The proposal test count must match the reviewed opportunity")
        if value["amount_minor"] > opportunity["budget_minor"]:
            raise RevenueConflict("Quote exceeds the recorded customer budget")
        if value["deadline_at"] > opportunity["deadline_at"]:
            raise RevenueConflict("Quote exceeds the recorded customer deadline")
        if value["expense_budget_minor"] > opportunity["expense_budget_minor"]:
            raise RevenueConflict("Quote exceeds the reviewed opportunity expense budget")
        from openjarvis.revenue.attachments import ProposalAttachments
        ProposalAttachments(self).validate(db, owner, opportunity["customer_id"],
                                           opportunity["record_mode"], value["attachments"])
        from openjarvis.revenue.retention import RevenueRetention
        value["source_retention_policy"] = RevenueRetention(self.supervisor).proposal_snapshot(
            db, owner, opportunity["customer_id"], opportunity["record_mode"])
        value.update(opportunity_id=opportunity_id, customer_id=opportunity["customer_id"],
                     customer_name=opportunity["customer_name"], record_mode=opportunity["record_mode"])
        return value

    def create_proposal(self, owner: str, key: str, opportunity_id: str, body: dict) -> dict:
        def apply(db):
            value = self._proposal_value(db, owner, opportunity_id, body)
            return self._insert(db, owner, "proposal", value["record_mode"],
                                dict(value, approval_id=None, task_id=None), payload_digest=digest(value))
        return self._mutate(owner, key, "proposal.create", {"opportunity_id": opportunity_id, "proposal": body}, apply)

    @staticmethod
    def _expect(row, revision, payload_digest):
        if type(revision) is not int or row["revision"] != revision or row["payload_digest"] != payload_digest:
            raise RevenueConflict("The review changed; reload its exact current revision")

    @staticmethod
    def _review(row) -> dict:
        value = json.loads(row["payload_json"])
        for field in ("approval_id", "task_id", "change_reason", "receipt", "submitted_at"):
            value.pop(field, None)
        return value

    def _invalidate(self, db, row, reason):
        reviews = db.execute("SELECT r.approval_id,r.task_id FROM revenue_reviews r JOIN operation_approvals a "
                             "ON a.id=r.approval_id WHERE r.entity_id=? AND a.status IN ('PENDING','APPROVED')", (row["id"],)).fetchall()
        for review in reviews:
            db.execute("UPDATE operation_approvals SET status='EXPIRED',last_error=? WHERE id=?", (reason, review["approval_id"]))
            db.execute("UPDATE tasks SET state='CANCELLED',current_step='revenue_review_superseded',updated_at=? WHERE id=?",
                       (utc_now(), review["task_id"]))
            self.supervisor._event(db, review["task_id"], "approval.expired", {"approval_id": review["approval_id"], "reason": reason})

    def _editable(self, db, row):
        if row["status"] in {"submission_unknown", "submitted"}:
            raise RevenueConflict("Reconcile the external outcome before changing this review")
        if row["kind"] == "proposal" and db.execute(
            "SELECT 1 FROM revenue_entities WHERE kind='job' AND owner_actor=? AND json_extract(payload_json,'$.proposal_id')=?",
            (row["owner_actor"], row["id"]),
        ).fetchone():
            raise RevenueConflict("An accepted job freezes this scope; a separately reviewed change order is required")

    def _delivery_active(self, db, owner, row, *, historical=False):
        if row["kind"] != "delivery":
            return
        value = json.loads(row["payload_json"])
        job = self._wire(self._row(db, owner, "job", value["job_id"]))
        states = {"verified", "delivery_prepared", "needs_review", "cancelled"} if historical else {"verified", "delivery_prepared"}
        if (job["status"] not in states
                or job.get("task_id") != value.get("execution_task_id")
                or job.get("candidate_digest") != value.get("candidate_digest")
                or job.get("input_revision") != value.get("input_revision")):
            raise RevenueConflict("The delivery is no longer bound to an active verified job")
        if not historical and (not isinstance(value.get("artifact_expires_at"), str) or value["artifact_expires_at"] <= utc_now()):
            raise RevenueConflict("The exact delivery artifact has expired; a new verified archive is required")
        if not historical:
            from openjarvis.revenue.retention import RevenueRetention
            if not RevenueRetention(self.supervisor).status(owner, value["job_id"])["execution_allowed"]:
                raise RevenueConflict("Source retention or cleanup no longer permits this delivery review")

    def revise_proposal(self, owner, key, entity_id, expected_revision, expected_payload_digest, proposal):
        def apply(db):
            row = self._row(db, owner, "proposal", entity_id)
            self._expect(row, expected_revision, expected_payload_digest)
            self._editable(db, row)
            old = json.loads(row["payload_json"])
            value = self._proposal_value(db, owner, old["opportunity_id"], proposal)
            self._invalidate(db, row, "proposal revised")
            self._event(db, owner, "proposal", entity_id, row["record_mode"], "revised", "A new exact proposal revision requires review.")
            return self._update(db, row, payload=dict(value, approval_id=None, task_id=None), status="draft",
                                revision=row["revision"] + 1, payload_digest=digest(value))
        return self._mutate(owner, key, f"proposal.revise:{entity_id}", {
            "expected_revision": expected_revision, "expected_payload_digest": expected_payload_digest, "proposal": proposal}, apply)

    def request_changes(self, owner, key, kind, entity_id, revision, payload_digest, reason):
        if kind not in REVIEW_KINDS or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 1000:
            raise RevenueError("A bounded change request is required")
        def apply(db):
            row = self._row(db, owner, kind, entity_id)
            self._expect(row, revision, payload_digest)
            self._editable(db, row)
            self._invalidate(db, row, "owner requested changes")
            value = json.loads(row["payload_json"])
            value["change_reason"] = reason.strip()
            self._event(db, owner, kind, entity_id, row["record_mode"], "changes_requested", "Owner requested changes to the exact review.")
            return self._update(db, row, payload=value, status="changes_requested")
        return self._mutate(owner, key, f"{kind}.changes:{entity_id}", {
            "revision": revision, "payload_digest": payload_digest, "reason": reason}, apply)

    def request_approval(self, owner, key, kind, entity_id, revision, payload_digest):
        if kind not in REVIEW_KINDS:
            raise RevenueNotFound("Review not found")
        def apply(db):
            row = self._row(db, owner, kind, entity_id)
            self._expect(row, revision, payload_digest)
            self._editable(db, row)
            self._delivery_active(db, owner, row)
            if row["status"] not in {"draft", "rejected", "expired"}:
                raise RevenueConflict("Revise the record before requesting a fresh approval")
            review = self._review(row)
            if digest(review) != row["payload_digest"]:
                raise RevenueConflict("Stored review integrity failed")
            if kind == "proposal":
                _future(review["deadline_at"])
            now = datetime.now(timezone.utc)
            expiry = (now + timedelta(minutes=30)).isoformat()
            if kind == "proposal":
                attachment_expiry = self._proposal_attachments(db, owner, row)
                if attachment_expiry:
                    expiry = min(expiry, attachment_expiry)
            if kind == "delivery":
                expiry = min(expiry, review["artifact_expires_at"])
            task_id, approval_id = uuid.uuid4().hex, uuid.uuid4().hex
            metadata = {"source": "revenue", "owner_actor": owner, "revenue_kind": kind,
                        "revenue_entity_id": entity_id, "revision": revision, "payload_digest": payload_digest,
                        "title": f"Review {kind}"}
            arguments = {"revenue": {"kind": kind, "entity_id": entity_id, "revision": revision,
                         "record_mode": row["record_mode"], "payload_digest": payload_digest}, "review": review}
            operation, target = f"revenue:{kind}", review["recipient"]
            op_digest = operation_digest(operation, target, arguments)
            # One atomic publication: an approval can never be seen without its
            # owner, exact review binding and business row. These are ordinary
            # Supervisor tables/events, with no Link run or tool capability.
            db.execute("INSERT INTO tasks(id,request_digest,state,capabilities_json,recovery_json,created_at,updated_at) "
                       "VALUES(?,?,'WAITING_APPROVAL','[]',?,?,?)",
                       (task_id, payload_digest, canonical_json(metadata), now.isoformat(), now.isoformat()))
            reason = "Review the complete simulated test record." if row["record_mode"] == "test" else "Review exact recipient, scope, amount, message and attachment hashes."
            db.execute("INSERT INTO operation_approvals(id,task_id,operation,target,args_digest,safe_args_json,arguments_json,reason,status,created_at,expires_at) "
                       "VALUES(?,?,?,?,?,?,?,?,'PENDING',?,?)", (approval_id, task_id, operation, target, op_digest,
                       canonical_json(_display_args(arguments)), canonical_json(arguments), reason, now.isoformat(), expiry))
            db.execute("INSERT INTO revenue_reviews VALUES(?,?,?,?,?,?,?,?,?,?)", (approval_id, owner, entity_id,
                       kind, revision, row["record_mode"], payload_digest, canonical_json(review), task_id, expiry))
            self.supervisor._event(db, task_id, "task.created", {"request_digest": payload_digest})
            self.supervisor._event(db, task_id, "approval.created", {"approval_id": approval_id, "operation": operation,
                                   "target": target, "args_digest": op_digest, "reason": reason})
            value = json.loads(row["payload_json"])
            if value.get("receipt", {}).get("outcome") == "confirmed_not_sent":
                value.pop("receipt", None)
                value.pop("submitted_at", None)
            value.update(approval_id=approval_id, task_id=task_id)
            entity = self._update(db, row, payload=value, status="awaiting_approval")
            self._event(db, owner, kind, entity_id, row["record_mode"], "approval_requested", "Exact business review awaits an owner decision.")
            approval = {"id": approval_id, "task_id": task_id, "operation_digest": op_digest, "kind": kind,
                        "entity_id": entity_id, "revision": revision, "status": "PENDING", "expires_at": expiry,
                        "record_mode": row["record_mode"]}
            return {"entity": entity, "approval": approval}
        result = self._mutate(owner, key, f"{kind}.approval:{entity_id}", {
            "revision": revision, "payload_digest": payload_digest}, apply)
        self.supervisor.schedule_approval_notification(result["approval"]["id"])
        return result

    def approval_details(self, approval_id: str) -> dict | None:
        # Caller must establish approval/task ownership before projecting this.
        with self._lock:
            row = self._db.execute("SELECT r.*,a.args_digest,a.operation,a.target FROM revenue_reviews r "
                                   "JOIN operation_approvals a ON a.id=r.approval_id WHERE r.approval_id=?", (approval_id,)).fetchone()
            if not row:
                return None
            review = json.loads(row["review_json"])
            meta = {key: row[key] for key in ("kind", "entity_id", "revision", "record_mode", "payload_digest")}
            if digest(review) != row["payload_digest"] or operation_digest(
                row["operation"], row["target"], {"revenue": meta, "review": review}
            ) != row["args_digest"]:
                return None
            return dict(review, **{**meta, "approval_id": approval_id, "task_id": row["task_id"],
                                   "operation_digest": row["args_digest"], "review": review,
                                   "canonical_review_json": canonical_json(review)})

    def decide_review(self, owner, approval_id, *, task_id, expected_digest, decision, nonce):
        _owner(owner)
        if decision not in {"approve", "reject"} or not isinstance(nonce, str) or not KEY.fullmatch(nonce):
            raise RevenueError("An exact approve/reject decision and idempotency key are required")
        # Hold the shared lock across the Supervisor decision and reconciliation.
        # A process crash between transactions leaves a real decision, recoverable
        # from its exact binding, never an unrecorded external action.
        with self._lock:
            binding = self._db.execute("SELECT * FROM revenue_reviews WHERE approval_id=? AND owner_actor=?",
                                       (approval_id, owner)).fetchone()
            if not binding:
                raise RevenueNotFound("Approval not found")
            row = self._row(self._db, owner, binding["kind"], binding["entity_id"])
            self._delivery_active(self._db, owner, row, historical=decision == "reject")
            if decision == "approve":
                self._proposal_attachments(self._db, owner, row)
            approval = self.supervisor.approval(approval_id)
            value = json.loads(row["payload_json"])
            if (binding["task_id"] != task_id or not approval or approval["task_id"] != task_id
                    or approval["args_digest"] != expected_digest or not self.approval_details(approval_id)
                    or row["revision"] != binding["revision"] or row["payload_digest"] != binding["payload_digest"]
                    or value.get("approval_id") != approval_id):
                raise RevenueConflict("Approval no longer matches the exact business revision")
            if row["status"] in {"changes_requested", "submission_unknown", "submitted", "needs_review"}:
                raise RevenueConflict("This business revision is no longer actionable")
            expected_status = "APPROVED" if decision == "approve" else "REJECTED"
            if approval["status"] == "PENDING":
                accepted = self.supervisor.decide_approval(approval_id, decision=decision, expected_digest=expected_digest,
                           task_id=task_id, actor=owner, nonce=nonce)
                if not accepted:
                    self.reconcile_reviews(owner)
                    raise RevenueConflict("Approval expired, changed or was already decided")
            elif not (approval["status"] == expected_status and approval["decision_nonce"] == nonce
                      and approval["decided_by"] == owner):
                raise RevenueConflict("Approval already has a different decision")
            self.reconcile_reviews(owner)
            current = self.get(owner, binding["kind"], binding["entity_id"])
            if current["status"] == "expired":
                raise RevenueConflict("Approval expired; request a fresh exact review")
            return {"status": expected_status, "decision": decision, "executed": False,
                    "success": False, "execution_state": "AUTHORIZED_ONLY" if decision == "approve" else "REJECTED",
                    "continued": False, "approval_id": approval_id, "task_id": task_id,
                    "result_summary": "Authorization recorded. No external message or contract was submitted." if decision == "approve"
                                      else "Review rejected. No external operation was performed."}

    def reconcile_reviews(self, owner: str | None = None):
        if owner is not None:
            _owner(owner)
        now = utc_now()
        with self.supervisor._tx() as db:
            params = (owner,) if owner else ()
            rows = db.execute("SELECT r.*,a.status AS approval_status FROM revenue_reviews r JOIN operation_approvals a "
                              "ON a.id=r.approval_id " + ("WHERE r.owner_actor=? " if owner else "") +
                              "ORDER BY r.expires_at", params).fetchall()
            for binding in rows:
                row = self._row(db, binding["owner_actor"], binding["kind"], binding["entity_id"])
                value = json.loads(row["payload_json"])
                if (value.get("approval_id") != binding["approval_id"] or row["revision"] != binding["revision"]
                        or row["payload_digest"] != binding["payload_digest"]
                        or row["status"] not in {"awaiting_approval", "approved"}):
                    continue
                status = binding["approval_status"]
                if status in {"PENDING", "APPROVED"} and binding["expires_at"] <= now:
                    status = "EXPIRED"
                    db.execute("UPDATE operation_approvals SET status='EXPIRED',last_error='revenue approval expired' WHERE id=?",
                               (binding["approval_id"],))
                    self.supervisor._event(db, binding["task_id"], "approval.expired", {"approval_id": binding["approval_id"]})
                desired = {"APPROVED": "approved", "REJECTED": "rejected", "EXPIRED": "expired"}.get(status)
                if desired and desired != row["status"]:
                    self._update(db, row, status=desired)
                    db.execute("UPDATE tasks SET state='PAUSED',current_step=?,updated_at=? WHERE id=?",
                               ("revenue_" + desired, now, binding["task_id"]))
                    self._event(db, binding["owner_actor"], binding["kind"], binding["entity_id"],
                                binding["record_mode"], desired, f"Business review {desired}.")

    def policy(self, owner: str) -> dict:
        _owner(owner)
        with self._lock:
            row = self._db.execute("SELECT * FROM revenue_policy WHERE owner_actor=?", (owner,)).fetchone()
        checks = json.loads(row["review_json"]) if row else {
            name: False for name in CommercialReview.model_fields
        }
        return dict(checks, commercial_review_required=True, external_submission_enabled=False,
                    withdrawals_enabled=False, reviewed_at=row["reviewed_at"] if row else None)

    def record_policy(self, owner, key, body):
        value = CommercialReview.model_validate(body).model_dump()
        def apply(db):
            now = utc_now()
            db.execute("INSERT INTO revenue_policy VALUES(?,?,?) ON CONFLICT(owner_actor) DO UPDATE SET "
                       "review_json=excluded.review_json,reviewed_at=excluded.reviewed_at",
                       (owner, canonical_json(value), now))
            return {"policy": dict(value, commercial_review_required=True, external_submission_enabled=False,
                                   withdrawals_enabled=False, reviewed_at=now)}
        return self._mutate(owner, key, "policy.review", value, apply)

    def _current_authorization(self, db, owner, row):
        self._delivery_active(db, owner, row)
        self._proposal_attachments(db, owner, row)
        value = json.loads(row["payload_json"])
        approval_id = value.get("approval_id")
        binding = db.execute("SELECT r.*,a.status,a.decided_by,a.args_digest FROM revenue_reviews r "
                             "JOIN operation_approvals a ON a.id=r.approval_id WHERE r.approval_id=? AND r.owner_actor=?",
                             (approval_id, owner)).fetchone()
        if (not binding or binding["entity_id"] != row["id"] or binding["revision"] != row["revision"]
                or binding["payload_digest"] != row["payload_digest"] or binding["status"] != "APPROVED"
                or binding["decided_by"] != owner or binding["expires_at"] <= utc_now()
                or not self.approval_details(approval_id)):
            raise RevenueConflict("A current exact owner approval is required")
        return binding

    def _proposal_attachments(self, db, owner, row):
        if row["kind"] != "proposal":
            return None
        from openjarvis.revenue.attachments import ProposalAttachments
        value = json.loads(row["payload_json"])
        return ProposalAttachments(self).validate(db, owner, value["customer_id"],
                                                  row["record_mode"], value["attachments"])

    def create_job(self, owner, key, proposal_id, evidence):
        value = AcceptanceEvidence.model_validate(evidence).model_dump()
        from openjarvis.revenue.research import RevenueResearch
        RevenueResearch(self.supervisor)
        def apply(db):
            row = self._row(db, owner, "proposal", proposal_id)
            proposal = self._wire(row)
            if row["status"] not in {"approved", "submitted"} or value["accepted_payload_digest"] != row["payload_digest"]:
                raise RevenueConflict("Customer acceptance must bind this exact approved proposal")
            if row["status"] == "approved":
                self._current_authorization(db, owner, row)
            else:
                receipt = proposal.get("receipt", {})
                if receipt.get("outcome") != "confirmed" or not receipt.get("owner_verified"):
                    raise RevenueConflict("The proposal submission has no verified receipt")
            _future(proposal["deadline_at"])
            prior = db.execute("SELECT * FROM revenue_entities WHERE kind='job' AND owner_actor=? "
                               "AND json_extract(payload_json,'$.proposal_id')=?", (owner, proposal_id)).fetchone()
            if prior:
                if json.loads(prior["payload_json"])["acceptance_evidence"] != value:
                    raise RevenueConflict("This proposal already has different acceptance evidence")
                return self._wire(prior)
            if row["record_mode"] == "test" and "simulat" not in value["reference"].lower() and "test" not in value["reference"].lower():
                raise RevenueError("Test acceptance evidence must be explicitly labeled simulated or test")
            job = {
                "proposal_id": proposal_id, "proposal_digest": row["payload_digest"],
                "customer_id": proposal["customer_id"], "title": proposal["scope"][:120],
                "amount_minor": proposal["amount_minor"], "currency": proposal["currency"],
                "deadline_at": proposal["deadline_at"], "expense_budget_minor": proposal["expense_budget_minor"],
                "acceptance_criteria": proposal["acceptance_criteria"], "expected_test_count": proposal["expected_test_count"],
                "task_id": None, "task_idempotency_key": None, "input_revision": None,
                "candidate_digest": None, "attempts": 0, "max_attempts": 1 + SERVICE["max_repair_attempts"],
                "blockers": [], "acceptance_evidence": value,
            }
            created = self._insert(db, owner, "job", row["record_mode"], job, status="accepted")
            from openjarvis.revenue.retention import RevenueRetention
            RevenueRetention(self.supervisor).freeze_job_policy(db, owner, created["id"], proposal["customer_id"],
                row["record_mode"], proposal.get("source_retention_policy"))
            agreed = {"job_id": created["id"], "kind": "agreed_value", "amount_minor": proposal["amount_minor"],
                      "currency": proposal["currency"], "status": "confirmed", "occurred_at": utc_now(),
                      "evidence_reference": value["reference"], "evidence_sha256": value["sha256"],
                      "owner_verified": True, "evidence_basis": "owner_verified", "note": "Agreed value; not received income.",
                      "record_mode": row["record_mode"]}
            self._insert(db, owner, "ledger", row["record_mode"], agreed, status="confirmed", source_key="agreed:" + created["id"])
            return created
        return self._mutate(owner, key, "job.create", {"proposal_id": proposal_id, "acceptance_evidence": value}, apply)

    def record_receipt(self, owner, key, kind, entity_id, body):
        if kind not in REVIEW_KINDS:
            raise RevenueNotFound("Review not found")
        value = ReceiptInput.model_validate(body).model_dump()
        def apply(db):
            row = self._row(db, owner, kind, entity_id)
            self._delivery_active(db, owner, row, historical=row["status"] == "submission_unknown")
            if row["payload_digest"] != value["expected_payload_digest"]:
                raise RevenueConflict("The receipt belongs to another business revision")
            record = json.loads(row["payload_json"])
            previous = record.get("receipt")
            if previous and previous["outcome"] != "unknown":
                if previous == value:
                    return self._wire(row)
                raise RevenueConflict("This revision already has a conclusive receipt")
            if row["status"] == "approved":
                self._current_authorization(db, owner, row)
            elif row["status"] != "submission_unknown":
                raise RevenueConflict("Submission evidence requires an approved exact review or an unresolved submission")
            if previous and previous["provider"] != value["provider"]:
                raise RevenueConflict("Reconciliation must use the original provider")
            if db.execute("SELECT 1 FROM revenue_receipts WHERE owner_actor=? AND entity_id<>? "
                          "AND provider=? AND reference=? AND record_mode=?",
                          (owner, entity_id, value["provider"], value["reference"], row["record_mode"])).fetchone():
                raise RevenueConflict("This provider receipt already belongs to another record")
            db.execute("INSERT INTO revenue_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                uuid.uuid4().hex, owner, entity_id, kind, row["record_mode"], row["revision"], row["payload_digest"],
                record["approval_id"], value["provider"], value["reference"], value["outcome"], canonical_json(value), utc_now()))
            outcome = value["outcome"]
            status = {"confirmed": "submitted", "unknown": "submission_unknown", "confirmed_not_sent": "draft"}[outcome]
            record["receipt"] = value
            record["submitted_at"] = utc_now() if outcome == "confirmed" else None
            result = self._update(db, row, payload=record, status=status)
            approval_id = record.get("approval_id")
            if approval_id:
                approval_status = "EXPIRED" if outcome == "confirmed_not_sent" else "CONSUMED"
                db.execute("UPDATE operation_approvals SET status=?,consumed_at=?,arguments_json='{}' WHERE id=?",
                           (approval_status, utc_now() if approval_status == "CONSUMED" else None, approval_id))
                db.execute("UPDATE tasks SET state=?,current_step=?,updated_at=? WHERE id=?",
                           ("COMPLETED" if outcome == "confirmed" else "PAUSED", "revenue_receipt_" + outcome,
                            utc_now(), record["task_id"]))
            if kind == "delivery" and outcome == "confirmed":
                job = self._row(db, owner, "job", record["job_id"])
                self._update(db, job, status="delivered")
            self._event(db, owner, kind, entity_id, row["record_mode"], "receipt_" + outcome,
                        "Provider outcome recorded from owner-verified evidence; no request was sent by Thozha.")
            return result
        return self._mutate(owner, key, f"{kind}.receipt:{entity_id}", value, apply)

    def create_ledger_entry(self, owner, key, body):
        value = LedgerInput.model_validate(body).model_dump()
        if datetime.fromisoformat(value["occurred_at"]) > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise RevenueError("A transaction cannot be recorded as occurring in the future")
        if value["kind"] == "agreed_value":
            raise RevenueError("Agreed values are recorded only from an accepted exact job")
        def apply(db):
            job = None
            if value.get("job_id"):
                job = self._row(db, owner, "job", value["job_id"])
                if job["record_mode"] != value["record_mode"]:
                    raise RevenueConflict("Job and financial record modes differ")
            source_key = None
            if value["evidence_reference"]:
                # A source transaction ID is unique even if a later uploader
                # supplies different bytes or attaches it to another job.
                source_key = _financial_source_key(value["kind"], value["evidence_reference"])
                prior = db.execute("SELECT * FROM revenue_entities WHERE owner_actor=? AND kind='ledger' "
                                   "AND record_mode=? AND source_key=?", (owner, value["record_mode"], source_key)).fetchone()
                if prior:
                    stored = json.loads(prior["payload_json"])
                    if any(stored.get(name) != item for name, item in value.items()):
                        raise RevenueConflict("This financial evidence already has a different record")
                    return self._wire(prior)
            payload = dict(value, evidence_basis="owner_verified" if value["status"] == "confirmed" else "unverified")
            entry = self._insert(db, owner, "ledger", value["record_mode"], payload, status=value["status"], source_key=source_key)
            if job is not None and value["status"] == "confirmed" and value["kind"] in EXPENSES:
                job_value = json.loads(job["payload_json"])
                if self._job_expenses(db, owner, job["id"]) > job_value["expense_budget_minor"]:
                    job_value["blockers"] = sorted(set(job_value.get("blockers", []) + ["Confirmed expenses exceed the job budget."]))
                    self._update(db, job, payload=job_value, status="needs_review")
            self._event(db, owner, "ledger", entry["id"], value["record_mode"], "financial_record",
                        "Financial evidence recorded; actual and test totals remain separate.")
            return entry
        return self._mutate(owner, key, "ledger.create", value, apply)

    def confirm_ledger_entry(self, owner, key, entity_id, *, revision, payload_digest,
                             evidence_reference, evidence_sha256, owner_verified):
        body = {"expected_revision": revision, "expected_payload_digest": payload_digest,
                "evidence_reference": evidence_reference, "evidence_sha256": evidence_sha256,
                "owner_verified": owner_verified}
        def apply(db):
            row = self._row(db, owner, "ledger", entity_id)
            self._expect(row, revision, payload_digest)
            if row["status"] != "unverified":
                raise RevenueConflict("Only an unverified financial entry can be confirmed")
            before = json.loads(row["payload_json"])
            candidate = {name: item for name, item in before.items() if name != "evidence_basis"}
            candidate.update(status="confirmed", evidence_reference=evidence_reference,
                             evidence_sha256=evidence_sha256, owner_verified=owner_verified)
            value = LedgerInput.model_validate(candidate).model_dump()
            source_key = _financial_source_key(value["kind"], value["evidence_reference"])
            if db.execute("SELECT 1 FROM revenue_entities WHERE owner_actor=? AND kind='ledger' AND record_mode=? "
                          "AND source_key=? AND id<>?", (owner, row["record_mode"], source_key, entity_id)).fetchone():
                raise RevenueConflict("This transaction evidence already belongs to another entry")
            value["evidence_basis"] = "owner_verified"
            db.execute("INSERT INTO revenue_ledger_confirmations VALUES(?,?,?,?,?,?,?)", (
                uuid.uuid4().hex, owner, entity_id, row["payload_digest"], row["payload_json"], canonical_json(body), utc_now()))
            db.execute("UPDATE revenue_entities SET source_key=? WHERE id=?", (source_key, entity_id))
            result = self._update(db, row, payload=value, status="confirmed", revision=row["revision"] + 1, payload_digest=digest(value))
            if value.get("job_id") and value["kind"] in EXPENSES:
                job_row = self._row(db, owner, "job", value["job_id"])
                job_value = json.loads(job_row["payload_json"])
                if self._job_expenses(db, owner, job_row["id"]) > job_value["expense_budget_minor"]:
                    job_value["blockers"] = sorted(set(job_value.get("blockers", []) + ["Confirmed expenses exceed the job budget."]))
                    self._update(db, job_row, payload=job_value, status="needs_review")
            self._event(db, owner, "ledger", entity_id, row["record_mode"], "financial_confirmed", "Owner verified this exact financial entry against source evidence.")
            return result
        return self._mutate(owner, key, "ledger.confirm:" + entity_id, body, apply)

    @staticmethod
    def _job_expenses(db, owner, job_id):
        return int(db.execute("SELECT COALESCE(SUM(CAST(json_extract(payload_json,'$.amount_minor') AS INTEGER)),0) "
                   "FROM revenue_entities WHERE owner_actor=? AND kind='ledger' AND status='confirmed' "
                   "AND json_extract(payload_json,'$.job_id')=? AND json_extract(payload_json,'$.kind') "
                   "IN ('platform_fee','infrastructure_expense','proposal_expense')", (owner, job_id)).fetchone()[0])

    def assert_startable(self, owner, job_id, expected_proposal_digest):
        with self._lock:
            row = self._row(self._db, owner, "job", job_id)
            job = self._wire(row)
            if expected_proposal_digest != job["proposal_digest"]:
                raise RevenueConflict("The job is bound to a different accepted proposal")
            if job["status"] not in {"accepted", "blocked", "needs_review"}:
                raise RevenueConflict("This job is not awaiting an execution attempt")
            if job["attempts"] >= job["max_attempts"]:
                raise RevenueConflict("The bounded repair limit has been reached")
            if self._db.execute("SELECT 1 FROM revenue_entities WHERE owner_actor=? AND kind='delivery' "
                                "AND json_extract(payload_json,'$.job_id')=? AND status IN ('awaiting_approval','approved','submission_unknown','submitted')",
                                (owner, job_id)).fetchone():
                raise RevenueConflict("Resolve the current delivery review or provider outcome before another execution attempt")
            if job.get("task_id"):
                task = self.supervisor.get_task(job["task_id"])
                if task and task["state"] not in {"COMPLETED", "FAILED", "CANCELLED", "REJECTED"}:
                    raise RevenueConflict("The previous attempt is still active or needs explicit review")
            if self._job_expenses(self._db, owner, job_id) > job["expense_budget_minor"]:
                raise RevenueConflict("The job expense budget has been exceeded")
            _future(job["deadline_at"])
            if job["record_mode"] == "live" and not all(self.policy(owner).get(name) is True for name in CommercialReview.model_fields):
                raise RevenueConflict("Owner employment, contract, tax, marketplace and data-rights review is required before paid execution")
            return job

    def checkpoint_job(self, owner, job_id, *, status, fields, event, expected=None):
        """Server-owned transition only; never expose arbitrary fields as an API."""
        with self.supervisor._tx() as db:
            row = self._row(db, owner, "job", job_id)
            value = json.loads(row["payload_json"])
            if expected:
                for name, wanted in expected.items():
                    if name == "status":
                        actual = row["status"]
                    elif name == "supervisor_state":
                        task = db.execute("SELECT state FROM tasks WHERE id=?", (value.get("task_id"),)).fetchone()
                        actual = task["state"] if task else None
                    else:
                        actual = value.get(name)
                    if actual != wanted:
                        return self._wire(row)
            value.update(fields)
            result = self._update(db, row, payload=value, status=status)
            self._event(db, owner, "job", job_id, row["record_mode"], event, "Job checkpoint updated from the execution boundary.")
            return result

    def cancel_job_record(self, db, owner, job_id):
        row = self._row(db, owner, "job", job_id)
        if row["status"] == "delivered":
            raise RevenueConflict("A submitted delivery cannot be undone by cancelling its task")
        from openjarvis.revenue.research import RevenueResearch
        RevenueResearch.revoke_in_transaction(db, owner, job_id)
        deliveries = db.execute("SELECT * FROM revenue_entities WHERE owner_actor=? AND kind='delivery' "
                                "AND json_extract(payload_json,'$.job_id')=?", (owner, job_id)).fetchall()
        if any(delivery["status"] == "submission_unknown" for delivery in deliveries):
            raise RevenueConflict("Reconcile the uncertain delivery outcome before cancelling this business record")
        for delivery in deliveries:
            self._invalidate(db, delivery, "job cancelled")
            self._update(db, delivery, status="needs_review")
        result = self._update(db, row, status="cancelled")
        self._event(db, owner, "job", job_id, row["record_mode"], "cancelled", "Job cancelled; remote task cleanup remains separately tracked.")
        return result

    def prepare_delivery(self, owner, key, job_id, body, *, evidence: dict):
        value = DeliveryInput.model_validate(body).model_dump()
        def apply(db):
            row = self._row(db, owner, "job", job_id)
            job = self._wire(row)
            if row["status"] not in {"verified", "delivery_prepared"}:
                raise RevenueConflict("This job does not have independently verified delivery evidence")
            if (evidence.get("execution_task_id") != job["task_id"]
                    or evidence.get("candidate_digest") != job["candidate_digest"]
                    or evidence.get("input_revision") != job["input_revision"]):
                raise RevenueConflict("Delivery evidence no longer matches the job checkpoint")
            proposal = self._wire(self._row(db, owner, "proposal", job["proposal_id"]))
            if value["recipient"] != proposal["recipient"]:
                raise RevenueConflict("Delivery recipient differs from the accepted customer")
            payload = dict(value, **evidence, job_id=job_id, customer_id=job["customer_id"],
                           customer_name=proposal["customer_name"], scope=proposal["scope"],
                           record_mode=row["record_mode"], amount_minor=proposal["amount_minor"],
                           currency=proposal["currency"], deadline_at=proposal["deadline_at"])
            prior = db.execute("SELECT * FROM revenue_entities WHERE owner_actor=? AND kind='delivery' AND source_key=?",
                               (owner, job_id)).fetchone()
            if prior:
                self._editable(db, prior)
                if prior["status"] not in {"draft", "rejected", "changes_requested", "expired"}:
                    raise RevenueConflict("Request changes before preparing another delivery revision")
                self._invalidate(db, prior, "delivery revised")
                result = self._update(db, prior, payload=dict(payload, approval_id=None, task_id=None), status="draft",
                                      revision=prior["revision"] + 1, payload_digest=digest(payload))
            else:
                result = self._insert(db, owner, "delivery", row["record_mode"],
                                      dict(payload, approval_id=None, task_id=None), source_key=job_id, payload_digest=digest(payload))
            self._update(db, row, status="delivery_prepared")
            return result
        return self._mutate(owner, key, "delivery.prepare:" + job_id, {"delivery": value, "evidence_digest": digest(evidence)}, apply)

    def metrics(self, owner: str, *, now: datetime | None = None) -> dict:
        _owner(owner)
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(ZoneInfo("Asia/Kolkata"))
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        week = (midnight - timedelta(days=midnight.weekday())).astimezone(timezone.utc).isoformat()
        month = midnight.replace(day=1).astimezone(timezone.utc).isoformat()
        end = now.astimezone(timezone.utc).isoformat()
        result = {"currency": "INR", "weekly_target_minor": 200_000, "timezone": "Asia/Kolkata",
                  "accounting_basis": "cash_before_tax_owner_verified", "available_funds_minor": None}
        with self._lock:
            for period, start in (("weekly", week), ("monthly", month)):
                rows = self._db.execute("SELECT json_extract(payload_json,'$.kind') AS entry_kind, "
                    "SUM(CAST(json_extract(payload_json,'$.amount_minor') AS INTEGER)) AS total "
                    "FROM revenue_entities WHERE owner_actor=? AND kind='ledger' AND record_mode='live' AND status='confirmed' "
                    "AND json_extract(payload_json,'$.occurred_at')>=? AND json_extract(payload_json,'$.occurred_at')<=? "
                    "GROUP BY entry_kind", (owner, start, end)).fetchall()
                sums = {row["entry_kind"]: int(row["total"]) for row in rows}
                revenue = sums.get("customer_payment", 0) - sums.get("refund", 0)
                expenses = sum(sums.get(kind, 0) for kind in EXPENSES)
                result.update({period + "_revenue_minor": revenue, period + "_expenses_minor": expenses,
                               period + "_profit_minor": revenue - expenses})
            balance = self._db.execute("SELECT payload_json FROM revenue_entities WHERE owner_actor=? AND kind='ledger' "
                "AND record_mode='live' AND status='confirmed' AND json_extract(payload_json,'$.kind')='available_funds' "
                "ORDER BY json_extract(payload_json,'$.occurred_at') DESC,created_at DESC LIMIT 1", (owner,)).fetchone()
            if balance:
                balance_value = json.loads(balance["payload_json"])
                result["available_funds_minor"] = balance_value["amount_minor"]
                result["available_funds_evidence_reference"] = balance_value["evidence_reference"]
                result["available_funds_observed_at"] = balance_value["occurred_at"]
            result["confirmed_bank_credits_minor"] = int(self._db.execute(
                "SELECT COALESCE(SUM(CAST(json_extract(payload_json,'$.amount_minor') AS INTEGER)),0) FROM revenue_entities "
                "WHERE owner_actor=? AND kind='ledger' AND record_mode='live' AND status='confirmed' "
                "AND json_extract(payload_json,'$.kind')='bank_credit'", (owner,)).fetchone()[0])
            result["test_record_count"] = int(self._db.execute("SELECT COUNT(*) FROM revenue_entities WHERE owner_actor=? AND record_mode='test'", (owner,)).fetchone()[0])
            jobs = self._db.execute("SELECT id,payload_json FROM revenue_entities WHERE owner_actor=? AND kind='job' "
                                   "AND record_mode='live' AND status<>'cancelled'", (owner,)).fetchall()
            pending = 0
            for job_row in jobs:
                job = json.loads(job_row["payload_json"])
                paid = int(self._db.execute("SELECT COALESCE(SUM(CAST(json_extract(payload_json,'$.amount_minor') AS INTEGER)),0) "
                    "FROM revenue_entities WHERE owner_actor=? AND kind='ledger' AND record_mode='live' AND status='confirmed' "
                    "AND json_extract(payload_json,'$.kind')='customer_payment' AND json_extract(payload_json,'$.job_id')=?",
                    (owner, job_row["id"])).fetchone()[0])
                pending += max(0, job["amount_minor"] - paid)
            result["pending_payment_minor"] = pending
            # One forecast per opportunity; do not count both draft revisions
            # and their accepted job as additional potential income.
            opportunities = self._db.execute("SELECT payload_json FROM revenue_entities WHERE owner_actor=? AND kind='opportunity' "
                "AND record_mode='live' AND status='new' AND id NOT IN (SELECT json_extract(payload_json,'$.opportunity_id') "
                "FROM revenue_entities WHERE owner_actor=? AND kind='proposal' AND status IN ('approved','submitted'))", (owner, owner)).fetchall()
            result["forecast_profit_minor"] = sum(max(0, assess(json.loads(row[0]))["forecast_profit_minor"])
                for row in opportunities if assess(json.loads(row[0]))["eligible"])
        return result

    def observe_deadlines(self, owner: str | None = None):
        """Persist one late-deadline observation; never submit or reschedule work."""
        if owner is not None:
            _owner(owner)
        now = utc_now()
        with self.supervisor._tx() as db:
            rows = db.execute("SELECT * FROM revenue_entities WHERE kind='job' "
                "AND status NOT IN ('delivered','cancelled') AND json_extract(payload_json,'$.deadline_at')<=? "
                "AND COALESCE(json_extract(payload_json,'$.deadline_overdue'),0)=0 " +
                ("AND owner_actor=? " if owner else "") + "ORDER BY created_at LIMIT 1000",
                (now, owner) if owner else (now,)).fetchall()
            for row in rows:
                value = json.loads(row["payload_json"])
                value["deadline_overdue"] = True
                value["blockers"] = sorted(set(value.get("blockers", []) + ["The accepted delivery deadline has passed; owner review is required."]))
                self._update(db, row, payload=value, status="needs_review")
                self._event(db, row["owner_actor"], "job", row["id"], row["record_mode"], "deadline_overdue", "The accepted deadline has passed; further work needs review.")

    def dashboard(self, owner, *, health, presets):
        self.reconcile_reviews(owner)
        self.observe_deadlines(owner)
        lists = {name: self.list(owner, kind, 201) for name, kind in (
            ("customers", "customer"), ("opportunities", "opportunity"), ("proposals", "proposal"),
            ("jobs", "job"), ("deliverables", "delivery"), ("ledger", "ledger"))}
        truncated = any(len(items) > 200 for items in lists.values())
        lists = {name: items[:200] for name, items in lists.items()}
        for opportunity in lists["opportunities"]:
            opportunity["assessment"] = assess(opportunity)
        lists["opportunities"].sort(key=lambda item: (-item["assessment"]["score"], item["deadline_at"]))
        with self._lock:
            approvals = [dict(row) for row in self._db.execute("SELECT r.approval_id AS id,r.task_id,a.args_digest AS operation_digest,"
                "r.kind,r.entity_id,r.revision,a.status,r.expires_at,r.record_mode FROM revenue_reviews r "
                "JOIN operation_approvals a ON a.id=r.approval_id WHERE r.owner_actor=? AND a.status='PENDING' "
                "ORDER BY r.expires_at LIMIT 201", (owner,)).fetchall()]
            activity = [dict(row) for row in self._db.execute("SELECT id,entity_type,entity_id,event,created_at,record_mode,summary "
                "FROM revenue_activity WHERE owner_actor=? ORDER BY id DESC LIMIT 200", (owner,)).fetchall()]
        deadlines = [{"job_id": job["id"], "title": job["title"], "deadline_at": job["deadline_at"],
                      "overdue": job["deadline_at"] < utc_now(), "record_mode": job["record_mode"]}
                     for job in lists["jobs"] if job["status"] not in {"delivered", "cancelled"}]
        return {"schema_version": 1, "requester_device_id": owner[7:], "generated_at": utc_now(),
                "service": dict(SERVICE), "policy": self.policy(owner), "metrics": self.metrics(owner),
                "health": health, "workspace_presets": presets, **lists, "approvals": approvals[:200],
                "activity": activity, "deadlines": sorted(deadlines, key=lambda item: item["deadline_at"]),
                "truncated": truncated or len(approvals) > 200}
