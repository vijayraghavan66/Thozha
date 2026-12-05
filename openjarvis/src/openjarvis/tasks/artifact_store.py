"""Private, task/device-bound ZIP storage for capability-authorized VM artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir
from openjarvis.security.private_files import (
    check_private_directory,
    check_private_file,
    delete_private_file,
    ensure_private_directory,
    read_private_bytes,
    write_private_bytes,
)

MAX_BUNDLE_BYTES = 5 * 1024 * 1024
MAX_ARTIFACTS_PER_TASK = 5
RETENTION_SECONDS = 7 * 24 * 60 * 60
_TASK_ID = re.compile(r"^[0-9a-f]{32}$")
_DEVICE_ID = re.compile(r"^[0-9a-f]{32}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}$")


class ArtifactStoreError(RuntimeError):
    """A sanitized artifact-store validation or persistence error."""


class ArtifactNotFoundError(ArtifactStoreError):
    """No archive exists for this exact task and paired device."""


class ArtifactIntegrityError(ArtifactStoreError):
    """Stored archive bytes no longer match their durable metadata."""


def _validate_relative(path: Any) -> str:
    if not isinstance(path, str) or not path or len(path) > 240:
        raise ArtifactStoreError("artifact path is empty or too long")
    if "\x00" in path or "\\" in path or path.startswith(("/", "~")):
        raise ArtifactStoreError("artifact path must be relative")
    parts = path.split("/")
    if any(part in {"", ".", ".."} or not _SEGMENT.fullmatch(part) for part in parts):
        raise ArtifactStoreError("artifact path contains a disallowed segment")
    return "/".join(parts)


def _utc_after(seconds: int, now: float) -> str:
    return datetime.fromtimestamp(now + seconds, timezone.utc).isoformat()


@dataclass(frozen=True)
class StoredArtifact:
    artifact_id: str
    task_id: str
    device_id: str
    file_name: str
    size_bytes: int
    archive_sha256: str
    manifest_sha256: str
    manifest: tuple[dict[str, Any], ...]
    created_at: str
    expires_at: str

    def to_wire(self, *, download_path: str = "") -> dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "task_id": self.task_id,
            "file_name": self.file_name,
            "size_bytes": self.size_bytes,
            "archive_sha256": self.archive_sha256,
            "manifest_sha256": self.manifest_sha256,
            "files": list(self.manifest),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "download_path": download_path,
        }


class ArtifactStore:
    """Stores bounded archives below a private root and verifies every read."""

    def __init__(
        self,
        root: str | os.PathLike[str] | None = None,
        db_path: str | os.PathLike[str] | None = None,
        *,
        clock=time.time,
    ) -> None:
        home = get_config_dir()
        self.root = Path(root or (home / "artifacts")).expanduser()
        self.db_path = Path(db_path or (home / "artifact_store.sqlite3")).expanduser()
        self.clock = clock
        self._lock = threading.RLock()
        if not self.root.is_absolute() or not self.db_path.is_absolute():
            raise ArtifactStoreError("artifact store paths must be absolute")
        try:
            ensure_private_directory(self.root, parents=True)
            ensure_private_directory(self.db_path.parent, parents=True)
            try:
                write_private_bytes(self.db_path, b"")
            except FileExistsError:
                # Other store instances may already hold SQLite write handles.
                # Validate the file without requiring immutable read sharing.
                check_private_file(self.db_path, shared_write=True)
        except OSError as exc:
            raise ArtifactStoreError(
                "artifact storage requires private local paths"
            ) from exc
        self._db = sqlite3.connect(
            self.db_path.as_uri() + "?mode=rw",
            uri=True,
            check_same_thread=False,
            isolation_level=None,
        )
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS task_artifacts(
                artifact_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                device_id TEXT NOT NULL,
                file_name TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                archive_sha256 TEXT NOT NULL,
                manifest_sha256 TEXT NOT NULL,
                manifest_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                UNIQUE(task_id, manifest_sha256)
            )"""
        )
        # Retention must not depend on a client reopening each old task.
        # Prune indexed archives at store startup, then again before a task
        # hits its per-task artifact limit or retries an idempotent export.
        self.cleanup_expired()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "ArtifactStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def create_bundle(
        self,
        *,
        task_id: str,
        device_id: str,
        export: dict[str, Any],
    ) -> StoredArtifact:
        if not _TASK_ID.fullmatch(task_id) or not _DEVICE_ID.fullmatch(device_id):
            raise ArtifactStoreError("task or device identity is invalid")
        files = export.get("file_manifest")
        payloads = export.get("payloads")
        total = export.get("bytes")
        manifest_digest = export.get("manifest_sha256")
        if (
            not isinstance(files, list)
            or not isinstance(payloads, dict)
            or not isinstance(total, int)
            or total < 0
            or total > MAX_BUNDLE_BYTES
            or not isinstance(manifest_digest, str)
            or not _SHA256.fullmatch(manifest_digest)
        ):
            raise ArtifactStoreError("authorized artifact export receipt is malformed")
        normalized: list[dict[str, Any]] = []
        normalized_payloads: dict[str, bytes] = {}
        if len(files) > 2000:
            raise ArtifactStoreError("artifact count exceeds the store limit")
        if any(not isinstance(item, dict) for item in files):
            raise ArtifactStoreError("artifact manifest entry is malformed")
        for item in sorted(files, key=lambda entry: str(entry.get("path", ""))):
            path = _validate_relative(item.get("path"))
            if path in normalized_payloads:
                raise ArtifactStoreError("artifact manifest contains a duplicate path")
            if path.casefold() == "manifest.json":
                raise ArtifactStoreError(
                    "project file collides with the generated manifest"
                )
            data = payloads.get(path)
            if not isinstance(data, bytes):
                raise ArtifactStoreError("artifact payload is missing")
            digest = hashlib.sha256(data).hexdigest()
            if (
                item.get("bytes") != len(data)
                or item.get("sha256") != digest
                or len(data) > MAX_BUNDLE_BYTES
            ):
                raise ArtifactStoreError(
                    "artifact payload did not match its authorized manifest"
                )
            normalized.append({"path": path, "bytes": len(data), "sha256": digest})
            normalized_payloads[path] = data
        if (
            set(payloads) != set(normalized_payloads)
            or sum(len(x) for x in normalized_payloads.values()) != total
        ):
            raise ArtifactStoreError(
                "artifact export total or path set does not match its manifest"
            )
        expected_manifest = hashlib.sha256(
            json.dumps(
                normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        if expected_manifest != manifest_digest:
            raise ArtifactStoreError(
                "artifact manifest digest does not match its files"
            )

        artifact_id = hashlib.sha256(
            f"{task_id}:{device_id}:{manifest_digest}".encode()
        ).hexdigest()
        manifest_doc = {
            "format": "jarvis-artifact-manifest-v1",
            "task_id": task_id,
            "artifact_id": artifact_id,
            "manifest_sha256": manifest_digest,
            "files": normalized,
        }
        manifest_bytes = json.dumps(
            manifest_doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        archive = BytesIO()
        with zipfile.ZipFile(
            archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as bundle:
            self._write_zip_entry(bundle, "MANIFEST.json", manifest_bytes)
            for path in sorted(normalized_payloads):
                self._write_zip_entry(bundle, path, normalized_payloads[path])
        archive_bytes = archive.getvalue()
        if len(archive_bytes) > MAX_BUNDLE_BYTES:
            raise ArtifactStoreError(
                "compressed archive exceeds the delivery size limit"
            )
        archive_sha = hashlib.sha256(archive_bytes).hexdigest()
        file_name = f"jarvis-project-{artifact_id[:16]}.zip"
        created = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
        expires = _utc_after(RETENTION_SECONDS, self.clock())
        task_dir = self.root / task_id
        try:
            check_private_directory(self.root)
            ensure_private_directory(task_dir)
        except OSError as exc:
            raise ArtifactStoreError(
                "artifact task directory is not private local storage"
            ) from exc
        path = task_dir / file_name

        self._expire_task(task_id)
        prior: StoredArtifact | None = None
        with self._lock:
            # Serialize idempotent exports across processes sharing this DB.
            self._db.execute("BEGIN IMMEDIATE")
            try:
                existing = self._db.execute(
                    "SELECT * FROM task_artifacts "
                    "WHERE task_id=? AND manifest_sha256=?",
                    (task_id, manifest_digest),
                ).fetchone()
                if existing:
                    prior = self._row_to_artifact(existing)
                    if prior.expires_at <= self._now():
                        raise ArtifactStoreError("expired artifact cleanup is pending")
                    self._db.commit()
                else:
                    count = self._db.execute(
                        "SELECT COUNT(*) FROM task_artifacts WHERE task_id=?",
                        (task_id,),
                    ).fetchone()[0]
                    if count >= MAX_ARTIFACTS_PER_TASK:
                        raise ArtifactStoreError(
                            "task artifact retention limit is exhausted"
                        )
                    # The SQLite row is the publication boundary. Complete and
                    # flush a new immutable file before inserting that row. A
                    # crash after flush may leave an unindexed archive, which
                    # is reusable only if every byte matches this export.
                    try:
                        try:
                            write_private_bytes(path, archive_bytes)
                        except FileExistsError:
                            recovered = read_private_bytes(
                                path, max_bytes=MAX_BUNDLE_BYTES
                            )
                            if recovered != archive_bytes:
                                raise ArtifactIntegrityError(
                                    "unindexed artifact differs from authorized export"
                                )
                    except OSError as exc:
                        raise ArtifactStoreError(
                            "artifact could not be stored privately"
                        ) from exc
                    self._db.execute(
                        "INSERT INTO task_artifacts VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            artifact_id,
                            task_id,
                            device_id,
                            file_name,
                            len(archive_bytes),
                            archive_sha,
                            manifest_digest,
                            json.dumps(
                                normalized, sort_keys=True, separators=(",", ":")
                            ),
                            created,
                            expires,
                        ),
                    )
                    self._db.commit()
            except Exception:
                self._db.rollback()
                # Preserve any completed, unindexed file for a checked retry.
                # Never unlink a name after a failed/ambiguous database commit.
                raise
        if prior is not None:
            self.download(task_id, device_id, prior.artifact_id)
            return prior
        row = self._db.execute(
            "SELECT * FROM task_artifacts WHERE artifact_id=?", (artifact_id,)
        ).fetchone()
        assert row is not None
        return self._row_to_artifact(row)

    @staticmethod
    def _write_zip_entry(bundle: zipfile.ZipFile, name: str, data: bytes) -> None:
        safe = _validate_relative(name)
        entry = zipfile.ZipInfo(safe, date_time=(1980, 1, 1, 0, 0, 0))
        entry.compress_type = zipfile.ZIP_DEFLATED
        entry.external_attr = 0o600 << 16
        bundle.writestr(entry, data)

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> StoredArtifact:
        try:
            manifest = json.loads(row["manifest_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ArtifactStoreError("stored artifact manifest is invalid") from exc
        identities = (
            ("task_id", _TASK_ID),
            ("device_id", _DEVICE_ID),
            ("artifact_id", _SHA256),
            ("archive_sha256", _SHA256),
            ("manifest_sha256", _SHA256),
        )
        if any(
            not isinstance(row[key], str) or not pattern.fullmatch(row[key])
            for key, pattern in identities
        ):
            raise ArtifactIntegrityError("stored artifact identity is invalid")
        if (
            not isinstance(manifest, list)
            or row["file_name"] != f"jarvis-project-{row['artifact_id'][:16]}.zip"
            or not isinstance(row["size_bytes"], int)
            or not 0 <= row["size_bytes"] <= MAX_BUNDLE_BYTES
        ):
            raise ArtifactIntegrityError("stored artifact metadata is invalid")
        expected_id = hashlib.sha256(
            f"{row['task_id']}:{row['device_id']}:{row['manifest_sha256']}".encode()
        ).hexdigest()
        if row["artifact_id"] != expected_id:
            raise ArtifactIntegrityError("stored artifact identity is invalid")
        return StoredArtifact(
            artifact_id=row["artifact_id"],
            task_id=row["task_id"],
            device_id=row["device_id"],
            file_name=row["file_name"],
            size_bytes=row["size_bytes"],
            archive_sha256=row["archive_sha256"],
            manifest_sha256=row["manifest_sha256"],
            manifest=tuple(manifest),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )

    def list_for_task(self, task_id: str, device_id: str) -> list[StoredArtifact]:
        self._validate_identity(task_id, device_id)
        with self._lock:
            self._expire_task(task_id)
            rows = self._db.execute(
                "SELECT * FROM task_artifacts WHERE task_id=? AND device_id=? "
                "AND expires_at>? ORDER BY created_at",
                (task_id, device_id, self._now()),
            ).fetchall()
            return [self._row_to_artifact(row) for row in rows]

    def download(
        self, task_id: str, device_id: str, artifact_id: str
    ) -> tuple[StoredArtifact, bytes]:
        self._validate_identity(task_id, device_id)
        with self._lock:
            self._expire_task(task_id)
            row = self._db.execute(
                "SELECT * FROM task_artifacts WHERE artifact_id=? AND task_id=? "
                "AND device_id=? AND expires_at>?",
                (artifact_id, task_id, device_id, self._now()),
            ).fetchone()
            if row is None:
                raise ArtifactNotFoundError(
                    "artifact was not found for this task and device"
                )
            artifact = self._row_to_artifact(row)
            task_dir = self.root / task_id
            file_path = task_dir / artifact.file_name
            try:
                check_private_directory(task_dir)
                data = read_private_bytes(file_path, max_bytes=MAX_BUNDLE_BYTES)
            except FileNotFoundError as exc:
                raise ArtifactNotFoundError("stored artifact file is missing") from exc
            except OSError as exc:
                raise ArtifactIntegrityError(
                    "stored artifact file could not be opened safely"
                ) from exc
            if len(data) != artifact.size_bytes:
                raise ArtifactIntegrityError("stored artifact size is invalid")
            if hashlib.sha256(data).hexdigest() != artifact.archive_sha256:
                raise ArtifactIntegrityError("stored artifact checksum does not match")
            return artifact, data

    def _now(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()

    def _expire_task(self, task_id: str) -> int:
        removed = 0
        with self._lock:
            # Serialize cleanup with publication across processes as well as
            # threads. A failed deletion keeps its row for a later retry.
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = self._db.execute(
                    "SELECT * FROM task_artifacts WHERE task_id=? AND expires_at<=?",
                    (task_id, self._now()),
                ).fetchall()
                for row in rows:
                    try:
                        artifact = self._row_to_artifact(row)
                        delete_private_file(
                            self.root / task_id / artifact.file_name,
                            expected_sha256=artifact.archive_sha256,
                            max_bytes=MAX_BUNDLE_BYTES,
                        )
                    except (OSError, ArtifactStoreError):
                        continue
                    self._db.execute(
                        "DELETE FROM task_artifacts WHERE artifact_id=?",
                        (artifact.artifact_id,),
                    )
                    removed += 1
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return removed

    def cleanup_expired(self) -> int:
        """Remove expired indexed archives across tasks without walking user files."""
        now = self._now()
        with self._lock:
            task_rows = self._db.execute(
                "SELECT DISTINCT task_id FROM task_artifacts WHERE expires_at<=?",
                (now,),
            ).fetchall()
            removed = 0
            for row in task_rows:
                task_id = row["task_id"]
                if isinstance(task_id, str) and _TASK_ID.fullmatch(task_id):
                    removed += self._expire_task(task_id)
            return removed

    def retention_inventory(self, task_id: str, device_id: str) -> list[StoredArtifact]:
        """Return exact indexed receipts, including expired ones, without deleting.

        A Revenue retention journal records these hashes before requesting
        removal. This never walks the artifact directory or returns archive data.
        """
        self._validate_identity(task_id, device_id)
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM task_artifacts WHERE task_id=? AND device_id=? "
                "ORDER BY artifact_id LIMIT ?",
                (task_id, device_id, MAX_ARTIFACTS_PER_TASK + 1),
            ).fetchall()
            if len(rows) > MAX_ARTIFACTS_PER_TASK:
                raise ArtifactIntegrityError(
                    "artifact retention inventory exceeds its bound"
                )
            return [self._row_to_artifact(row) for row in rows]

    def delete_for_task(
        self, task_id: str, device_id: str, *, expected_artifacts: dict[str, str]
    ) -> dict[str, list[str]]:
        """Delete only exact task/device archives already recorded by the caller.

        The caller must first fence the task and durably retain these audit
        hashes. Changed, unsafe or newly published archives remain pending. A
        retry after deletion is safe; this is logical deletion, not disk erasure.
        """
        self._validate_identity(task_id, device_id)
        if (
            not isinstance(expected_artifacts, dict)
            or len(expected_artifacts) > MAX_ARTIFACTS_PER_TASK
            or any(
                not isinstance(key, str)
                or not _SHA256.fullmatch(key)
                or not isinstance(value, str)
                or not _SHA256.fullmatch(value)
                for key, value in expected_artifacts.items()
            )
        ):
            raise ArtifactStoreError("artifact retention receipt is invalid")
        result: dict[str, list[str]] = {"removed": [], "pending": []}
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = self._db.execute(
                    "SELECT * FROM task_artifacts WHERE task_id=? AND device_id=? "
                    "ORDER BY artifact_id LIMIT ?",
                    (task_id, device_id, MAX_ARTIFACTS_PER_TASK + 1),
                ).fetchall()
                if len(rows) > MAX_ARTIFACTS_PER_TASK:
                    raise ArtifactIntegrityError(
                        "artifact retention inventory exceeds its bound"
                    )
                artifacts = [self._row_to_artifact(row) for row in rows]
                if any(
                    expected_artifacts.get(item.artifact_id) != item.archive_sha256
                    for item in artifacts
                ):
                    raise ArtifactIntegrityError("artifact retention inventory changed")
                for artifact in artifacts:
                    try:
                        delete_private_file(
                            self.root / task_id / artifact.file_name,
                            expected_sha256=artifact.archive_sha256,
                            max_bytes=MAX_BUNDLE_BYTES,
                        )
                    except OSError:
                        result["pending"].append(artifact.artifact_id)
                        continue
                    self._db.execute(
                        "DELETE FROM task_artifacts WHERE artifact_id=? AND task_id=? AND device_id=?",
                        (artifact.artifact_id, task_id, device_id),
                    )
                    result["removed"].append(artifact.artifact_id)
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return result

    @staticmethod
    def _validate_identity(task_id: str, device_id: str) -> None:
        if not _TASK_ID.fullmatch(task_id) or not _DEVICE_ID.fullmatch(device_id):
            raise ArtifactStoreError("task or device identity is invalid")
