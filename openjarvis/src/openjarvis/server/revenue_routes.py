"""Paired-owner and session-mapped business APIs; no external write executor."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import ValidationError

from openjarvis.revenue.execution import RevenueExecution, execution_health, presets_for_owner
from openjarvis.revenue.store import KEY, RevenueConflict, RevenueError, RevenueNotFound, RevenueStore, digest
from openjarvis.server.supervisor_routes import (
    _artifact_store, _post_cancel_link_task_cleanup, authorize_supervisor_request, get_supervisor_store,
)

logger = logging.getLogger(__name__)
COLLECTIONS = {"customers": "customer", "opportunities": "opportunity", "proposals": "proposal",
               "jobs": "job", "deliveries": "delivery", "ledger": "ledger"}
DEVICE = re.compile(r"[0-9a-f]{32}\Z")


async def _read_body(request: Request) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
        raise HTTPException(415, detail="Business requests require application/json")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 65_536:
            raise HTTPException(413, detail="Business request is too large")
    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValueError("duplicate field")
            result[name] = value
        return result
    try:
        body = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise HTTPException(400, detail="Expected one unambiguous JSON business request") from None
    if not isinstance(body, dict):
        raise HTTPException(422, detail="Business request must be an object")
    return body


def _map_error(exc: Exception) -> HTTPException:
    if isinstance(exc, RevenueNotFound):
        return HTTPException(404, detail=str(exc))
    if isinstance(exc, RevenueConflict):
        return HTTPException(409, detail=str(exc))
    if isinstance(exc, ValidationError):
        # Pydantic's raw errors can echo private customer inputs. Return field
        # locations and validation messages, never the rejected payload itself.
        fields = [".".join(str(item) for item in error["loc"]) for error in exc.errors()[:12]]
        return HTTPException(422, detail="Invalid or unsupported business fields: " + ", ".join(fields))
    return HTTPException(422, detail=str(exc) if isinstance(exc, RevenueError) else "Business request could not be safely completed")


def _service(request: Request) -> tuple[RevenueStore, RevenueExecution]:
    supervisor = getattr(request.app.state, "supervisor_store", None) or get_supervisor_store()
    store = RevenueStore(supervisor)
    artifacts = getattr(request.app.state, "revenue_artifact_store", None)
    if artifacts is None:
        artifacts = _artifact_store()
    return store, RevenueExecution(request.app, store, artifacts)


def decide_revenue_approval(supervisor, approval, actor, body):
    """Called only by the canonical authenticated exact-approval API."""
    if body.get("requester_device_id") != actor.removeprefix("device:"):
        raise HTTPException(403, detail="Approval requester does not match the paired owner")
    if body.get("continuation_objective") is not None:
        raise HTTPException(422, detail="Revenue authorization cannot continue an agent or submit an external operation")
    try:
        return RevenueStore(supervisor).decide_review(
            actor, approval["id"], task_id=body.get("task_id") or approval["task_id"],
            expected_digest=body.get("expected_operation_digest", body.get("args_digest")),
            decision=body.get("decision"), nonce=body.get("idempotency_key"),
        )
    except (RevenueError, ValidationError) as exc:
        raise _map_error(exc) from None


def _exact(body: dict, required: set[str], optional: set[str] | None = None):
    if not required <= set(body) or set(body) - required - (optional or set()):
        raise RevenueError("Unexpected or missing business request fields")


def create_revenue_router(web_session_dependency=None):
    browser = web_session_dependency is not None
    router = APIRouter(prefix="/v1/web/revenue" if browser else "/v1/jarvis/revenue", tags=["revenue"])
    if browser:
        async def principal(response: Response, user=Depends(web_session_dependency)):
            response.headers["Cache-Control"] = "no-store"
            return user
    else:
        async def principal(response: Response):
            response.headers["Cache-Control"] = "no-store"
            return None

    def owner(request, user, device):
        if not isinstance(device, str) or not DEVICE.fullmatch(device):
            raise HTTPException(422, detail="A valid requester_device_id is required")
        if browser:
            from openjarvis.server.thozha_web_supervisor import resolve_web_device_ids
            supervisor = getattr(request.app.state, "supervisor_store", None) or get_supervisor_store()
            if device not in resolve_web_device_ids(user, supervisor):
                raise HTTPException(404, detail="Business workspace not found")
        else:
            actor = authorize_supervisor_request(request)
            if actor != "device:" + device:
                raise HTTPException(403, detail="An active token for this paired owner is required")
        return "device:" + device

    def query_owner(request, user):
        if set(request.query_params) != {"requester_device_id"} or len(request.query_params.getlist("requester_device_id")) != 1:
            raise HTTPException(422, detail="Only one requester_device_id query parameter is accepted")
        return owner(request, user, request.query_params.get("requester_device_id"))

    async def mutation(request, user):
        if request.query_params:
            raise HTTPException(422, detail="Business mutations do not accept query parameters")
        body = await _read_body(request)
        actor = owner(request, user, body.pop("requester_device_id", None))
        key = body.pop("idempotency_key", None)
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise HTTPException(422, detail="A 16–128 character URL-safe idempotency key is required")
        return actor, key, body

    @router.get("/dashboard")
    async def dashboard(request: Request, response: Response, user=Depends(principal)):
        actor = query_owner(request, user)
        response.headers["Cache-Control"] = "no-store"
        try:
            store, execution = _service(request)
            await asyncio.to_thread(execution.reconcile, actor)
            presets = [{"id": item["id"], "name": item["name"], "customer_id": item["customer_id"],
                        "record_mode": item["record_mode"]} for item in presets_for_owner(actor).values()]
            return store.dashboard(actor, health=execution_health(request.app), presets=presets)
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.get("/{collection}/{entity_id}")
    async def detail(collection: str, entity_id: str, request: Request, response: Response, user=Depends(principal)):
        actor = query_owner(request, user)
        response.headers["Cache-Control"] = "no-store"
        if collection not in COLLECTIONS:
            raise HTTPException(404, detail="Business record not found")
        try:
            store, execution = _service(request)
            # Establish exact ownership before any lifecycle work or response.
            store.get(actor, COLLECTIONS[collection], entity_id)
            await asyncio.to_thread(execution.reconcile, actor)
            return store.get(actor, COLLECTIONS[collection], entity_id)
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.post("/policy/review")
    async def policy_review(request: Request, user=Depends(principal)):
        actor, key, body = await mutation(request, user)
        try:
            return _service(request)[0].record_policy(actor, key, body)
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.get("/customers/{customer_id}/attachments")
    async def customer_attachments(customer_id: str, request: Request, user=Depends(principal)):
        actor = query_owner(request, user)
        try:
            from openjarvis.revenue.attachments import ProposalAttachments
            return {"attachments": ProposalAttachments(_service(request)[0]).list(actor, customer_id)}
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.get("/customers/{customer_id}/retention")
    async def customer_retention(customer_id: str, request: Request, user=Depends(principal)):
        actor = query_owner(request, user)
        try:
            from openjarvis.revenue.retention import RevenueRetention
            store, _execution = _service(request)
            customer = store.get(actor, "customer", customer_id)
            return RevenueRetention(store.supervisor).customer_policy(actor, customer_id, customer["record_mode"])
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.get("/jobs/{job_id}/retention")
    async def job_retention(job_id: str, request: Request, user=Depends(principal)):
        actor = query_owner(request, user)
        try:
            from openjarvis.revenue.retention import RevenueRetention
            store, execution = _service(request)
            return RevenueRetention(store.supervisor, execution.artifacts).status(actor, job_id)
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.get("/jobs/{job_id}/research")
    async def job_research(job_id: str, request: Request, user=Depends(principal)):
        actor = query_owner(request, user)
        try:
            from openjarvis.revenue.research import RevenueResearch
            return RevenueResearch(_service(request)[0].supervisor).status(actor, job_id)
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.get("/attachments/{artifact_id}/download")
    async def download_attachment(artifact_id: str, request: Request, user=Depends(principal)):
        actor = query_owner(request, user)
        try:
            from openjarvis.revenue.attachments import ProposalAttachments
            metadata, data = ProposalAttachments(_service(request)[0]).download(actor, artifact_id)
            return Response(content=data, media_type="application/octet-stream", headers={
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="' + metadata["filename"] + '"',
                "Content-Security-Policy": "sandbox", "Referrer-Policy": "no-referrer",
            })
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.post("/providers/upwork/search")
    async def search_upwork(request: Request, response: Response, user=Depends(principal)):
        actor, _key, body = await mutation(request, user)
        response.headers["Cache-Control"] = "no-store"
        try:
            _exact(body, {"search_expression", "owner_directed"})
            if body["owner_directed"] is not True:
                raise RevenueError("Upwork search requires the owner's contemporaneous explicit criteria")
            from openjarvis.revenue.providers import ProviderError, search_upwork_jobs
            path = os.environ.get("THOZHA_REVENUE_UPWORK_PROFILE", "")
            try:
                return await search_upwork_jobs(profile_path=Path(path) if path else None, owner_actor=actor,
                                               search_expression=body["search_expression"], owner_initiated=True)
            except ProviderError as exc:
                retry = getattr(exc, "retry_after_seconds", None)
                error_headers = {"Cache-Control": "no-store"}
                if retry is not None:
                    error_headers["Retry-After"] = str(retry)
                raise HTTPException(503, detail={"code": exc.code, "retry_after_seconds": retry}, headers=error_headers) from None
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.post("/{collection}")
    async def create(collection: str, request: Request, user=Depends(principal)):
        actor, key, body = await mutation(request, user)
        try:
            store, _execution = _service(request)
            if collection == "customers":
                return store.create_customer(actor, key, body)
            if collection == "attachments":
                from openjarvis.revenue.attachments import ProposalAttachments
                return ProposalAttachments(store).import_file(actor, key, body)
            if collection == "opportunities":
                return store.create_opportunity(actor, key, body)
            if collection == "proposals":
                opportunity_id = body.pop("opportunity_id", None)
                return store.create_proposal(actor, key, opportunity_id, body)
            if collection == "jobs":
                _exact(body, {"proposal_id", "acceptance_evidence"})
                return store.create_job(actor, key, body["proposal_id"], body["acceptance_evidence"])
            if collection == "ledger":
                return store.create_ledger_entry(actor, key, body)
            raise RevenueNotFound("Business operation not found")
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None

    @router.post("/{collection}/{entity_id}/{action}")
    async def change(collection: str, entity_id: str, action: str, request: Request, user=Depends(principal)):
        actor, key, body = await mutation(request, user)
        try:
            store, execution = _service(request)
            kind = COLLECTIONS.get(collection)
            if not kind:
                raise RevenueNotFound("Business operation not found")
            entity = store.get(actor, kind, entity_id)
            if kind == "customer" and action == "retention":
                _exact(body, {"source_retention_days", "expected_revision", "expected_policy_digest"})
                from openjarvis.revenue.retention import RevenueRetention
                return RevenueRetention(store.supervisor).update_customer_policy(actor, entity_id, entity["record_mode"],
                    key=key, source_retention_days=body["source_retention_days"], expected_revision=body["expected_revision"],
                    expected_policy_digest=body["expected_policy_digest"])
            if kind == "ledger" and action == "confirm":
                _exact(body, {"expected_revision", "expected_payload_digest", "evidence_reference", "evidence_sha256", "owner_verified"})
                return store.confirm_ledger_entry(actor, key, entity_id, revision=body["expected_revision"],
                    payload_digest=body["expected_payload_digest"], evidence_reference=body["evidence_reference"],
                    evidence_sha256=body["evidence_sha256"], owner_verified=body["owner_verified"])
            if kind in {"proposal", "delivery"}:
                if action in {"request-approval", "request-changes"}:
                    _exact(body, {"expected_revision", "expected_payload_digest"} | ({"reason"} if action == "request-changes" else set()))
                    if action == "request-approval":
                        # A new delivery review must still refer to a readable,
                        # unexpired exact candidate archive, not stale metadata.
                        if kind == "delivery":
                            current = execution.verified_evidence(actor, entity["job_id"])
                            if current["candidate_digest"] != entity["candidate_digest"] or current["attachments"] != entity["attachments"]:
                                raise RevenueConflict("Delivery artifacts changed; prepare a new review")
                        return store.request_approval(actor, key, kind, entity_id, body["expected_revision"], body["expected_payload_digest"])
                    return store.request_changes(actor, key, kind, entity_id, body["expected_revision"], body["expected_payload_digest"], body["reason"])
                if action == "revise" and kind == "proposal":
                    _exact(body, {"expected_revision", "expected_payload_digest", "proposal"})
                    return store.revise_proposal(actor, key, entity_id, body["expected_revision"], body["expected_payload_digest"], body["proposal"])
                if action == "receipt":
                    return store.record_receipt(actor, key, kind, entity_id, body)
            if kind == "job":
                if action == "research":
                    _exact(body, {"expected_proposal_digest", "repositories", "question"})
                    if execution_health(request.app)["execution"]["status"] == "unavailable":
                        raise RevenueConflict("Real research requires the authenticated Codex runtime")
                    from openjarvis.server.routes import _engine_key_for_model
                    model = getattr(request.app.state, "model", "") or getattr(getattr(request.app.state, "agent", None), "_model", "")
                    if _engine_key_for_model(request.app.state.engine, model) != "codex_sdk":
                        raise RevenueConflict("Revenue research requires the existing authenticated Codex child runtime")
                    from openjarvis.revenue.research import RevenueResearch
                    from openjarvis.revenue.retention import RevenueRetention
                    if not RevenueRetention(store.supervisor).status(actor, entity_id)["execution_allowed"]:
                        raise RevenueConflict("The accepted source retention policy no longer permits research")
                    result = await asyncio.to_thread(RevenueResearch(store.supervisor).start, actor, key, entity_id,
                        proposal_digest=body["expected_proposal_digest"], repositories=body["repositories"], question=body["question"])
                    request.app.state.link_task_runner.wake()
                    return result
                if action == "cleanup-source":
                    _exact(body, {"expected_policy_digest"})
                    from openjarvis.revenue.retention import RevenueRetention
                    return await asyncio.to_thread(RevenueRetention(store.supervisor, execution.artifacts).cleanup,
                        actor, entity_id, expected_policy_digest=body["expected_policy_digest"], requested=True, key=key)
                if action == "start":
                    _exact(body, {"workspace_preset_id", "expected_proposal_digest"})
                    return await asyncio.to_thread(execution.start, actor, key, entity_id,
                        preset_id=body["workspace_preset_id"], proposal_digest=body["expected_proposal_digest"])
                if action == "prepare-delivery":
                    return await asyncio.to_thread(execution.prepare_delivery, actor, key, entity_id, body)
                if action == "cancel":
                    _exact(body, set())
                    def cancel(db):
                        return store.cancel_job_record(db, actor, entity_id)
                    def execute_cancel():
                        from openjarvis.revenue.research import RevenueResearch
                        research = RevenueResearch(store.supervisor)
                        task_result, task_id, research_cleanup = None, None, []
                        with store.supervisor._lock:
                            prior = store._db.execute("SELECT * FROM revenue_requests WHERE owner_actor=? AND request_key=?", (actor, key)).fetchone()
                            if prior and (prior["operation"] != "job.cancel:" + entity_id or prior["request_digest"] != digest({})):
                                raise RevenueConflict("The idempotency key is already bound to a different request")
                            if store._db.execute("SELECT 1 FROM revenue_attachments WHERE owner_actor=? AND request_key=?", (actor, key)).fetchone():
                                raise RevenueConflict("The idempotency key is already bound to an attachment import")
                            current = store.get(actor, "job", entity_id)
                            if current["status"] == "delivered":
                                raise RevenueConflict("A submitted delivery cannot be undone by cancelling its task")
                            if store._db.execute("SELECT 1 FROM revenue_entities WHERE owner_actor=? AND kind='delivery' "
                                "AND json_extract(payload_json,'$.job_id')=? AND status='submission_unknown'", (actor, entity_id)).fetchone():
                                raise RevenueConflict("Reconcile the uncertain delivery outcome before cancelling this business record")
                            research_cleanup = research.cancel_tasks(actor, entity_id)
                            task_id = current.get("task_id")
                            if task_id:
                                task_result = store.supervisor.cancel_link_task(task_id, actor=actor)
                            result = store._mutate(actor, key, "job.cancel:" + entity_id, {}, cancel)
                        if task_id and task_result:
                            _post_cancel_link_task_cleanup(store.supervisor, task_id, actor, task_result)
                        for research_task_id, research_result in research_cleanup:
                            _post_cancel_link_task_cleanup(store.supervisor, research_task_id, actor, research_result)
                        return result
                    return await asyncio.to_thread(execute_cancel)
            raise RevenueNotFound("Business operation not found")
        except (RevenueError, ValidationError) as exc:
            raise _map_error(exc) from None
    return router


def configure_revenue_runtime(app):
    """Reconcile durable observations/expiry; never replay external writes."""
    app.state.revenue_monitor_task = None
    app.state.revenue_monitor_stop = None
    app.state.revenue_monitor_health = {"status": "not_started", "last_tick_at": None, "last_error_type": None}

    @app.on_event("startup")
    async def start_monitor():
        supervisor = app.state.supervisor_store
        store = RevenueStore(supervisor)
        from openjarvis.revenue.research import RevenueResearch
        from openjarvis.revenue.retention import RevenueRetention
        research = RevenueResearch(supervisor)
        retention = RevenueRetention(supervisor, getattr(app.state, "revenue_artifact_store", None) or _artifact_store())
        stop = asyncio.Event()
        app.state.revenue_monitor_stop = stop
        async def monitor():
            from openjarvis.tasks.supervisor import utc_now
            while not stop.is_set():
                try:
                    await asyncio.to_thread(store.reconcile_reviews)
                    await asyncio.to_thread(store.observe_deadlines)
                    from openjarvis.revenue.attachments import ProposalAttachments
                    attachment_cleanup = await asyncio.to_thread(ProposalAttachments(store).cleanup_expired)
                    research_result = await asyncio.to_thread(research.reconcile)
                    for item in research_result["cleanup"]:
                        await asyncio.to_thread(_post_cancel_link_task_cleanup, supervisor,
                            item["task_id"], item["owner_actor"], item["result"])
                    with supervisor._lock:
                        owners = [row[0] for row in supervisor._db.execute("SELECT DISTINCT owner_actor FROM revenue_entities WHERE kind='job' AND status IN ('starting','running') LIMIT 100").fetchall()]
                    if owners:
                        execution = RevenueExecution(app, store, getattr(app.state, "revenue_artifact_store", None) or _artifact_store())
                        for actor in owners:
                            await asyncio.to_thread(execution.reconcile, actor)
                    retention_results = []
                    for due in retention.due_jobs(limit=1):
                        retention_results.append(await asyncio.to_thread(retention.cleanup,
                            due["owner_actor"], due["job_id"], expected_policy_digest=due["expected_policy_digest"]))
                    app.state.revenue_monitor_health = {"status": "degraded" if attachment_cleanup["pending"] else "running",
                        "last_tick_at": utc_now(), "last_error_type": None, "attachment_cleanup": attachment_cleanup,
                        "research_sealed": research_result["sealed"],
                        "source_cleanup_pending": sum(not item.get("cleanup_complete", False) for item in retention_results)}
                except Exception as exc:
                    app.state.revenue_monitor_health = {"status": "degraded", "last_tick_at": utc_now(), "last_error_type": type(exc).__name__}
                    logger.warning("Revenue recovery deferred (%s)", type(exc).__name__)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=10)
                except asyncio.TimeoutError:
                    pass
        app.state.revenue_monitor_task = asyncio.create_task(monitor(), name="thozha-revenue-recovery")

    @app.on_event("shutdown")
    async def stop_monitor():
        await shutdown_revenue_runtime(app)


async def shutdown_revenue_runtime(app):
    stop = getattr(app.state, "revenue_monitor_stop", None)
    task = getattr(app.state, "revenue_monitor_task", None)
    if stop:
        stop.set()
    if task:
        await asyncio.gather(task, return_exceptions=True)
    app.state.revenue_monitor_task = None
    app.state.revenue_monitor_health = dict(getattr(app.state, "revenue_monitor_health", {}), status="stopped")
