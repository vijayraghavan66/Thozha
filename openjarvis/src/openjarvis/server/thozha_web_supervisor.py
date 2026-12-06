"""Browser-authenticated, owner-scoped supervisor APIs.

Web sessions remain owner-authenticated and never become device credentials.
An opt-in local-desktop identity lets the Windows owner run local work without
a paired companion; companion device mappings remain separately verified.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from openjarvis.server.supervisor_routes import (
    _approval_payload,
    _artifact_store,
    _decide_approval_for_actor,
    _post_cancel_link_task_cleanup,
    _require_revenue_artifact_access,
    get_supervisor_store,
)
from openjarvis.tasks.artifact_store import (
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactStoreError,
)
from openjarvis.tasks.supervisor import LINK_SCOPE_CAPABILITIES, is_link_scope

logger = logging.getLogger(__name__)

_DEVICE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_TASK_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._~-]{16,128}$")
_ARTIFACT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_ERROR_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_.-]{0,79}$")
_EVENT_PAYLOAD_KEYS = frozenset(
    {
        "from",
        "to",
        "state",
        "step",
        "approval_id",
        "operation",
        "target",
        "reason",
        "error_code",
        "result_summary",
        "tests_ran",
        "failures",
        "errors",
        "bytes_written",
        "manifest_sha256",
        "artifact_sha256",
        "artifact_id",
        "archive_sha256",
        "archive_filename",
        "archive_bytes",
        "filename",
        "source_count",
        "child_task_id",
        "result_digest",
        "readme_sha256",
        "source_kind",
        "source_path",
        "source_sha256",
        "source_pinned",
        "source_representation",
        "commit",
        "elapsed_ms",
        "success",
    }
)


class WebTaskCreate(BaseModel):
    objective: str = Field(min_length=1, max_length=20_000)
    capability_scope: list[str] = Field(min_length=1, max_length=1)
    idempotency_key: str = Field(
        min_length=16, max_length=128, pattern=_IDEMPOTENCY_RE.pattern
    )
    requester_device_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    conversation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    workspace_preset_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,48}$")

    model_config = ConfigDict(extra="forbid")


class WebApprovalDecision(BaseModel):
    decision: Literal["approve", "reject"]
    task_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    expected_operation_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    idempotency_key: str = Field(
        min_length=16, max_length=128, pattern=_IDEMPOTENCY_RE.pattern
    )
    requester_device_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    continuation_objective: str | None = Field(default=None, max_length=4096)

    model_config = ConfigDict(extra="forbid")


def _principal_user_id(principal: Any) -> str:
    user_id = (
        principal.get("user_id")
        if isinstance(principal, dict)
        else getattr(principal, "user_id", None)
    )
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(status_code=401, detail="Invalid Web session principal")
    return user_id


def resolve_web_device_ids(
    principal: Any,
    supervisor_store: Any,
    *,
    environ: dict[str, str] | None = None,
) -> set[str]:
    """Return mapped companion IDs plus an enabled local-owner identity.

    The single-owner Web auth configuration is intentional for v1. A caller
    cannot set this mapping in a request body or header.
    """
    env = os.environ if environ is None else environ
    configured_ids = _mapped_web_device_ids(principal, environ=env, allow_empty=True)
    owner_id = _principal_user_id(principal)
    mapping_reader = getattr(supervisor_store, "web_device_mapping_ids", None)
    try:
        persisted_ids = mapping_reader(owner_id) if callable(mapping_reader) else set()
    except Exception as exc:
        logger.warning("Web device mapping read unavailable error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="Web device mapping is unavailable"
        ) from exc
    ids = configured_ids | {
        item for item in persisted_ids
        if isinstance(item, str) and _DEVICE_ID_RE.fullmatch(item)
    }
    local_owner_device: dict[str, str] | None = None
    if env.get("THOZHA_WEB_LOCAL_OWNER_DEVICE") == "1":
        local_reader = getattr(supervisor_store, "web_local_owner_device", None)
        if callable(local_reader):
            try:
                local_owner_device = local_reader(owner_id)
            except Exception as exc:
                logger.warning("Local Web owner mapping read unavailable error_type=%s", type(exc).__name__)
                raise HTTPException(
                    status_code=503, detail="Local Web owner mapping is unavailable"
                ) from exc
            if local_owner_device and _DEVICE_ID_RE.fullmatch(
                local_owner_device.get("device_id", "")
            ):
                ids.add(local_owner_device["device_id"])
    if not ids:
        raise HTTPException(
            status_code=403,
            detail="This Web owner has no supervisor mapping",
        )

    db_path = Path(str(getattr(supervisor_store, "db_path", ""))).expanduser()
    if not db_path.is_file():
        raise HTTPException(
            status_code=503, detail="Paired-device store is unavailable"
        )
    now = datetime.now(timezone.utc)
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=2.0) as db:
            placeholders = ",".join("?" for _ in ids)
            rows = db.execute(
                "SELECT id, expires_at, revoked_at FROM paired_devices "
                f"WHERE id IN ({placeholders})",
                sorted(ids),
            ).fetchall()
    except sqlite3.Error as exc:
        raise HTTPException(
            status_code=503, detail="Paired-device store is unavailable"
        ) from exc

    active: set[str] = set()
    for device_id, expires_at, revoked_at in rows:
        if revoked_at is not None:
            continue
        try:
            expiry = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                continue
        except (TypeError, ValueError):
            continue
        if expiry > now:
            active.add(str(device_id))
    if local_owner_device is not None:
        local_id = local_owner_device.get("device_id", "")
        try:
            with sqlite3.connect(uri, uri=True, timeout=2.0) as db:
                row = db.execute(
                    "SELECT device_id FROM web_local_owner_devices "
                    "WHERE web_owner_id=? AND device_id=?",
                    (owner_id, local_id),
                ).fetchone()
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail="Local Web owner mapping is unavailable"
            ) from exc
        if row is not None and local_id in ids:
            active.add(local_id)
    if not active:
        raise HTTPException(
            status_code=403,
            detail="This Web owner has no active supervisor mapping",
        )
    return active


def _mapped_web_device_ids(
    principal: Any,
    *,
    environ: dict[str, str] | None = None,
    allow_empty: bool = False,
) -> set[str]:
    env = os.environ if environ is None else environ
    owner_id = _principal_user_id(principal)
    configured_owner = env.get("THOZHA_WEB_OWNER_ID", "").strip()
    if not configured_owner or owner_id != configured_owner:
        raise HTTPException(
            status_code=403,
            detail="Web session owner is not mapped to paired devices",
        )
    raw = env.get("THOZHA_WEB_ALLOWED_DEVICE_IDS", "")
    if not raw.strip():
        if allow_empty:
            return set()
        raise HTTPException(status_code=403, detail="This Web owner has no paired-device supervisor mapping")
    ids = [item.strip() for item in raw.split(",")]
    if any(not _DEVICE_ID_RE.fullmatch(item) for item in ids) or len(set(ids)) != len(
        ids
    ):
        raise HTTPException(
            status_code=503,
            detail="Configured Web paired-device mapping is invalid",
        )
    return set(ids)


def is_web_device_mapped(
    principal: Any, device_id: str, supervisor_store: Any | None = None
) -> bool:
    """Check explicit mapping membership, even after revocation, for retries.

    Use only for idempotent revoke/cleanup reconciliation. Task, approval and
    device data routes must call ``resolve_web_device_ids`` instead.
    """
    if not _DEVICE_ID_RE.fullmatch(device_id):
        return False
    try:
        if device_id in _mapped_web_device_ids(principal, allow_empty=True):
            return True
        if supervisor_store is None:
            from openjarvis.tasks.supervisor import get_supervisor_store

            supervisor_store = get_supervisor_store()
        reader = getattr(supervisor_store, "web_device_mapping_ids", None)
        if callable(reader) and device_id in reader(_principal_user_id(principal)):
            return True
        if os.environ.get("THOZHA_WEB_LOCAL_OWNER_DEVICE") == "1":
            local_reader = getattr(supervisor_store, "web_local_owner_device", None)
            local = (
                local_reader(_principal_user_id(principal), create=False)
                if callable(local_reader)
                else None
            )
            return bool(local and local.get("device_id") == device_id)
        return False
    except Exception:
        # This is an authorization predicate; storage failures must deny access.
        return False


def is_web_device_active(user_id: str, device_id: str, supervisor_store: Any) -> bool:
    """Check the owner mapping and live paired-device state on every request."""
    if (
        not isinstance(user_id, str)
        or not user_id
        or not _DEVICE_ID_RE.fullmatch(device_id)
    ):
        return False
    configured_owner = os.environ.get("THOZHA_WEB_OWNER_ID", "").strip()
    if user_id != configured_owner:
        return False
    try:
        return device_id in resolve_web_device_ids(
            {"user_id": user_id}, supervisor_store
        )
    except HTTPException:
        return False


def _task_metadata(store: Any, task_id: str) -> tuple[dict[str, Any], str]:
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    owner_actor = store.task_owner_actor(task_id)
    if owner_actor is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task, owner_actor


def _web_workspace_presets() -> dict[str, dict[str, Any]]:
    raw = os.environ.get("THOZHA_WEB_WORKSPACE_PRESETS_JSON", "").strip()
    if not raw:
        return {}
    try:
        values = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=503, detail="Development workspace configuration is invalid") from exc
    if not isinstance(values, dict) or len(values) > 16:
        raise HTTPException(status_code=503, detail="Development workspace configuration is invalid")
    from openjarvis.tasks.dev_capability import canonical_workspace

    presets: dict[str, dict[str, Any]] = {}
    for preset_id, item in values.items():
        if (
            not isinstance(preset_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", preset_id)
            or not isinstance(item, dict)
            or set(item) != {"name", "root", "paths"}
            or not isinstance(item.get("name"), str)
            or not 1 <= len(item["name"]) <= 100
            or not isinstance(item.get("root"), str)
            or not isinstance(item.get("paths"), list)
            or not 1 <= len(item["paths"]) <= 2000
            or any(not isinstance(path, str) or not path or len(path) > 240 for path in item["paths"])
        ):
            raise HTTPException(status_code=503, detail="Development workspace configuration is invalid")
        try:
            root = canonical_workspace(item["root"])
        except Exception as exc:
            raise HTTPException(status_code=503, detail="Configured development workspace is unavailable") from exc
        presets[preset_id] = {"id": preset_id, "name": item["name"], "root": root, "paths": list(item["paths"])}
    return presets


def _require_web_task_owner(
    store: Any, task_id: str, allowed_devices: frozenset[str]
) -> tuple[dict[str, Any], str]:
    if not _TASK_ID_RE.fullmatch(task_id):
        raise HTTPException(status_code=404, detail="Task not found")
    task, actor = _task_metadata(store, task_id)
    if actor.removeprefix("device:") not in allowed_devices:
        raise HTTPException(status_code=404, detail="Task not found")
    return task, actor


def _web_session_active_for_stream(request: Request, principal: Any) -> bool:
    """Revalidate the original browser session while a long-lived SSE is open."""
    context = getattr(request.app.state, "thozha_web_auth", None)
    config = getattr(context, "config", None)
    session_store = getattr(context, "store", None)
    owner_id = _principal_user_id(principal)
    session_id = getattr(principal, "session_id", "")
    clock = getattr(context, "clock", time.time)
    now = int(clock()) if callable(clock) else int(time.time())
    expires_at = getattr(principal, "expires_at", 0)
    if (
        config is None
        or session_store is None
        or owner_id != getattr(config, "owner_id", None)
        or not isinstance(session_id, str)
        or not session_id
        or not isinstance(expires_at, int)
        or expires_at <= now
    ):
        return False
    session = session_store.get(session_id)
    return bool(
        session
        and getattr(session, "user_id", None) == owner_id
        and getattr(session, "expires_at", 0) > now
    )


def _safe_event(event: dict[str, Any], *, task_id: str) -> dict[str, Any]:
    """Project a persisted event under the task ID authorized by its route.

    The task ID is deliberately bound from the request path after owner checks;
    it is never copied from event payload data.
    """
    payload = event.get("payload")
    event_type = event.get("event_type")
    if not isinstance(event_type, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}", event_type
    ):
        event_type = "event"
    allowed_payload_keys = _EVENT_PAYLOAD_KEYS
    if event_type == "agent.child_task.updated":
        # Child lifecycle events only need an identity, current state, and
        # digest for clients to refresh the separately owner-scoped child API.
        allowed_payload_keys = frozenset({"child_task_id", "state", "result_digest"})
    safe_payload = (
        {
            key: value
            for key, value in payload.items()
            if key in allowed_payload_keys
            and (
                isinstance(value, (bool, int, float))
                or isinstance(value, str)
                and len(value) <= 4000
            )
        }
        if isinstance(payload, dict)
        else {}
    )
    if event_type == "agent.child_task.updated":
        child_task_id = safe_payload.get("child_task_id")
        if (
            not isinstance(child_task_id, str)
            or not _TASK_ID_RE.fullmatch(child_task_id)
        ):
            safe_payload.pop("child_task_id", None)
        if safe_payload.get("state") not in {
            "CREATED", "PLANNING", "RUNNING", "VERIFYING", "WAITING_APPROVAL", "PAUSED",
            "COMPLETED",
            "FAILED",
            "CANCELLED",
            "REJECTED",
        }:
            safe_payload.pop("state", None)
        digest = safe_payload.get("result_digest")
        if (safe_payload.get("state") != "COMPLETED"
            or not isinstance(digest, str) or not _ARTIFACT_ID_RE.fullmatch(digest)):
            safe_payload.pop("result_digest", None)
    source_fields = {
        "source_kind", "source_path", "source_sha256", "commit",
        "source_pinned", "source_representation",
    }
    if event_type not in {"research.repository_started", "research.repository_read"}:
        for key in source_fields:
            safe_payload.pop(key, None)
    else:
        from openjarvis.tools.repository_research import validate_repository_path

        if safe_payload.get("source_kind") not in {"readme", "file"}:
            safe_payload.pop("source_kind", None)
        try:
            validate_repository_path(safe_payload.get("source_path"))
        except ValueError:
            safe_payload.pop("source_path", None)
        digest = safe_payload.get("source_sha256")
        if not isinstance(digest, str) or not _ARTIFACT_ID_RE.fullmatch(digest):
            safe_payload.pop("source_sha256", None)
        commit = safe_payload.get("commit")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            safe_payload.pop("commit", None)
        pinned = safe_payload.get("source_pinned")
        if not isinstance(pinned, bool) or pinned and not all(
            key in safe_payload for key in ("source_path", "source_sha256", "commit")
        ):
            safe_payload.pop("source_pinned", None)
        representation = safe_payload.get("source_representation")
        if representation not in {"git_blob_utf8", "rendered_html_text"}:
            safe_payload.pop("source_representation", None)
    return {
        "task_id": task_id,
        "seq": event.get("seq"),
        "task_seq": event.get("task_seq"),
        "event_type": event_type,
        "created_at": event.get("created_at"),
        "payload": safe_payload,
    }


def _task_result(
    store: Any, task: dict[str, Any], *, replay: bool = False
) -> dict[str, Any]:
    task_id = task["id"]
    run = store.link_task_run(task_id) or {}
    run_state = run.get("status")
    state = (
        run_state
        if run_state in {"COMPLETED", "FAILED", "REJECTED", "CANCELLED"}
        else task.get("state")
    )
    conversation_id = run.get("conversation_id")
    return {
        "task_id": task_id,
        "conversation_id": (
            conversation_id
            if isinstance(conversation_id, str) and _TASK_ID_RE.fullmatch(conversation_id)
            else None
        ),
        "state": state,
        "summary": str(run.get("result_summary") or ""),
        "result_text": run.get("result_text")
        if state == "COMPLETED"
        else None,
        "result_digest": run.get("result_digest")
        if state == "COMPLETED"
        else None,
        "idempotent_replay": replay,
        "error_code": (
            run.get("last_error")
            if state in {"FAILED", "REJECTED"}
            and isinstance(run.get("last_error"), str)
            and _ERROR_CODE_RE.fullmatch(run["last_error"])
            else "task_failed"
            if state == "FAILED"
            else "approval_rejected"
            if state == "REJECTED"
            else None
        ),
    }


def _require_owned_completed_development_task(
    store: Any, task_id: str, device_id: str
) -> None:
    task, owner_actor = _task_metadata(store, task_id)
    if owner_actor != "device:" + device_id:
        raise HTTPException(status_code=404, detail="Task not found")
    try:
        capabilities = json.loads(task.get("capabilities_json") or "[]")
        metadata = json.loads(task.get("recovery_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Task not found") from None
    if (
        task.get("state") != "COMPLETED"
        or metadata.get("scope") != "development"
        or metadata.get("capability_scope") != ["development"]
        or capabilities != sorted(LINK_SCOPE_CAPABILITIES["development"])
        or (store.link_task_run(task_id) or {}).get("status") != "COMPLETED"
    ):
        raise HTTPException(status_code=409, detail="Task artifacts are not ready")
    _require_revenue_artifact_access(store, task_id, device_id)


def _verified_research_artifact_ids(store: Any, task_id: str, device_id: str) -> set[str]:
    task, owner_actor = _task_metadata(store, task_id)
    if owner_actor != "device:" + device_id:
        raise HTTPException(status_code=404, detail="Task not found")
    run = store.link_task_run(task_id) or {}
    try:
        metadata = json.loads(task.get("recovery_json") or "{}")
        scope = json.loads(run.get("scope") or "[]")
    except (TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Task not found") from None
    research = (metadata.get("authorization_scope") or {}).get("repository_research")
    if (
        task.get("state") != "COMPLETED"
        or run.get("status") != "COMPLETED"
        or scope != ["assistant"]
        or not isinstance(research, dict)
        or research.get("write_report") is not True
    ):
        return set()
    return {
        str((event.get("payload") or {}).get("artifact_id"))
        for event in store.events(task_id)
        if event.get("event_type") == "research.report_written"
        and isinstance((event.get("payload") or {}).get("artifact_id"), str)
    }


def _task_artifacts_for_web(store: Any, task_id: str, device_id: str):
    try:
        _require_owned_completed_development_task(store, task_id, device_id)
        return _artifact_store().list_for_task(task_id, device_id)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
    artifact_ids = _verified_research_artifact_ids(store, task_id, device_id)
    if not artifact_ids:
        raise HTTPException(status_code=409, detail="Task artifacts are not ready")
    return [
        artifact for artifact in _artifact_store().list_for_task(task_id, device_id)
        if artifact.artifact_id in artifact_ids
    ]


def create_web_supervisor_router(
    require_web_session: Callable[..., Any],
    *,
    supervisor_store_provider: Callable[[Request], Any] | None = None,
) -> APIRouter:
    """Create task/approval/artifact routes gated by Web session and device map."""
    if require_web_session is None:
        raise ValueError("require_web_session dependency is required")
    router = APIRouter(prefix="/v1/web", tags=["web-supervisor"])
    stream_slots = asyncio.Semaphore(8)

    def store_for(request: Request):
        if supervisor_store_provider is not None:
            store = supervisor_store_provider(request)
        else:
            store = getattr(request.app.state, "supervisor_store", None)
        if store is None:
            store = get_supervisor_store()
        return store

    def devices_for(request: Request, principal: Any, store: Any) -> frozenset[str]:
        context = getattr(request.app.state, "thozha_web_auth", None)
        config = getattr(context, "config", None)
        if config is None or _principal_user_id(principal) != config.owner_id:
            raise HTTPException(status_code=401, detail="Web owner is not authorized")
        return resolve_web_device_ids(principal, store)

    @router.get("/supervisor/readiness")
    async def supervisor_readiness(
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        """Expose only component states/reason codes to the authenticated owner."""
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        context = getattr(request.app.state, "thozha_web_auth", None)
        auth_config = getattr(context, "config", None)
        owner_id = _principal_user_id(principal)
        if auth_config is None or owner_id != auth_config.owner_id:
            raise HTTPException(status_code=401, detail="Web owner is not authorized")

        try:
            mapped_ids = resolve_web_device_ids(principal, store)
            mapping = {"state": "ready", "active_device_count": len(mapped_ids)}
        except HTTPException as exc:
            mapping = {
                "state": "unavailable",
                "reason": (
                    "device_mapping_unavailable"
                    if exc.status_code == 403
                    else "paired_device_store_unavailable"
                ),
                "active_device_count": 0,
            }

        from openjarvis.server.engine_capabilities import selected_engine_capabilities

        engine = getattr(request.app.state, "engine", None)
        try:
            engine = selected_engine_capabilities(
                engine, getattr(request.app.state, "model", "")
            )
        except (ValueError, AttributeError):
            # Readiness is fail-closed when the configured model cannot be
            # resolved; another wrapped engine's health is not evidence for it.
            engine = None
        engine_health = getattr(engine, "health", None)
        codex_auth_state = "not_reported"
        if engine is None:
            engine_status = {
                "state": "unavailable",
                "reason": "engine_not_configured",
            }
        elif callable(getattr(engine, "readiness", None)):
            try:
                engine_readiness = engine.readiness()
                codex_auth_state = engine_readiness.get(
                    "authentication_state", "not_reported"
                )
                if engine_readiness.get("state") != "preflight_ready":
                    engine_status = {
                        "state": "unavailable",
                        "reason": (
                            "codex_sdk_unavailable"
                            if engine_readiness.get("sdk_package_present") is False
                            else "codex_cli_unavailable"
                            if engine_readiness.get("cli_binary_present") is False
                            else "codex_auth_missing"
                            if engine_readiness.get("credential_file_present") is False
                            else "codex_sdk_preflight_failed"
                        ),
                    }
                elif engine_readiness.get("runtime_auth_verified") is True:
                    engine_status = {"state": "ready", "check": "runtime"}
                else:
                    # A credential file and executable are not proof that the
                    # SDK can authenticate. Keep this explicitly unverified
                    # until a real model call succeeds in this process.
                    engine_status = {
                        "state": "unknown",
                        "reason": "codex_auth_not_verified_this_process",
                        "check": "preflight",
                    }
            except Exception:
                codex_auth_state = "unavailable"
                engine_status = {
                    "state": "unavailable",
                    "reason": "codex_sdk_readiness_check_failed",
                }
        elif callable(engine_health):
            try:
                engine_status = (
                    {"state": "ready"}
                    if bool(engine_health())
                    else {"state": "unavailable", "reason": "engine_unhealthy"}
                )
            except Exception as exc:
                engine_status = {
                    "state": "unavailable",
                    "reason": f"engine_health_check_failed_{type(exc).__name__}",
                }
        else:
            engine_status = {"state": "unknown", "reason": "health_check_unsupported"}

        runner = getattr(request.app.state, "link_task_runner", None)
        runner_ready = bool(getattr(runner, "is_running", False))
        runner_status = (
            {"state": "ready"}
            if runner_ready
            else {
                "state": "unavailable",
                "reason": getattr(
                    request.app.state,
                    "link_task_runner_unavailable_reason",
                    None,
                )
                or "runner_unavailable",
            }
        )
        scheduler = getattr(request.app.state, "web_automation_scheduler", None)
        scheduler_ready = bool(
            scheduler is not None
            and getattr(scheduler, "web_supervisor_dispatcher_ready", False)
        )
        scheduler_status = (
            {"state": "ready"}
            if scheduler_ready
            else {
                "state": "unavailable",
                "reason": (
                    "automation_disabled"
                    if scheduler is None
                    else "automation_dispatcher_unavailable"
                ),
            }
        )
        from openjarvis.server.goal_routes import goal_runtime_health

        components = {
            "authentication": {
                "browser_session": "authenticated",
                "codex_sdk": codex_auth_state,
            },
            "device_mapping": mapping,
            "engine": engine_status,
            "supervisor_worker": runner_status,
            "automation_scheduler": scheduler_status,
            "goal_scheduler": goal_runtime_health(request.app),
        }
        required = [mapping, engine_status, runner_status]
        return {
            "status": "ready"
            if all(item.get("state") == "ready" for item in required)
            else "degraded",
            "components": components,
        }

    @router.get("/workspaces")
    async def list_development_workspaces(
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        devices_for(request, principal, store)
        return {
            "workspaces": [
                {"id": item["id"], "name": item["name"], "file_count": len(item["paths"])}
                for item in _web_workspace_presets().values()
            ]
        }

    @router.post("/tasks")
    async def submit_task(
        body: WebTaskCreate,
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        if body.requester_device_id not in allowed:
            raise HTTPException(
                status_code=403,
                detail="Requester device is not mapped to this Web owner",
            )
        if not body.objective.strip():
            raise HTTPException(status_code=422, detail="objective must not be blank")
        if not is_link_scope(body.capability_scope):
            raise HTTPException(
                status_code=403, detail="Requested task scope is not supported"
            )
        workspace_preset = None
        if body.capability_scope == ["development"]:
            if not body.workspace_preset_id:
                raise HTTPException(
                    status_code=422,
                    detail="Select an owner-configured disposable workspace for coding tasks",
                )
            workspace_preset = _web_workspace_presets().get(body.workspace_preset_id)
            if workspace_preset is None:
                raise HTTPException(status_code=422, detail="Selected workspace is unavailable")
        elif body.workspace_preset_id is not None:
            raise HTTPException(
                status_code=422,
                detail="Workspace selection is only valid for development tasks",
            )
        runner = getattr(request.app.state, "link_task_runner", None)
        if runner is None:
            raise HTTPException(
                status_code=503, detail="Supervisor task worker is unavailable"
            )
        try:
            run = store.create_link_task(
                body.objective,
                capability_scope=body.capability_scope,
                idempotency_key=body.idempotency_key,
                owner_actor="device:" + body.requester_device_id,
                conversation_id=body.conversation_id,
            )
        except PermissionError as exc:
            raise HTTPException(
                status_code=403, detail="Task belongs to another paired device"
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=409, detail="Task idempotency or scope conflict"
            ) from exc
        if workspace_preset is not None:
            from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

            registry = WorkspaceRegistry(store)
            actor = "device:" + body.requester_device_id
            try:
                if run.get("created"):
                    binding = registry.register_for_task(
                        run["task_id"], actor,
                        workspace_preset["root"], workspace_preset["paths"],
                    )
                    store.record_event(
                        run["task_id"],
                        "workspace.owner_registered",
                        {"workspace_id": binding["workspace_id"], "files": binding["file_count"]},
                    )
                else:
                    registered_root = registry.root_for_task(run["task_id"], actor)
                    _workspace_id, registered_files, _manifest = registry.snapshot_for_task(
                        run["task_id"], actor
                    )
                    if (
                        registered_root != workspace_preset["root"]
                        or set(registered_files) != set(workspace_preset["paths"])
                    ):
                        raise ValueError(
                            "idempotent task workspace differs from its original request"
                        )
            except Exception as exc:
                if run.get("created"):
                    store.cancel_link_task(run["task_id"], actor=actor)
                raise HTTPException(
                    status_code=422,
                    detail="Selected disposable workspace could not be registered safely",
                ) from exc
        if not run.get("created"):
            status = run.get("status")
            if status in {"FAILED", "REJECTED", "CANCELLED"}:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This idempotent task already reached a terminal "
                        "failure or cancellation state"
                    ),
                )
        if run.get("created"):
            runner.wake()
        task = store.get_task(run["task_id"])
        if task is None:
            raise HTTPException(
                status_code=503, detail="Supervisor task record was not created"
            )
        result = _task_result(store, task, replay=not bool(run.get("created")))
        if not run.get("created") and run.get("status") == "COMPLETED":
            return JSONResponse(status_code=200, content=result)
        return JSONResponse(status_code=202, content=result)

    @router.get("/tasks")
    async def list_tasks(
        request: Request,
        response: Response,
        state: str = Query(default="active", pattern="^(active|completed|all)$"),
        limit: int = Query(default=50, ge=1, le=100),
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        active_states = {
            "CREATED",
            "PLANNING",
            "RUNNING",
            "VERIFYING",
            "WAITING_APPROVAL",
            "PAUSED",
        }
        completed_states = {"COMPLETED", "FAILED", "REJECTED", "CANCELLED"}
        items: list[dict[str, Any]] = []
        owned_rows = [
            task
            for device_id in sorted(allowed)
            for task in store.recent_tasks(min(limit * 8, 500), owner_actor="device:" + device_id)
        ]
        for task in sorted(owned_rows, key=lambda item: (item["updated_at"], item["id"]), reverse=True):
            task_id = task.get("id")
            if not isinstance(task_id, str):
                continue
            try:
                _, actor = _task_metadata(store, task_id)
            except HTTPException:
                continue
            if actor.removeprefix("device:") not in allowed:
                continue
            result = _task_result(store, task)
            if state == "active" and result.get("state") not in active_states:
                continue
            if state == "completed" and result.get("state") not in completed_states:
                continue
            items.append(result)
            if len(items) >= limit:
                break
        return {"tasks": items}

    @router.get("/tasks/{task_id}")
    async def get_task(
        task_id: str,
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        task, _ = _require_web_task_owner(store, task_id, allowed)
        return _task_result(store, task)

    @router.get("/tasks/{task_id}/children")
    async def get_child_tasks(
        task_id: str,
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        """Return safe owner-scoped status for child tasks queued by this task."""
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        _, owner_actor = _require_web_task_owner(store, task_id, allowed)
        children = store.child_link_tasks(task_id, owner_actor=owner_actor)
        completed = [item for item in children if item["task_state"] == "COMPLETED"]
        terminal = {"COMPLETED", "FAILED", "CANCELLED", "REJECTED"}
        all_terminal = bool(children) and all(
            item["task_state"] in terminal for item in children
        )
        counts = {
            state: sum(1 for item in children if item["task_state"] == state)
            for state in terminal
        }
        aggregate_parts = [
            f"{len(completed)} completed",
            f"{counts['FAILED']} failed",
            f"{counts['CANCELLED']} cancelled",
            f"{counts['REJECTED']} rejected",
        ]
        aggregate_summary = None
        if all_terminal:
            aggregate_summary = "Delegated results: " + ", ".join(aggregate_parts) + "."
            result_lines = [
                f"{item['assigned_task_title']}: {item['result_summary']}"
                for item in completed
                if item.get("assigned_task_title") and item.get("result_summary")
            ]
            if result_lines:
                aggregate_summary += " " + " ".join(result_lines)
            aggregate_summary = aggregate_summary[:1200]
        return {
            "parent_task_id": task_id,
            "aggregate_summary": aggregate_summary,
            "children": [
                {
                    "task_id": item["task_id"],
                    "parent_task_id": item["parent_task_id"],
                    "agent_identity": item["agent_identity"],
                    "assigned_task_title": item["assigned_task_title"],
                    "state": item["task_state"],
                    "progress_summary": item["progress_summary"],
                    "latest_activity": item["latest_activity"],
                    "latest_activity_at": item["latest_activity_at"],
                    "tool_activity_summary": item["tool_activity_summary"],
                    "created_at": item["created_at"],
                    "started_at": item["started_at"],
                    "completed_at": item["completed_at"],
                    "result_digest": item["result_digest"],
                    "result_summary": item["result_summary"],
                }
                for item in children
            ],
        }

    @router.get("/tasks/{task_id}/events")
    async def get_task_events(
        task_id: str,
        request: Request,
        response: Response,
        after_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=200),
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        _require_web_task_owner(store, task_id, allowed)
        events = store.events_after(task_id, after_seq, limit)
        next_seq = events[-1]["seq"] if events else after_seq
        return {
            "task_id": task_id,
            "events": [_safe_event(item, task_id=task_id) for item in events],
            "next_seq": next_seq,
        }

    @router.get("/tasks/{task_id}/events/stream")
    async def stream_task_events(
        task_id: str,
        request: Request,
        after_seq: int = Query(default=0, ge=0),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        principal=Depends(require_web_session),
    ) -> StreamingResponse:
        """Replay persisted task events via bounded SSE (not model token stream)."""
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        _, task_actor = _require_web_task_owner(store, task_id, allowed)
        task_device_id = task_actor.removeprefix("device:")
        cursor = after_seq
        if last_event_id is not None:
            if not re.fullmatch(r"[0-9]{1,18}", last_event_id):
                raise HTTPException(
                    status_code=422, detail="Last-Event-ID must be a sequence number"
                )
            cursor = max(cursor, int(last_event_id))
        try:
            await asyncio.wait_for(stream_slots.acquire(), timeout=0.2)
        except TimeoutError as exc:
            raise HTTPException(
                status_code=503, detail="Task event streams are at capacity"
            ) from exc

        async def events():
            nonlocal cursor
            idle = 0
            next_device_check = time.monotonic() + 10
            try:
                while True:
                    if await request.is_disconnected():
                        return
                    if not _web_session_active_for_stream(request, principal):
                        return
                    if time.monotonic() >= next_device_check:
                        try:
                            current_devices = devices_for(request, principal, store)
                        except HTTPException:
                            return
                        if task_device_id not in current_devices:
                            return
                        next_device_check = time.monotonic() + 10
                    page = store.events_after(task_id, cursor, 100)
                    for item in page:
                        safe = _safe_event(item, task_id=task_id)
                        cursor = int(item["seq"])
                        payload = json.dumps(
                            safe, separators=(",", ":"), ensure_ascii=False
                        )
                        yield (
                            f"id: {cursor}\n"
                            f"event: {safe['event_type']}\n"
                            "data: "
                            f"{payload}\n\n"
                        )
                    if page:
                        idle = 0
                    else:
                        task = store.get_task(task_id) or {}
                        if task.get("state") in {"COMPLETED", "FAILED", "REJECTED", "CANCELLED"}:
                            return
                        idle += 1
                        if idle % 15 == 0:
                            yield ": keep-alive\n\n"
                    await asyncio.sleep(0.5)
            finally:
                release_slot()

        slot_released = False

        def release_slot() -> None:
            nonlocal slot_released
            if not slot_released:
                slot_released = True
                stream_slots.release()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
            background=BackgroundTask(release_slot),
        )

    @router.post("/tasks/{task_id}/cancel")
    async def cancel_task(
        task_id: str,
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        _, actor = _require_web_task_owner(store, task_id, allowed)
        try:
            result = store.cancel_link_task(task_id, actor=actor)
        except PermissionError as exc:
            raise HTTPException(
                status_code=403, detail="Task belongs to another paired device"
            ) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Task not found") from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=409, detail="Task can no longer be cancelled"
            ) from exc
        result = _post_cancel_link_task_cleanup(store, task_id, actor, result)
        return {"task_id": task_id, **result}

    @router.get("/approvals/pending")
    async def list_pending_approvals(
        request: Request,
        response: Response,
        limit: int = Query(default=100, ge=1, le=100),
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        approvals = []
        owned_approvals = [
            item
            for device_id in sorted(allowed)
            for item in store.pending_approvals(limit, owner_actor="device:" + device_id)
        ]
        for item in sorted(owned_approvals, key=lambda row: (row["created_at"], row["id"])):
            try:
                _, owner_actor = _require_web_task_owner(
                    store, item["task_id"], allowed
                )
            except HTTPException:
                continue
            payload = _approval_payload(item, getattr(request.app.state, "goal_store", None), store)
            # The identifier is exposed only after the task's active paired
            # owner mapping has been verified. It lets a multi-device owner
            # submit an unambiguous approval decision.
            payload["requester_device_id"] = owner_actor.removeprefix("device:")
            approvals.append(payload)
            if len(approvals) >= limit:
                break
        return {"approvals": approvals, "count": len(approvals)}

    @router.get("/approvals/{approval_id}")
    async def get_approval(
        approval_id: str,
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        item = store.approval(approval_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Approval not found")
        _, owner_actor = _require_web_task_owner(store, item["task_id"], allowed)
        payload = _approval_payload(item, getattr(request.app.state, "goal_store", None), store)
        payload["requester_device_id"] = owner_actor.removeprefix("device:")
        return payload

    @router.post("/approvals/{approval_id}/decision")
    async def decide_approval(
        approval_id: str,
        request: Request,
        body: WebApprovalDecision,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        if body.requester_device_id not in allowed:
            raise HTTPException(
                status_code=403,
                detail="Requester device is not mapped to this Web owner",
            )
        approval = store.approval(approval_id)
        if approval is None:
            raise HTTPException(status_code=404, detail="Approval not found")
        _, owner_actor = _require_web_task_owner(store, approval["task_id"], allowed)
        if owner_actor != "device:" + body.requester_device_id:
            raise HTTPException(
                status_code=403, detail="Approval belongs to another paired device"
            )
        # Recheck immediately before entering the shared consume/dispatch path.
        if body.requester_device_id not in devices_for(request, principal, store):
            raise HTTPException(
                status_code=403,
                detail="Requester device is no longer active for this Web owner",
            )
        decision_body = {
            "decision": body.decision,
            "task_id": body.task_id or approval["task_id"],
            "expected_operation_digest": body.expected_operation_digest,
            "idempotency_key": body.idempotency_key,
            "requester_device_id": body.requester_device_id,
            "continuation_objective": body.continuation_objective,
        }
        try:
            # Construct a minimal request with the validated JSON payload. The
            # shared decision helper performs all digest, expiry, idempotency,
            # dispatch-claim, executor and continuation checks.
            return await _decide_approval_for_actor(
                approval_id, request, owner_actor, decision_body=decision_body
            )
        except HTTPException:
            raise

    @router.get("/tasks/{task_id}/artifacts")
    async def list_artifacts(
        task_id: str,
        request: Request,
        response: Response,
        principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        _, actor = _require_web_task_owner(store, task_id, allowed)
        device_id = actor.removeprefix("device:")
        try:
            artifacts = _task_artifacts_for_web(store, task_id, device_id)
        except HTTPException:
            raise
        except ArtifactStoreError as exc:
            raise HTTPException(
                status_code=503, detail="Task artifacts are unavailable"
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=503, detail="Task artifacts are unavailable"
            ) from exc
        return {
            "task_id": task_id,
            "artifacts": [
                item.to_wire(
                    download_path=f"/v1/web/tasks/{task_id}/artifacts/{item.artifact_id}/download"
                )
                for item in artifacts
            ],
        }

    @router.get("/tasks/{task_id}/artifacts/{artifact_id}/download")
    async def download_artifact(
        task_id: str,
        artifact_id: str,
        request: Request,
        principal=Depends(require_web_session),
    ) -> Response:
        store = store_for(request)
        allowed = devices_for(request, principal, store)
        _, actor = _require_web_task_owner(store, task_id, allowed)
        device_id = actor.removeprefix("device:")
        if not _ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise HTTPException(status_code=404, detail="Artifact not found")
        try:
            allowed_research_ids = _verified_research_artifact_ids(
                store, task_id, device_id
            )
            if allowed_research_ids:
                if artifact_id not in allowed_research_ids:
                    raise HTTPException(status_code=404, detail="Artifact not found")
            else:
                _require_owned_completed_development_task(store, task_id, device_id)
            artifact, data = _artifact_store().download(task_id, device_id, artifact_id)
        except HTTPException:
            raise
        except ArtifactNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Artifact not found") from exc
        except ArtifactIntegrityError as exc:
            raise HTTPException(
                status_code=500, detail="Stored artifact integrity check failed"
            ) from exc
        except ArtifactStoreError as exc:
            raise HTTPException(
                status_code=503, detail="Task artifact storage is unavailable"
            ) from exc
        digest = hashlib.sha256(data).hexdigest()
        if digest != artifact.archive_sha256:
            raise HTTPException(
                status_code=500, detail="Stored artifact integrity check failed"
            )
        filename = quote(str(artifact.file_name), safe="._-")
        return Response(
            content=data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Length": str(len(data)),
                "Cache-Control": "no-store",
                "X-Content-SHA256": digest,
                "ETag": f'"{digest}"',
            },
        )

    return router


__all__ = [
    "create_web_supervisor_router",
    "is_web_device_active",
    "is_web_device_mapped",
    "resolve_web_device_ids",
]
