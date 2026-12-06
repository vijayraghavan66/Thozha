"""Authenticated Android API for owner-scoped durable goals.

Execution is supplied by the application through async planner/executor
callbacks. This router never creates a second authorization system and never
accepts caller-supplied approval outcomes.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, HTTPException, Request

from openjarvis.goals.engine import GoalEngine
from openjarvis.goals.models import (
    GoalActionKind,
    GoalConflict,
    GoalCreate,
    GoalDisposition,
    GoalError,
    GoalPolicy,
    GoalStatus,
    GoalStepPlan,
    GoalStepResult,
    GoalValidationError,
    GoalWakeReason,
    SupervisorApprovalOutcome,
    utc_now,
)
from openjarvis.goals.store import GoalStore
from openjarvis.tasks.supervisor import operation_digest

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/jarvis/goals", tags=["jarvis-goals"])
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{16,120}$")


async def shutdown_goal_runtime(app: Any) -> None:
    stop_event = getattr(app.state, "goal_stop_event", None)
    scheduler = getattr(app.state, "goal_scheduler_task", None)
    approval_reaper = getattr(app.state, "goal_approval_reaper_task", None)
    store = getattr(app.state, "goal_store", None)
    if stop_event is not None:
        stop_event.set()
    engine = getattr(app.state, "goal_engine", None)
    if engine is not None:
        engine._wake.set()
    if scheduler is not None:
        try:
            await asyncio.wait_for(scheduler, timeout=10)
        except asyncio.TimeoutError:
            scheduler.cancel()
            await asyncio.gather(scheduler, return_exceptions=True)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() or not scheduler.cancelled():
                raise
        except Exception:
            logger.exception("Durable goal scheduler shutdown failed")
    if approval_reaper is not None:
        try:
            await asyncio.wait_for(approval_reaper, timeout=5)
        except asyncio.TimeoutError:
            approval_reaper.cancel()
            await asyncio.gather(approval_reaper, return_exceptions=True)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() or not approval_reaper.cancelled():
                raise
        except Exception:
            logger.exception("Goal approval recovery shutdown failed")
    if store is not None:
        store.close()
    app.state.goal_store = None
    app.state.goal_engine = None
    app.state.goal_scheduler_task = None
    app.state.goal_approval_reaper_task = None
    app.state.goal_stop_event = None


def configure_goal_runtime(app: Any) -> None:
    """Install durable store/scheduler lifecycle after supervisor recovery."""

    @app.on_event("startup")
    async def _start_goal_runtime() -> None:
        if getattr(app.state, "goal_store", None) is not None:
            return
        supervisor = app.state.supervisor_store
        db_path = Path(supervisor.db_path).with_name("goals.db")
        try:
            store = GoalStore(db_path)
        except Exception as exc:
            app.state.goal_runtime_unavailable_reason = type(exc).__name__
            logger.error("Durable goal store is unavailable (%s)", type(exc).__name__)
            return
        app.state.goal_store = store
        app.state.goal_runtime_unavailable_reason = None
        planner = getattr(app.state, "goal_planner", None)
        executor = getattr(app.state, "goal_executor", None)
        if planner is None or executor is None:
            link_runner = getattr(app.state, "link_task_runner", None)
            if link_runner is not None and link_runner.is_running:
                planner = _default_goal_planner
                executor = _default_goal_executor(app)
            else:
                app.state.goal_engine = None
                app.state.goal_scheduler_task = None
                app.state.goal_runtime_unavailable_reason = (
                    getattr(app.state, "link_task_runner_unavailable_reason", None)
                    or "durable_link_runner_unavailable"
                )
                planner = None
                executor = None

        engine = None
        if planner is not None and executor is not None:
            def verify_supervisor_approval(binding):
                item = supervisor.approval(binding.approval_id)
                if (
                    item is None
                    or item.get("task_id") != binding.supervisor_task_id
                    or item.get("args_digest") != binding.supervisor_args_digest
                ):
                    return SupervisorApprovalOutcome.UNKNOWN
                safe_args = item.get("safe_args")
                if not _goal_action_args_match(safe_args, binding):
                    return SupervisorApprovalOutcome.UNKNOWN
                return {
                    "CONSUMED": SupervisorApprovalOutcome.CONSUMED,
                    "REJECTED": SupervisorApprovalOutcome.REJECTED,
                    "EXPIRED": SupervisorApprovalOutcome.EXPIRED,
                    "PENDING": SupervisorApprovalOutcome.PENDING,
                    "APPROVED": SupervisorApprovalOutcome.PENDING,
                }.get(str(item.get("status", "")), SupervisorApprovalOutcome.UNKNOWN)

            engine = GoalEngine(
                store,
                planner=planner,
                executor=executor,
                worker_id="goal-scheduler",
                approval_verifier=verify_supervisor_approval,
            )
        stop_event = asyncio.Event()
        app.state.goal_engine = engine
        app.state.goal_stop_event = stop_event
        app.state.goal_scheduler_task = (
            asyncio.create_task(engine.run_forever(stop_event), name="thozha-goal-scheduler")
            if engine is not None else None
        )
        if engine is not None:
            _reconcile_consumed_approvals(app, store, engine, supervisor)

        async def reap_goal_approvals() -> None:
            while not stop_event.is_set():
                try:
                    expired_ids = await asyncio.to_thread(store.expire_pending_approvals, limit=1000)
                    for approval_id in expired_ids:
                        item = supervisor.approval(approval_id)
                        if item is not None and item.get("status") in {"PENDING", "APPROVED"}:
                            supervisor.expire_approval(approval_id, reason="goal approval expired")
                    if engine is not None:
                        await asyncio.to_thread(_reconcile_consumed_approvals, app, store, engine, supervisor)
                except Exception as exc:
                    logger.warning("Goal approval reconciliation failed (%s)", type(exc).__name__)
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=5)
                except asyncio.TimeoutError:
                    pass

        app.state.goal_approval_reaper_task = asyncio.create_task(
            reap_goal_approvals(), name="thozha-goal-approval-recovery",
        )
        if engine is not None:
            app.state.goal_runtime_unavailable_reason = None

    @app.on_event("shutdown")
    async def _stop_goal_runtime() -> None:
        await shutdown_goal_runtime(app)


async def _default_goal_planner(view) -> GoalStepPlan:
    child_task_id = view.checkpoint.get("link_task_id") if isinstance(view.checkpoint, dict) else None
    return GoalStepPlan(
        step_key="link.monitor" if isinstance(child_task_id, str) else "link.submit",
        action_kind=GoalActionKind.READ_ONLY,
        description="Check the supervised assistant task status",
        max_live_step_seconds=10,
    )


def _safe_link_progress_summary(supervisor: Any, task_id: str) -> str:
    """Summarize persisted Link milestones without exposing raw event payloads."""
    try:
        events = supervisor.events_after(task_id, 0, 200)
    except Exception:
        events = []
    for event in reversed(events):
        kind = event.get("event_type") if isinstance(event, dict) else None
        payload = event.get("payload") if isinstance(event, dict) else None
        payload = payload if isinstance(payload, dict) else {}
        if kind == "development.tests_completed":
            tests = payload.get("tests_ran")
            failures = payload.get("failures", 0)
            errors = payload.get("errors", 0)
            if all(isinstance(value, int) and 0 <= value <= 1_000_000 for value in (tests, failures, errors)):
                return f"Tests completed: {tests} run, {failures + errors} failures."
            return "The supervised task completed a test run."
        if kind == "development.operation_started":
            operation = payload.get("operation")
            return {
                "run_tests": "Running the approved test suite.",
                "write_file": "Updating an approved project file.",
                "artifact_manifest": "Collecting the approved project manifest.",
                "artifact_export": "Preparing an approved project artifact.",
            }.get(operation, "Running an approved project operation.")
        if kind == "development.file_written":
            return "An approved project file was updated."
        if kind == "link_task.started":
            return "The supervised assistant task is running."
        if kind == "approval.created":
            return "The assistant task is waiting for your approval."
    return "The supervised assistant task is running."


def _default_goal_executor(app: Any):
    async def execute(context) -> GoalStepResult:
        supervisor = app.state.supervisor_store
        runner = getattr(app.state, "link_task_runner", None)
        if runner is None or not runner.is_running:
            return GoalStepResult(
                GoalDisposition.FAILED,
                "The durable assistant task runner is unavailable.",
                error_code="LINK_RUNNER_UNAVAILABLE",
            )
        checkpoint = dict(context.goal.checkpoint)
        child_task_id = checkpoint.get("link_task_id")
        if not isinstance(child_task_id, str):
            import hashlib

            idempotency_key = hashlib.sha256(
                f"thozha-goal-link-v1:{context.goal.goal_id}".encode("utf-8")
            ).hexdigest()
            try:
                child = await asyncio.to_thread(
                    supervisor.create_link_task,
                    context.goal.objective,
                    capability_scope=["assistant"],
                    idempotency_key=idempotency_key,
                    owner_actor=context.owner_actor,
                    goal_id=context.goal.goal_id,
                )
            except Exception as exc:
                return GoalStepResult(
                    GoalDisposition.FAILED,
                    "The supervised assistant task could not be queued.",
                    error_code=GoalEngine._error_code(exc, "LINK_TASK_CREATE_FAILED"),
                )
            child_task_id = child.get("task_id")
            if not isinstance(child_task_id, str) or not _ID_RE.fullmatch(child_task_id):
                return GoalStepResult(
                    GoalDisposition.NEEDS_REVIEW,
                    "The assistant task queue returned an invalid task identity.",
                    error_code="LINK_TASK_ID_INVALID",
                )
            checkpoint.update({"link_task_id": child_task_id, "link_idempotency_key": idempotency_key})
            if child.get("created") is True:
                runner.wake()
            return GoalStepResult(
                GoalDisposition.WAITING_UNTIL,
                "A supervisor-backed assistant task was queued; progress will be checked again shortly.",
                checkpoint=checkpoint,
                next_wake_at=utc_now() + timedelta(seconds=2),
                evidence={"source": "supervisor", "action_id": child_task_id},
            )

        task = await asyncio.to_thread(supervisor.get_task, child_task_id)
        run = await asyncio.to_thread(supervisor.link_task_run, child_task_id)
        if task is None or run is None:
            return GoalStepResult(
                GoalDisposition.NEEDS_REVIEW,
                "The persisted assistant task could not be found; review is required.",
                checkpoint=checkpoint,
                error_code="LINK_TASK_NOT_FOUND",
            )
        if run.get("owner_actor") != context.owner_actor or run.get("scope") != '["assistant"]':
            return GoalStepResult(
                GoalDisposition.NEEDS_REVIEW,
                "The persisted assistant task owner or authorization scope changed.",
                checkpoint=checkpoint,
                error_code="LINK_TASK_BINDING_MISMATCH",
            )
        state = str(run.get("status") or task.get("state") or "UNKNOWN").upper()
        if state == "COMPLETED":
            from openjarvis.goals.models import sanitize_public_summary

            missing_evidence = _missing_supervisor_tool_evidence(
                supervisor, child_task_id, task
            )
            if missing_evidence:
                labels = ", ".join(missing_evidence[:8])
                return GoalStepResult(
                    GoalDisposition.NEEDS_REVIEW,
                    "The supervised assistant returned a final response, but the "
                    f"Supervisor has no verified execution evidence for: {labels}. "
                    "This goal is not marked completed.",
                    checkpoint=checkpoint,
                    error_code="SUPERVISOR_TOOL_EVIDENCE_MISSING",
                )
            result_text = str(run.get("result_text") or run.get("result_summary") or "Assistant task completed.")
            safe_result = sanitize_public_summary(result_text, limit=8_000)
            checkpoint["final_result"] = safe_result
            return GoalStepResult(
                GoalDisposition.COMPLETED,
                safe_result[:500],
                checkpoint=checkpoint,
                progress=100,
                evidence={"source": "supervisor", "action_id": child_task_id},
            )
        if state in {"FAILED", "CANCELLED", "REJECTED", "EXPIRED"}:
            error = str(run.get("last_error") or state).upper()
            import re as _re

            error_code = _re.sub(r"[^A-Z0-9_]", "_", error)[:64]
            if not error_code or not error_code[0].isalpha():
                error_code = "LINK_TASK_FAILED"
            return GoalStepResult(
                GoalDisposition.FAILED,
                f"The supervised assistant task ended with status {state.lower()}.",
                checkpoint=checkpoint,
                error_code=error_code,
            )
        if state == "NEEDS_REVIEW":
            from openjarvis.goals.models import sanitize_public_summary

            error = str(run.get("last_error") or "LINK_TASK_NEEDS_REVIEW").upper()
            error = re.sub(r"[^A-Z0-9_]", "_", error)[:64]
            result = sanitize_public_summary(str(run.get("result_text") or ""), limit=8_000)
            if result:
                checkpoint["final_result"] = result
            return GoalStepResult(
                GoalDisposition.NEEDS_REVIEW,
                "The supervised assistant task needs owner review before continuing.",
                checkpoint=checkpoint,
                error_code=error if error and error[0].isalpha() else "LINK_TASK_NEEDS_REVIEW",
            )
        summary = (
            "The supervised assistant task is waiting for your approval."
            if state == "WAITING_APPROVAL"
            else _safe_link_progress_summary(supervisor, child_task_id)
        )
        return GoalStepResult(
            GoalDisposition.WAITING_UNTIL,
            summary,
            checkpoint=checkpoint,
            next_wake_at=utc_now() + timedelta(seconds=15 if state == "WAITING_APPROVAL" else 3),
            evidence={"source": "supervisor", "action_id": child_task_id},
        )

    return execute


def _missing_supervisor_tool_evidence(
    supervisor: Any, task_id: str, task: dict[str, Any]
) -> list[str]:
    """Require tool-generated evidence before completing an app-use goal."""
    from openjarvis.security.authorization_policy import task_authorization_scope

    scoped = task_authorization_scope(task)
    if scoped is None:
        return []
    scope, _scope_id = scoped
    events = supervisor.events(task_id)
    completed: set[str] = set()
    public_browser = scope.get("public_browser")
    background_youtube = scope.get("background_youtube") is True
    for event in events:
        event_type = event.get("event_type")
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if (
            event_type == "browser.task.completed"
            and payload.get("verified") is True
            and payload.get("cleanup_verified") is True
            and payload.get("headless") is True
        ):
            if (
                payload.get("operation") == "background_browser_youtube_search"
                and background_youtube
                and isinstance(public_browser, dict)
                and isinstance(public_browser.get("query"), str)
                and payload.get("query_sha256") == hashlib.sha256(
                    public_browser["query"].encode("utf-8")
                ).hexdigest()
                and isinstance(payload.get("page_url"), str)
                and urlsplit(payload["page_url"]).scheme == "https"
                and urlsplit(payload["page_url"]).netloc == "www.youtube.com"
                and urlsplit(payload["page_url"]).path == "/results"
                and parse_qs(urlsplit(payload["page_url"]).query).get("search_query")
                == [public_browser["query"]]
                and type(payload.get("result_count")) is int
                and payload["result_count"] > 0
                and isinstance(payload.get("results"), list)
                and bool(payload["results"])
            ):
                completed.add("chrome:youtube_search")
            if (
                payload.get("operation") == "background_browser_diagnose_fixture"
                and payload.get("page_url") == "http://thozha-fixture.invalid/index.html"
                and isinstance(payload.get("javascript_exception"), dict)
                and payload["javascript_exception"].get("source_url") == "http://thozha-fixture.invalid/app.js"
                and payload["javascript_exception"].get("line") == 2
                and isinstance(payload.get("failed_request"), dict)
                and payload["failed_request"].get("url") == "http://127.0.0.1:1/thozha-fixture-missing.png"
                and isinstance(payload["failed_request"].get("error"), str)
                and payload["failed_request"]["error"].startswith("net::ERR_")
            ):
                completed.add("chrome:devtools_diagnosis")
        if event_type == "mac.finder.list_completed":
            operation = payload.get("operation")
            if operation in {"finder_list_directory", "finder_find_files"}:
                completed.add("finder:search")
        elif event_type == "mac.finder.open_completed":
            completed.add("finder:open")
        elif (
            event_type == "mac.finder.reveal_completed"
            and payload.get("selection_verified") is True
        ):
            completed.add("finder:reveal")
        elif event_type == "finder.summary_written" and payload.get("readback_verified") is True:
            completed.add("finder:write_summary")
        elif event_type == "mac.intellij.project_opened":
            completed.add("intellij:open_project")
        elif event_type == "mac.intellij.inspection_completed":
            completed.add("intellij:inspect_project")
        elif event_type == "mac.intellij.diagnostic_completed":
            completed.add("intellij:diagnose_java")
        elif event_type == "mac.safari.research_completed":
            required = scope.get("public_research")
            required_count = required.get("source_limit") if isinstance(required, dict) else 0
            source_count = payload.get("source_count")
            source_hosts = payload.get("source_hosts")
            if (
                isinstance(source_count, int)
                and not isinstance(source_count, bool)
                and isinstance(required_count, int)
                and source_count >= required_count
                and isinstance(source_hosts, list)
                and len({host for host in source_hosts if isinstance(host, str)})
                >= required_count
            ):
                completed.add("safari:public_research")
        elif event_type == "mac.desktop.safari_search_completed":
            result_count = payload.get("result_count")
            if (
                payload.get("success") is True
                and isinstance(result_count, int)
                and not isinstance(result_count, bool)
                and result_count > 0
            ):
                completed.add("safari:youtube_search")

    required: set[str] = set()
    finder = scope.get("finder")
    if isinstance(finder, dict):
        raw_operations = finder.get("operations")
        operations = {
            operation
            for operation in raw_operations
            if isinstance(operation, str)
        } if isinstance(raw_operations, list) else set()
        if operations & {"list", "find"}:
            required.add("finder:search")
        required.update(
            f"finder:{op}"
            for op in operations
            if op in {"open", "reveal", "write_summary"}
        )
    intellij = scope.get("intellij")
    if isinstance(intellij, dict):
        raw_operations = intellij.get("operations")
        operations = {
            operation
            for operation in raw_operations
            if isinstance(operation, str)
        } if isinstance(raw_operations, list) else set()
        required.update(
            f"intellij:{op}"
            for op in operations
            if op in {"open_project", "inspect_project", "diagnose_java"}
        )
    if isinstance(scope.get("public_research"), dict):
        required.add("safari:public_research")
    if isinstance(public_browser, dict):
        required.add("chrome:youtube_search" if background_youtube else "safari:youtube_search")

    research = scope.get("repository_research")
    if isinstance(research, dict):
        projects = set(research["projects"])
        required.add("research:sources")
        retrieved: set[str] = set()
        for event in events:
            payload = event.get("payload") or {}
            if event.get("event_type") == "research.repository_read" and payload.get("url") in projects:
                retrieved.add(payload["url"])
            if (
                event.get("event_type") == "research.report_written"
                and retrieved == projects
                and payload.get("filename") == "research-report.md"
                and bool(re.fullmatch(r"[0-9a-f]{64}", str(payload.get("sha256", ""))))
            ):
                completed.add("research:report")
        if retrieved == projects:
            completed.add("research:sources")
        if research.get("write_report") is True:
            required.add("research:report")

    public_search = scope.get("public_search")
    if isinstance(public_search, dict) and isinstance(public_search.get("query"), str):
        required.add("chrome:public_search")
        expected_query_digest = hashlib.sha256(public_search["query"].encode("utf-8")).hexdigest()
        browser_open_seq = 0
        query_input_seq = 0
        query_submit_seq = 0
        result_observed = False
        for event in events:
            event_type = event.get("event_type")
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            seq = int(event.get("seq") or 0)
            if (
                event_type == "mac.desktop.browser_completed"
                and payload.get("app") == "agent-browser"
                and payload.get("success") is True
                and isinstance(payload.get("browser_session_id"), str)
            ):
                browser_open_seq = max(browser_open_seq, seq)
            elif (
                event_type == "mac.desktop.dispatch_completed"
                and payload.get("app") == "agent-browser"
                and payload.get("action") == "launch"
                and payload.get("verified") is True
            ):
                browser_open_seq = max(browser_open_seq, seq)
            elif (
                event_type == "mac.desktop.dispatch_completed"
                and payload.get("app") == "agent-browser"
                and payload.get("success") is True
                and payload.get("query_verified") is True
                and payload.get("query_exact") is True
                and payload.get("public_search_query_sha256") == expected_query_digest
            ):
                if payload.get("public_search_phase") == "query_input":
                    query_input_seq = max(query_input_seq, seq)
                elif payload.get("public_search_phase") == "query_submit":
                    query_submit_seq = max(query_submit_seq, seq)
            elif (
                event_type == "mac.desktop.visual_observed"
                and payload.get("app") == "agent-browser"
                and isinstance(payload.get("page_url"), str)
                and (urlsplit(payload["page_url"]).hostname or "").lower() in {"google.com", "www.google.com"}
                and isinstance(payload.get("accessibility_link_count"), int)
                and payload.get("accessibility_link_count", 0) > 0
                and seq > query_submit_seq > query_input_seq > browser_open_seq > 0
            ):
                result_observed = True
        if browser_open_seq and query_input_seq and query_submit_seq and result_observed:
            completed.add("chrome:public_search")

    if scope.get("chrome_devtools") is True and scope.get("browser_fixture") is True:
        required.add("chrome:devtools_diagnosis")
        fixture_seq = 0
        devtools_seq = 0
        diagnosis_observed = False
        for event in events:
            event_type = event.get("event_type")
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            seq = int(event.get("seq") or 0)
            if (
                event_type == "mac.desktop.computer_use_fixture_created"
                and payload.get("app") == "agent-browser"
                and payload.get("success") is True
                and isinstance(payload.get("fixture_id"), str)
            ):
                fixture_seq = max(fixture_seq, seq)
            elif (
                event_type == "mac.desktop.dispatch_completed"
                and payload.get("app") == "agent-browser"
                and payload.get("action") == "press_key"
                and payload.get("key") in {"cmd+alt+i", "F12"}
                and payload.get("verified") is True
            ):
                devtools_seq = max(devtools_seq, seq)
            elif (
                event_type == "mac.desktop.visual_observed"
                and payload.get("app") == "agent-browser"
                and isinstance(payload.get("page_url"), str)
                and urlsplit(payload["page_url"]).scheme == "file"
                and payload.get("console_reference_error_observed") is True
                and payload.get("console_source_line_observed") is True
                and payload.get("console_network_failure_observed") is True
                and payload.get("fixture_loopback_request_observed") is True
                and seq > devtools_seq > fixture_seq > 0
            ):
                diagnosis_observed = True
        if fixture_seq and devtools_seq and diagnosis_observed:
            completed.add("chrome:devtools_diagnosis")

    labels = {
        "finder:search": "Finder directory or file search",
        "finder:open": "Finder file open",
        "finder:reveal": "Finder file reveal",
        "finder:write_summary": "verified summary artifact",
        "intellij:open_project": "IntelliJ project open",
        "intellij:inspect_project": "IntelliJ project inspection",
        "intellij:diagnose_java": "IntelliJ Java diagnosis",
        "safari:public_research": "Safari public research",
        "safari:youtube_search": "YouTube search results",
        "chrome:youtube_search": "verified headless YouTube search results",
        "chrome:public_search": "verified isolated Chrome public search and result observation",
        "chrome:devtools_diagnosis": "Chrome DevTools JavaScript error, source-line, and failed loopback request diagnosis",
        "research:sources": "all requested public repository sources",
        "research:report": "verified Markdown research artifact",
        "desktop:interactive": "interactive desktop session",
    }
    if not required and any(
        event.get("event_type") == "authorization.decision"
        and str((event.get("payload") or {}).get("reason", "")).startswith("INTERACTIVE_REQUIRED:")
        for event in events
    ):
        required.add("desktop:interactive")
    return [labels[key] for key in sorted(required - completed)]


def _device_owner(request: Request) -> str:
    from openjarvis.server.supervisor_routes import authorize_supervisor_request

    actor = authorize_supervisor_request(request)
    if not actor.startswith("device:"):
        raise HTTPException(status_code=403, detail="An enrolled device token is required")
    return actor


def goal_runtime_health(app: Any) -> dict[str, Any]:
    """Inspect actual scheduler/reaper tasks without executing work or a model."""
    state = app.state
    engine = getattr(state, "goal_engine", None)
    scheduler = getattr(state, "goal_scheduler_task", None)
    reaper = getattr(state, "goal_approval_reaper_task", None)
    stop = getattr(state, "goal_stop_event", None)
    loop = engine.scheduler_health() if isinstance(engine, GoalEngine) else {}
    scheduler_alive = isinstance(scheduler, asyncio.Task) and not scheduler.done()
    reaper_alive = isinstance(reaper, asyncio.Task) and not reaper.done()
    reason = None
    if getattr(state, "goal_store", None) is None:
        reason = "goal_storage_unavailable"
    elif engine is None:
        reason = "goal_executor_unavailable"
    elif stop is not None and stop.is_set():
        reason = "goal_scheduler_stopping"
    elif not scheduler_alive:
        reason = "goal_scheduler_stopped"
    elif loop.get("state") not in {"running", "recovering"}:
        reason = "goal_scheduler_starting"
    elif not reaper_alive:
        reason = "goal_approval_reaper_stopped"
    elif loop.get("state") == "recovering":
        reason = "goal_scheduler_recovering"
    elif loop.get("last_success_at") is None:
        reason = "goal_scheduler_starting"
    return {
        "state": "ready" if reason is None else "degraded" if scheduler_alive else "unavailable",
        "reason": reason,
        "scheduler_alive": scheduler_alive,
        "approval_reaper_alive": reaper_alive,
        **{key: value for key, value in loop.items() if key != "state"},
    }


def _store(request: Request, *, require_executor: bool = False) -> GoalStore:
    store = getattr(request.app.state, "goal_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Durable goal storage is unavailable")
    if require_executor:
        health = goal_runtime_health(request.app)
        if health["state"] != "ready":
            raise HTTPException(status_code=503, detail=f"Goal execution is unavailable: {health['reason']}")
    return store


def _task_id_for_goal(store: GoalStore, goal_id: str, owner_actor: str) -> str | None:
    # The binding table is private to this same durable store. Only an owner
    # scoped supervisor task ID is projected to the companion.
    with store._lock:
        row = store._db.execute(
            "SELECT supervisor_task_id FROM goal_approval_bindings "
            "WHERE goal_id=? AND owner_actor=? ORDER BY created_at DESC LIMIT 1",
            (goal_id, owner_actor),
        ).fetchone()
    if row is None:
        return None
    value = row["supervisor_task_id"]
    return str(value) if isinstance(value, str) and _ID_RE.fullmatch(value) else None


def _goal_binding_for_approval(store: GoalStore | None, approval_id: str):
    if store is None or not _ID_RE.fullmatch(approval_id or ""):
        return None
    with store._lock:
        return store._db.execute(
            "SELECT * FROM goal_approval_bindings WHERE approval_id=?", (approval_id,),
        ).fetchone()


def _supervisor_task_owner(supervisor: Any, task_id: str) -> str | None:
    run = supervisor.link_task_run(task_id)
    if run and isinstance(run.get("owner_actor"), str):
        return run["owner_actor"]
    task = supervisor.get_task(task_id)
    if task is None:
        return None
    try:
        recovery = json.loads(task.get("recovery_json") or "{}")
    except (TypeError, ValueError):
        return None
    owner = recovery.get("owner_actor")
    return owner if isinstance(owner, str) else None


def _goal_action_args_match(arguments: Any, binding: Any) -> bool:
    if not isinstance(arguments, dict):
        return False
    metadata = arguments.get("goal_action")
    return (
        isinstance(metadata, dict)
        and metadata.get("goal_id") == _binding_value(binding, "goal_id")
        and metadata.get("owner_actor") == _binding_value(binding, "owner_actor")
        and metadata.get("run_key") == _binding_value(binding, "run_key")
        and metadata.get("action_digest") == _binding_value(binding, "action_digest")
    )


def _booking_approval_incomplete(arguments: Any) -> bool:
    """Block booking/hold approvals unless the stored quote is complete and current."""
    if not isinstance(arguments, dict):
        return True
    action = arguments.get("goal_action")
    action = action if isinstance(action, dict) else {}
    operation = str(action.get("operation") or arguments.get("operation") or "").lower()
    kind = str(action.get("action_kind") or "").lower()
    booking_action = kind in {"hold_seats", "book", "booking", "reservation"} or any(
        marker in operation for marker in ("movie_book", "movie_set_seat", "seat_hold", "hold_seat", "booking", "book_ticket")
    )
    if not booking_action:
        return False
    quote = arguments.get("booking_details")
    if not isinstance(quote, dict) or quote.get("quote_complete") is not True:
        return True
    required_strings = ("title", "venue", "date", "showtime", "currency", "source", "expires_at")
    if any(not isinstance(quote.get(key), str) or not quote[key].strip() for key in required_strings):
        return True
    if not re.fullmatch(r"[A-Z]{3}", quote["currency"]):
        return True
    seats = quote.get("seats")
    count = quote.get("ticket_count")
    if (not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 12
            or not isinstance(seats, list) or len(seats) != count
            or any(not isinstance(seat, str) or not seat.strip() for seat in seats)):
        return True
    charges = quote.get("charges")
    total = quote.get("total_minor")
    if not isinstance(charges, list) or not charges or not isinstance(total, int) or isinstance(total, bool):
        return True
    if any(not isinstance(row, dict) or not isinstance(row.get("label"), str)
           or not isinstance(row.get("amount_minor"), int) or isinstance(row.get("amount_minor"), bool)
           or row["amount_minor"] < 0 for row in charges):
        return True
    if sum(row["amount_minor"] for row in charges) != total:
        return True
    try:
        expires = datetime.fromisoformat(quote["expires_at"].replace("Z", "+00:00"))
    except ValueError:
        return True
    return expires.tzinfo is None or expires <= datetime.now(timezone.utc)


def _binding_value(binding: Any, key: str) -> Any:
    try:
        return binding[key]
    except (TypeError, KeyError, IndexError):
        return getattr(binding, key, None)


def _consume_exact_goal_approval(supervisor: Any, binding: Any) -> SupervisorApprovalOutcome:
    """Consume a real tapped approval using only its stored, digest-bound args."""
    approval_id = str(_binding_value(binding, "approval_id"))
    task_id = str(_binding_value(binding, "supervisor_task_id"))
    owner_actor = str(_binding_value(binding, "owner_actor"))
    args_digest = str(_binding_value(binding, "supervisor_args_digest"))
    item = supervisor.approval(approval_id)
    if (
        item is None
        or item.get("task_id") != task_id
        or item.get("args_digest") != args_digest
        or _supervisor_task_owner(supervisor, task_id) != owner_actor
    ):
        return SupervisorApprovalOutcome.UNKNOWN
    if not _goal_action_args_match(item.get("safe_args"), binding):
        return SupervisorApprovalOutcome.UNKNOWN
    status = str(item.get("status", ""))
    try:
        expiry = datetime.fromisoformat(str(item.get("expires_at", "")).replace("Z", "+00:00"))
        if expiry.tzinfo is None:
            return SupervisorApprovalOutcome.UNKNOWN
    except (TypeError, ValueError):
        return SupervisorApprovalOutcome.UNKNOWN
    if status in {"PENDING", "APPROVED"} and expiry <= datetime.now(timezone.utc):
        supervisor.expire_approval(approval_id, reason="goal approval expired")
        item = supervisor.approval(approval_id) or {}
        status = str(item.get("status", ""))
    if status == "REJECTED":
        return SupervisorApprovalOutcome.REJECTED
    if status == "EXPIRED":
        return SupervisorApprovalOutcome.EXPIRED
    if status == "CONSUMED":
        return SupervisorApprovalOutcome.CONSUMED
    if status != "APPROVED":
        return SupervisorApprovalOutcome.PENDING
    try:
        operation = item["operation"]
        target = item["target"]
        arguments = json.loads(item.get("arguments_json") or "null")
    except (KeyError, TypeError, ValueError):
        return SupervisorApprovalOutcome.UNKNOWN
    if not isinstance(operation, str) or not isinstance(target, str) or not isinstance(arguments, dict):
        return SupervisorApprovalOutcome.UNKNOWN
    if (operation_digest(operation, target, arguments) != args_digest
            or not _goal_action_args_match(arguments, binding)):
        return SupervisorApprovalOutcome.UNKNOWN
    if _booking_approval_incomplete(arguments):
        return SupervisorApprovalOutcome.UNKNOWN
    consumed = supervisor.consume_approval(
        approval_id,
        task_id=task_id,
        operation=operation,
        target=target,
        arguments=arguments,
    )
    if consumed:
        consumed_item = supervisor.approval(approval_id) or {}
        if not _goal_action_args_match(consumed_item.get("safe_args"), binding):
            return SupervisorApprovalOutcome.UNKNOWN
        return SupervisorApprovalOutcome.CONSUMED
    refreshed = supervisor.approval(str(binding["approval_id"])) or {}
    if refreshed.get("status") == "CONSUMED":
        return SupervisorApprovalOutcome.CONSUMED
    if refreshed.get("status") == "EXPIRED":
        return SupervisorApprovalOutcome.EXPIRED
    if refreshed.get("status") == "REJECTED":
        return SupervisorApprovalOutcome.REJECTED
    return SupervisorApprovalOutcome.PENDING


def _reconcile_consumed_approvals(app: Any, store: GoalStore, engine: GoalEngine, supervisor: Any) -> None:
    """Finish the GoalStore half of approval consumption after a process restart."""
    with store._lock:
        rows = store._db.execute(
            "SELECT approval_id,goal_id,owner_actor FROM goal_approval_bindings WHERE status='pending' ORDER BY created_at"
        ).fetchall()
    for row in rows:
        try:
            binding = store.pending_approval_binding(row["goal_id"], row["owner_actor"], row["approval_id"])
            outcome = _consume_exact_goal_approval(supervisor, binding)
            if outcome in {
                SupervisorApprovalOutcome.CONSUMED,
                SupervisorApprovalOutcome.REJECTED,
                SupervisorApprovalOutcome.EXPIRED,
                SupervisorApprovalOutcome.UNKNOWN,
            }:
                engine.resolve_supervisor_approval(
                    binding.goal_id,
                    binding.owner_actor,
                    binding.approval_id,
                    event_id="startup-reconcile-" + binding.approval_id,
                )
        except Exception as exc:
            logger.warning("Goal approval recovery deferred (%s)", type(exc).__name__)


def _goal_payload(store: GoalStore, snapshot, owner_actor: str, supervisor: Any | None = None) -> dict[str, Any]:
    result = snapshot.to_wire()
    result["result_summary"] = snapshot.summary
    result["artifacts"] = []
    final_result = snapshot.checkpoint.get("final_result") if isinstance(snapshot.checkpoint, dict) else None
    if snapshot.status == GoalStatus.COMPLETED and isinstance(final_result, str):
        result["result_text"] = final_result[:8_000]
    task_id = _task_id_for_goal(store, snapshot.goal_id, owner_actor)
    if task_id is None and isinstance(snapshot.checkpoint, dict):
        child_id = snapshot.checkpoint.get("link_task_id")
        if isinstance(child_id, str) and _ID_RE.fullmatch(child_id):
            child = supervisor.link_task_run(child_id) if supervisor is not None else None
            if child is not None and child.get("owner_actor") == owner_actor:
                task_id = child_id
    if task_id:
        result["task_id"] = task_id
        try:
            from openjarvis.server.supervisor_routes import _artifact_store

            artifacts = _artifact_store().list_for_task(task_id, owner_actor.removeprefix("device:"))
            result["artifacts"] = [
                artifact.to_wire(download_path=f"/v1/jarvis/tasks/{task_id}/artifacts/{artifact.artifact_id}/download")
                for artifact in artifacts
            ]
        except Exception as exc:
            logger.warning("Goal artifact projection failed (%s)", type(exc).__name__)
    return result


def _map_goal_error(exc: Exception) -> HTTPException:
    if isinstance(exc, GoalValidationError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, GoalConflict):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, GoalError):
        return HTTPException(status_code=404, detail="Goal not found")
    logger.error("Goal request failed (%s)", type(exc).__name__)
    return HTTPException(status_code=500, detail="Goal request could not be completed")


async def _json_body(request: Request, maximum_bytes: int = 32_768) -> dict[str, Any]:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="Content-Type must be application/json")
    length = request.headers.get("content-length")
    if length:
        try:
            if int(length) > maximum_bytes:
                raise HTTPException(status_code=413, detail="Goal request is too large")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length") from exc
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > maximum_bytes:
            raise HTTPException(status_code=413, detail="Goal request is too large")
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Expected JSON goal request") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Goal request must be an object")
    return body


@router.get("")
async def list_goals(request: Request, include_terminal: bool = True, limit: int = 100) -> dict[str, Any]:
    owner = _device_owner(request)
    store = _store(request)
    try:
        goals = store.list_goals(owner, include_terminal=include_terminal, limit=limit)
    except Exception as exc:
        raise _map_goal_error(exc) from exc
    return {"goals": [_goal_payload(store, goal, owner, request.app.state.supervisor_store) for goal in goals]}


@router.post("")
async def submit_goal(request: Request) -> dict[str, Any]:
    owner = _device_owner(request)
    store = _store(request, require_executor=True)
    body = await _json_body(request)
    required = {"idempotency_key", "title", "objective", "deadline_at"}
    if not required.issubset(body) or set(body) - (required | {"preferences"}):
        raise HTTPException(status_code=422, detail="idempotency_key, title, objective, and deadline_at are required")
    preferences = body.get("preferences", {})
    if not isinstance(preferences, dict):
        raise HTTPException(status_code=422, detail="preferences must be an object")
    try:
        request_model = GoalCreate(
            owner_actor=owner,
            idempotency_key=body["idempotency_key"],
            title=body["title"],
            objective=body["objective"],
            deadline_at=body["deadline_at"],
            preferences=preferences,
            policy=GoalPolicy(),
        )
        snapshot, created = store.create_goal(request_model)
        engine = request.app.state.goal_engine
        engine._wake.set()
    except Exception as exc:
        raise _map_goal_error(exc) from exc
    return {"goal": _goal_payload(store, snapshot, owner, request.app.state.supervisor_store), "created": created}


@router.get("/{goal_id}")
async def get_goal(goal_id: str, request: Request) -> dict[str, Any]:
    owner = _device_owner(request)
    if not _ID_RE.fullmatch(goal_id or ""):
        raise HTTPException(status_code=404, detail="Goal not found")
    store = _store(request)
    try:
        return {"goal": _goal_payload(store, store.get_goal(goal_id, owner), owner, request.app.state.supervisor_store)}
    except Exception as exc:
        raise _map_goal_error(exc) from exc


@router.get("/{goal_id}/events")
async def get_goal_events(
    goal_id: str,
    request: Request,
    after_seq: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    owner = _device_owner(request)
    if not _ID_RE.fullmatch(goal_id or ""):
        raise HTTPException(status_code=404, detail="Goal not found")
    store = _store(request)
    try:
        events = store.events_after(goal_id, owner, after_seq=after_seq, limit=limit)
    except Exception as exc:
        raise _map_goal_error(exc) from exc
    return {"events": [event.to_wire() for event in events], "after_seq": after_seq}


@router.post("/{goal_id}/cancel")
async def cancel_goal(goal_id: str, request: Request) -> dict[str, Any]:
    owner = _device_owner(request)
    if not _ID_RE.fullmatch(goal_id or ""):
        raise HTTPException(status_code=404, detail="Goal not found")
    store = _store(request)
    try:
        engine = getattr(request.app.state, "goal_engine", None)
        before = store.get_goal(goal_id, owner)
        child_task_id = before.checkpoint.get("link_task_id") if isinstance(before.checkpoint, dict) else None
        action_uncertain = False
        if isinstance(child_task_id, str) and _ID_RE.fullmatch(child_task_id):
            try:
                child_cancel = request.app.state.supervisor_store.cancel_link_task(
                    child_task_id, actor=owner,
                )
                action_uncertain = bool(child_cancel.get("action_may_have_started"))
            except (KeyError, PermissionError, RuntimeError):
                # A failed cancellation check cannot prove that the child
                # operation stopped before dispatch.
                action_uncertain = True
        with store._lock:
            pending = store._db.execute(
                "SELECT approval_id FROM goal_approval_bindings WHERE goal_id=? AND owner_actor=? AND status='pending'",
                (goal_id, owner),
            ).fetchall()
        snapshot = (
            await engine.cancel_goal(goal_id, owner, uncertain_action=action_uncertain)
            if engine is not None
            else store.cancel_goal(goal_id, owner, uncertain_action=action_uncertain)
        )
        # Remove cancelled goal approvals from the Android inbox so they
        # cannot be tapped later as detached supervisor actions.
        supervisor = request.app.state.supervisor_store
        for row in pending:
            item = supervisor.approval(row["approval_id"])
            if item is not None and item.get("status") in {"PENDING", "APPROVED"}:
                supervisor.expire_approval(row["approval_id"], reason="goal cancelled")
        return {"goal": _goal_payload(store, snapshot, owner, request.app.state.supervisor_store)}
    except Exception as exc:
        raise _map_goal_error(exc) from exc


@router.post("/{goal_id}/resume")
async def resume_goal(goal_id: str, request: Request) -> dict[str, Any]:
    owner = _device_owner(request)
    if not _ID_RE.fullmatch(goal_id or ""):
        raise HTTPException(status_code=404, detail="Goal not found")
    body = await _json_body(request, maximum_bytes=4096)
    if set(body) - {"event_id", "confirmed_state"}:
        raise HTTPException(status_code=422, detail="Unexpected resume request field")
    event_id = body.get("event_id")
    if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id):
        raise HTTPException(status_code=422, detail="event_id must be a URL-safe 16–120 character value")
    store = _store(request, require_executor=True)
    engine: GoalEngine = request.app.state.goal_engine
    try:
        current = store.get_goal(goal_id, owner)
        if current.status == GoalStatus.WAITING_APPROVAL:
            raise GoalConflict("waiting approvals can only be resolved through the supervisor approval flow")
        if current.status == GoalStatus.NEEDS_REVIEW:
            if body.get("confirmed_state") is not True:
                raise GoalValidationError("confirmed_state=true is required after owner review")
            reason = GoalWakeReason.USER_CONFIRMED_STATE
            checkpoint = {"owner_confirmed_state": True}
        elif current.status == GoalStatus.NEEDS_USER:
            reason = GoalWakeReason.USER_RESPONSE
            checkpoint = {"user_confirmed_handoff": True}
        else:
            reason = GoalWakeReason.USER_REQUESTED
            checkpoint = None
        snapshot, changed = engine.wake_on_event(
            goal_id, owner, reason, event_id=event_id, checkpoint_update=checkpoint,
            summary="The owner resumed this goal from the companion.",
        )
        return {"goal": _goal_payload(store, snapshot, owner, request.app.state.supervisor_store), "resumed": changed}
    except Exception as exc:
        raise _map_goal_error(exc) from exc


@router.post("/{goal_id}/approvals/{approval_id}/resolve")
async def resolve_goal_approval(goal_id: str, approval_id: str, request: Request) -> dict[str, Any]:
    """Reconcile a real SupervisorStore decision; body cannot supply its outcome."""
    owner = _device_owner(request)
    if not _ID_RE.fullmatch(goal_id or "") or not _ID_RE.fullmatch(approval_id or ""):
        raise HTTPException(status_code=404, detail="Goal approval not found")
    body = await _json_body(request, maximum_bytes=4096)
    if set(body) != {"event_id"} or not isinstance(body.get("event_id"), str) or not _EVENT_ID_RE.fullmatch(body["event_id"]):
        raise HTTPException(status_code=422, detail="event_id is required")
    store = _store(request, require_executor=True)
    engine: GoalEngine = request.app.state.goal_engine
    try:
        try:
            binding = store.pending_approval_binding(goal_id, owner, approval_id)
        except GoalError:
            with store._lock:
                resolved = store._db.execute(
                    "SELECT status,resolution_event_id FROM goal_approval_bindings "
                    "WHERE approval_id=? AND goal_id=? AND owner_actor=?",
                    (approval_id, goal_id, owner),
                ).fetchone()
            if resolved is not None and resolved["status"] != "pending":
                return {
                    "status": str(resolved["status"]),
                    "goal": _goal_payload(store, store.get_goal(goal_id, owner), owner, request.app.state.supervisor_store),
                    "changed": False,
                }
            raise GoalConflict("goal approval was already resolved")
        item = request.app.state.supervisor_store.approval(approval_id)
        if item is None or item.get("task_id") != binding.supervisor_task_id or item.get("args_digest") != binding.supervisor_args_digest:
            raise GoalConflict("supervisor approval does not match this goal action")
        if item.get("status") == "APPROVED":
            try:
                approved_arguments = json.loads(item.get("arguments_json") or "null")
            except (TypeError, ValueError):
                approved_arguments = None
            if _booking_approval_incomplete(approved_arguments):
                raise HTTPException(status_code=409, detail="Booking approval requires current seat identifiers and a complete, unexpired quote")
        outcome = _consume_exact_goal_approval(request.app.state.supervisor_store, binding)
        if outcome == SupervisorApprovalOutcome.PENDING:
            return {"status": "pending", "goal": _goal_payload(store, store.get_goal(goal_id, owner), owner, request.app.state.supervisor_store)}
        snapshot, changed = engine.resolve_supervisor_approval(
            goal_id, owner, approval_id, event_id=body["event_id"],
        )
        return {"status": "resolved", "goal": _goal_payload(store, snapshot, owner, request.app.state.supervisor_store), "changed": changed}
    except Exception as exc:
        raise _map_goal_error(exc) from exc


__all__ = ["configure_goal_runtime", "goal_runtime_health", "router"]
