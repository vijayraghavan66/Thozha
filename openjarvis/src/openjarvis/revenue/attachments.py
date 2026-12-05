"""Bounded owner-imported proposal files with immutable byte-level approval binding.

Uploads are data, never parsed as documents, executed, sent to a model or submitted
to a provider. Files remain outside the source tree in private local storage.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openjarvis.core.paths import get_config_dir
from openjarvis.revenue.models import ProposalAttachmentImport
from openjarvis.revenue.store import HASH, KEY, RevenueConflict, RevenueError, RevenueNotFound, _owner, digest
from openjarvis.security.private_files import (
    delete_private_file, ensure_private_directory, read_private_bytes, write_private_bytes,
)
from openjarvis.tasks.supervisor import utc_now

MAX_FILE_BYTES = 32_768
MAX_CUSTOMER_FILES = 20
MAX_OWNER_BYTES = 1_048_576
MAX_RETENTION_HOURS = 168
SUFFIXES = {".txt", ".md", ".pdf"}


class ProposalAttachments:
    def __init__(self, store, *, root: Path | None = None):
        self.store = store
        self.root = root or get_config_dir() / "revenue_attachments"

    def _path(self, artifact_id: str) -> Path:
        if not isinstance(artifact_id, str) or not HASH.fullmatch(artifact_id):
            raise RevenueNotFound("Proposal attachment not found")
        return self.root / (artifact_id + ".data")

    def _row(self, db, owner: str, artifact_id: str):
        self._path(artifact_id)
        row = db.execute(
            "SELECT * FROM revenue_attachments WHERE artifact_id=? AND owner_actor=?",
            (artifact_id, owner),
        ).fetchone()
        if row is None:
            raise RevenueNotFound("Proposal attachment not found")
        # Never reveal an attachment whose customer binding was lost or changed.
        customer = self.store._row(db, owner, "customer", row["customer_id"])
        if customer["record_mode"] != row["record_mode"]:
            raise RevenueNotFound("Proposal attachment not found")
        return row

    @staticmethod
    def _wire(row) -> dict:
        return {field: row[field] for field in (
            "artifact_id", "customer_id", "record_mode", "filename", "sha256",
            "size_bytes", "status", "created_at", "expires_at",
        )}

    def _read(self, row) -> bytes:
        if row["status"] != "available" or row["expires_at"] <= utc_now():
            raise RevenueConflict("Proposal attachment expired or was removed; import and review a new revision")
        try:
            data = read_private_bytes(self._path(row["artifact_id"]), max_bytes=MAX_FILE_BYTES)
        except OSError:
            raise RevenueConflict("Proposal attachment bytes are unavailable or not private") from None
        if len(data) != row["size_bytes"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise RevenueConflict("Proposal attachment bytes no longer match their immutable receipt")
        return data

    def import_file(self, owner: str, key: str, body: dict) -> dict:
        _owner(owner)
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise RevenueError("A 16–128 character URL-safe idempotency key is required")
        value = ProposalAttachmentImport.model_validate(body).model_dump()
        if Path(value["filename"]).suffix.lower() not in SUFFIXES:
            raise RevenueError("Proposal attachments support only TXT, Markdown and PDF files")
        try:
            data = base64.b64decode(value["content_base64"], validate=True)
        except (ValueError, binascii.Error):
            raise RevenueError("Attachment content must be canonical base64") from None
        if (not 0 < len(data) <= MAX_FILE_BYTES
                or base64.b64encode(data).decode("ascii") != value["content_base64"]):
            raise RevenueError("Each proposal attachment must contain 1–32768 bytes of canonical base64 data")
        if hashlib.sha256(data).hexdigest() != value["sha256"]:
            raise RevenueConflict("The uploaded attachment does not match the supplied SHA-256")
        # Reserve an immutable row before file I/O. An interrupted upload stays
        # quota-counted, retryable and eligible for indexed expiry cleanup.
        artifact_id = digest({"owner": owner, "request_key": key, "upload": {
            name: item for name, item in value.items() if name != "content_base64"
        }})
        request_digest = digest(value)
        with self.store.supervisor._tx() as db:
            customer = self.store._row(db, owner, "customer", value["customer_id"])
            if customer["record_mode"] != value["record_mode"]:
                raise RevenueConflict("Customer and attachment modes differ")
            prior = db.execute("SELECT operation,request_digest FROM revenue_requests WHERE owner_actor=? AND request_key=?",
                               (owner, key)).fetchone()
            if prior and (prior["operation"] != "attachment.import" or prior["request_digest"] != request_digest):
                raise RevenueConflict("The idempotency key is already bound to a different request")
            reserved = db.execute("SELECT * FROM revenue_attachments WHERE owner_actor=? AND request_key=?", (owner, key)).fetchone()
            if reserved:
                if reserved["artifact_id"] != artifact_id or reserved["request_digest"] != request_digest:
                    raise RevenueConflict("The idempotency key is already bound to a different attachment import")
                if reserved["status"] == "expired" or reserved["expires_at"] <= utc_now():
                    raise RevenueConflict("The exact attachment import has expired; use a new explicit import")
            else:
                count = db.execute(
                    "SELECT COUNT(*) FROM revenue_attachments WHERE owner_actor=? AND customer_id=? AND status IN ('importing','available')",
                    (owner, value["customer_id"]),
                ).fetchone()[0]
                size = db.execute(
                    "SELECT COALESCE(SUM(size_bytes),0) FROM revenue_attachments WHERE owner_actor=? AND status IN ('importing','available')", (owner,),
                ).fetchone()[0]
                if count >= MAX_CUSTOMER_FILES or size + len(data) > MAX_OWNER_BYTES:
                    raise RevenueConflict("The private proposal attachment quota is full; expired-file cleanup must complete first")
                now = datetime.now(timezone.utc)
                from openjarvis.revenue.retention import RevenueRetention
                policy = RevenueRetention(self.store.supervisor).customer_policy(owner, value["customer_id"], value["record_mode"])
                hours = min(value["retention_hours"], policy["source_retention_days"] * 24)
                expiry = (now + timedelta(hours=hours)).isoformat()
                db.execute(
                    "INSERT INTO revenue_attachments(artifact_id,owner_actor,customer_id,record_mode,filename,sha256,size_bytes,"
                    "status,created_at,expires_at,request_key,request_digest) VALUES(?,?,?,?,?,?,?,'importing',?,?,?,?)",
                    (artifact_id, owner, value["customer_id"], value["record_mode"], value["filename"], value["sha256"],
                     len(data), now.isoformat(), expiry, key, request_digest),
                )

        def apply(db):
            row = self._row(db, owner, artifact_id)
            if row["status"] == "expired" or row["expires_at"] <= utc_now():
                raise RevenueConflict("The exact attachment import expired before publication")
            try:
                ensure_private_directory(self.root, parents=True)
                try:
                    write_private_bytes(self._path(artifact_id), data)
                except FileExistsError:
                    # Do not replace, repair permissions, or follow a link left
                    # behind by another process or a failed transaction.
                    old = read_private_bytes(self._path(artifact_id), max_bytes=MAX_FILE_BYTES)
                    if old != data:
                        raise RevenueConflict("An interrupted attachment import has different bytes")
            except OSError:
                raise RevenueConflict("Attachment import requires private local storage") from None
            db.execute("UPDATE revenue_attachments SET status='available' WHERE artifact_id=?", (artifact_id,))
            self.store._event(db, owner, "customer", value["customer_id"], value["record_mode"],
                              "attachment_imported", "A private proposal attachment was imported; no external submission occurred.")
            return self._wire(self._row(db, owner, artifact_id))

        result = self.store._mutate(owner, key, "attachment.import", value, apply)
        self.download(owner, result["artifact_id"])
        return result

    def list(self, owner: str, customer_id: str) -> list[dict]:
        with self.store._lock:
            self.store._row(self.store._db, owner, "customer", customer_id)
            rows = self.store._db.execute(
                "SELECT * FROM revenue_attachments WHERE owner_actor=? AND customer_id=? AND status='available' "
                "AND expires_at>? ORDER BY created_at DESC LIMIT ?", (owner, customer_id, utc_now(), MAX_CUSTOMER_FILES),
            ).fetchall()
            return [self._wire(row) for row in rows]

    def download(self, owner: str, artifact_id: str) -> tuple[dict, bytes]:
        with self.store._lock:
            row = self._row(self.store._db, owner, artifact_id)
            return self._wire(row), self._read(row)

    def validate(self, db, owner: str, customer_id: str, mode: str, attachments: list[dict]) -> str | None:
        """Validate bytes at draft, review, decision and current-authorization gates."""
        expiry = None
        seen = set()
        for item in attachments:
            artifact_id = item.get("artifact_id")
            if not artifact_id:
                raise RevenueError("Proposal attachments require a previously imported owner-bound artifact")
            if artifact_id in seen:
                raise RevenueError("Proposal attachment artifacts must be unique")
            seen.add(artifact_id)
            row = self._row(db, owner, artifact_id)
            if (row["customer_id"] != customer_id or row["record_mode"] != mode
                    or row["filename"] != item["filename"] or row["sha256"] != item["sha256"]):
                raise RevenueConflict("Proposal attachment does not match its exact customer, mode, filename and bytes")
            self._read(row)
            expiry = min(expiry, row["expires_at"]) if expiry else row["expires_at"]
        return expiry

    def cleanup_expired(self, *, limit: int = 100) -> dict:
        """Delete only indexed expired blobs. Preserve hashes and approval receipts.

        This is logical file deletion, not a claim about SSD blocks, snapshots or
        backup retention. Missing bytes are idempotent; unsafe links stay pending.
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise RevenueError("Invalid attachment cleanup limit")
        removed, pending = 0, 0
        with self.store.supervisor._tx() as db:
            rows = db.execute(
                "SELECT * FROM revenue_attachments WHERE status IN ('importing','available') AND expires_at<=? ORDER BY expires_at LIMIT ?",
                (utc_now(), limit),
            ).fetchall()
            for row in rows:
                try:
                    delete_private_file(self._path(row["artifact_id"]), expected_sha256=row["sha256"], max_bytes=MAX_FILE_BYTES)
                except FileNotFoundError:
                    pass
                except OSError:
                    pending += 1
                    continue
                db.execute("UPDATE revenue_attachments SET status='expired' WHERE artifact_id=?", (row["artifact_id"],))
                removed += 1
        return {"removed": removed, "pending": pending}
