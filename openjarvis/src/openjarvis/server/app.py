"""FastAPI application factory for the OpenJarvis API server."""

from __future__ import annotations

import asyncio
import logging
import os
import pathlib
import re
import stat
import sys
import threading
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from openjarvis.server.analytics_routes import (
    configure_analytics,
    stop_analytics,
)
from openjarvis.server.analytics_routes import (
    router as analytics_router,
)
from openjarvis.server.api_routes import include_all_routes
from openjarvis.server.comparison import comparison_router
from openjarvis.server.connectors_router import create_connectors_router
from openjarvis.server.dashboard import dashboard_router
from openjarvis.server.digest_routes import create_digest_router
from openjarvis.server.research_router import router as research_router
from openjarvis.server.routes import router
from openjarvis.server.upload_router import router as upload_router

logger = logging.getLogger(__name__)
_MANAGED_SHUTDOWN_GRACE_SECONDS = 0.25
_MANAGED_SHUTDOWN_DRAIN_SECONDS = 10.0


def _restore_sendblue_bindings(app: FastAPI) -> None:
    """Restore SendBlue channel bindings from the database on startup.

    If a SendBlue binding was created via the Messaging tab and the server
    restarts, this ensures the ChannelBridge + DeepResearchAgent are wired
    up so incoming webhooks continue to work.
    """
    try:
        mgr = getattr(app.state, "agent_manager", None)
        if mgr is None:
            return

        # Check all agents for sendblue bindings
        for agent in mgr.list_agents():
            agent_id = agent.get("id", agent.get("agent_id", ""))
            bindings = mgr.list_channel_bindings(agent_id)
            for b in bindings:
                if b.get("channel_type") != "sendblue":
                    continue
                config = b.get("config", {})
                api_key_id = config.get("api_key_id", "")
                api_secret_key = config.get("api_secret_key", "")
                from_number = config.get("from_number", "")
                if not api_key_id or not api_secret_key:
                    continue

                from openjarvis.channels.sendblue import SendBlueChannel

                sb = SendBlueChannel(
                    api_key_id=api_key_id,
                    api_secret_key=api_secret_key,
                    from_number=from_number,
                )
                sb.connect()
                app.state.sendblue_channel = sb

                # Create ChannelBridge if none exists
                bridge = getattr(app.state, "channel_bridge", None)
                if bridge and hasattr(bridge, "_channels"):
                    bridge._channels["sendblue"] = sb
                else:
                    from openjarvis.server.channel_bridge import ChannelBridge
                    from openjarvis.server.session_store import SessionStore

                    session_store = SessionStore()
                    engine = getattr(app.state, "engine", None)
                    dr_agent = None
                    if engine:
                        from openjarvis.server.agent_manager_routes import (
                            _build_deep_research_tools,
                        )

                        tools = _build_deep_research_tools(engine=engine, model="")
                        if tools:
                            from openjarvis.agents.deep_research import (
                                DeepResearchAgent,
                            )

                            model_name = getattr(app.state, "model", "") or getattr(
                                engine, "_model", ""
                            )
                            dr_agent = DeepResearchAgent(
                                engine=engine,
                                model=model_name,
                                tools=tools,
                                bus=getattr(app.state, "bus", None),
                                capability_policy=getattr(
                                    app.state, "capability_policy", None
                                ),
                                rate_limiter=getattr(app.state, "rate_limiter", None),
                                agent_id=agent_id,
                            )

                    bus = getattr(app.state, "bus", None)
                    if bus is None:
                        from openjarvis.core.events import EventBus

                        bus = EventBus()

                    app.state.channel_bridge = ChannelBridge(
                        channels={"sendblue": sb},
                        session_store=session_store,
                        bus=bus,
                        agent_manager=mgr,
                        deep_research_agent=dr_agent,
                    )

                logger.info(
                    "Restored SendBlue channel binding: %s",
                    from_number,
                )
                return  # Only need one SendBlue binding
    except Exception as exc:
        logger.debug("SendBlue binding restore skipped: %s", exc)


# No-cache headers applied to static file responses
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


class _NoCacheStaticFiles(StaticFiles):
    """StaticFiles subclass that adds no-cache headers to every response."""

    async def __call__(self, scope, receive, send):
        async def _send_with_headers(message):
            if message["type"] == "http.response.start":
                extra = [(k.encode(), v.encode()) for k, v in _NO_CACHE_HEADERS.items()]
                # Remove etag and last-modified
                existing = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in (b"etag", b"last-modified")
                ]
                message = {**message, "headers": existing + extra}
            await send(message)

        await super().__call__(scope, receive, _send_with_headers)


def create_app(
    engine,
    model: str,
    *,
    agent=None,
    bus=None,
    engine_name: str = "",
    agent_name: str = "",
    channel_bridge=None,
    config=None,
    memory_backend=None,
    own_memory_backend: bool = False,
    memory_service=None,
    speech_backend=None,
    agent_manager=None,
    agent_scheduler=None,
    mcp_tools=None,
    mcp_clients=None,
    capability_policy=None,
    rate_limiter=None,
    audit_logger=None,
    api_key: str = "",
    webhook_config: dict | None = None,
    cors_origins: list[str] | None = None,
    goal_planner=None,
    goal_executor=None,
) -> FastAPI:
    """Create and configure the FastAPI application.

    Parameters
    ----------
    engine:
        The inference engine to use for completions.
    model:
        Default model name.
    agent:
        Optional agent instance for agent-mode completions.
    bus:
        Optional event bus for telemetry.
    channel_bridge:
        Optional channel bridge for multi-platform messaging.
    config:
        Optional JarvisConfig for other settings.
    """
    original_engine = engine
    security_enabled = config is not None and getattr(
        getattr(config, "security", None), "enabled", False
    )
    if security_enabled:
        if bus is None:
            from openjarvis.core.events import EventBus

            bus = EventBus(record_history=False)
        if any(
            primitive is None
            for primitive in (capability_policy, rate_limiter, audit_logger)
        ):
            # Programmatic factory callers must receive the same config-driven
            # enforcement as ``jarvis serve``. Explicitly injected primitives
            # remain authoritative; only missing pieces are derived.
            from openjarvis.security import setup_security

            derived_security = setup_security(config, engine, bus)
            engine = derived_security.engine
            if capability_policy is None:
                capability_policy = derived_security.capability_policy
            if rate_limiter is None:
                rate_limiter = derived_security.rate_limiter
            if audit_logger is None:
                audit_logger = derived_security.audit_logger

    # A pre-built tool-using agent is part of the factory's remote execution
    # surface too. Fill only missing executor fields so explicit per-agent
    # wiring remains authoritative.
    if agent is not None and getattr(agent, "_engine", None) is original_engine:
        agent._engine = engine
    from openjarvis.security.runtime import wire_agent_security

    wire_agent_security(
        agent,
        bus=bus,
        capability_policy=capability_policy,
        rate_limiter=rate_limiter,
        agent_id=(
            agent_name
            or getattr(agent, "_runtime_agent_id", "")
            or getattr(agent, "agent_id", "")
        ),
        overwrite=False,
        synchronize_runtime_cache=True,
    )

    app = FastAPI(
        title="OpenJarvis API",
        description="OpenAI-compatible API server for OpenJarvis",
        version="0.1.0",
    )
    # Recover supervisor state before registering/serving any execution route.
    # The store pauses in-flight tasks and never replays pending operations.
    from openjarvis.tasks.supervisor import get_supervisor_store

    app.state.supervisor_store = get_supervisor_store()

    from fastapi.middleware.cors import CORSMiddleware

    # Allow deployments to pin the exact browser origins via
    # OPENJARVIS_CORS_ORIGINS (comma-separated). On an exposed server this
    # should be set to your real frontend origin(s) only — never "*", which
    # combined with allow_credentials=True would let any website call the API
    # in the user's authenticated context.
    _env_origins = os.environ.get("OPENJARVIS_CORS_ORIGINS", "").strip()
    if cors_origins is not None:
        _origins = cors_origins
    elif _env_origins:
        _origins = [o.strip() for o in _env_origins.split(",") if o.strip()]
    else:
        _origins = [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
            # Tauri 2 production webview origins:
            #   macOS / Linux / iOS  -> tauri://localhost
            #   Windows / Android    -> http://tauri.localhost (default),
            #                           https://tauri.localhost when
            #                           windows.useHttpsScheme is enabled
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ]
    # Defense in depth: a literal "*" with credentials is unsafe. Refuse it.
    _origins = [o for o in _origins if o != "*"]
    # Store dependencies in app state
    app.state.cors_origins = list(_origins)
    app.state.engine = engine
    app.state.model = model
    app.state.agent = agent
    app.state.bus = bus
    app.state.engine_name = engine_name
    app.state.agent_name = agent_name or (
        getattr(agent, "agent_id", None) if agent else None
    )
    app.state.channel_bridge = channel_bridge
    app.state.config = config
    app.state._memory_backend_lock = threading.Lock()
    app.state.memory_backend = memory_backend
    app.state._owns_memory_backend = bool(own_memory_backend)
    app.state.memory_service = memory_service
    app.state.speech_backend = speech_backend
    app.state.agent_manager = agent_manager
    app.state.agent_scheduler = agent_scheduler
    # Security primitives for the managed-agent HTTP/SSE routes
    # (agent_manager_routes.py). Previously never passed here at all, so
    # every managed agent reached over the network ran with no RBAC gate,
    # no rate limiting, and no audit trail regardless of config.
    app.state.capability_policy = capability_policy
    app.state.rate_limiter = rate_limiter
    app.state.audit_logger = audit_logger
    app.state.mcp_tools = list(mcp_tools or [])
    app.state._mcp_discovery_lock = threading.Lock()
    app.state._mcp_clients_lock = threading.Lock()
    app.state._mcp_clients = list(mcp_clients or [])
    app.state._managed_worker_lock = threading.Lock()
    app.state._managed_workers: set[threading.Thread] = set()
    app.state._managed_runtime_stopping = False
    app.state.session_start = time.time()
    app.state.link_task_runner = None
    app.state.link_task_runner_unavailable_reason = "not_started"
    app.state.goal_planner = goal_planner
    app.state.goal_executor = goal_executor
    app.state.goal_store = None
    app.state.goal_engine = None
    app.state.goal_scheduler_task = None
    app.state.goal_approval_reaper_task = None
    app.state.goal_stop_event = None
    app.state.goal_runtime_unavailable_reason = "not_started"
    app.state.web_automation_scheduler = None
    app.state.web_automation_scheduler_store = None
    app.state.native_overlay_ipc = None
    app.state.native_overlay_manager = None

    @app.on_event("startup")
    async def _start_durable_link_task_runner() -> None:
        agent_for_link = getattr(app.state, "agent", None)
        engine_for_link = getattr(app.state, "engine", None)
        model_for_link = getattr(app.state, "model", "") or getattr(
            agent_for_link, "_model", ""
        )
        if agent_for_link is None:
            app.state.link_task_runner_unavailable_reason = "agent_not_configured"
            logger.warning("Durable Link runner unavailable: agent is not configured")
            return
        if engine_for_link is None:
            app.state.link_task_runner_unavailable_reason = "engine_not_configured"
            logger.warning("Durable Link runner unavailable: engine is not configured")
            return
        if not model_for_link:
            app.state.link_task_runner_unavailable_reason = "model_not_configured"
            logger.warning("Durable Link runner unavailable: model is not configured")
            return
        try:
            from openjarvis.server.routes import _engine_key_for_model

            if _engine_key_for_model(engine_for_link, model_for_link) != "codex_sdk":
                app.state.link_task_runner_unavailable_reason = "unsupported_engine"
                logger.warning(
                    "Durable Link runner unavailable: configured model engine is unsupported"
                )
                return
            health = getattr(engine_for_link, "health", None)
            if callable(health) and not health():
                engine_readiness = getattr(engine_for_link, "readiness", None)
                details = engine_readiness() if callable(engine_readiness) else {}
                app.state.link_task_runner_unavailable_reason = (
                    "codex_sdk_unavailable"
                    if details.get("sdk_package_present") is False
                    else "codex_cli_unavailable"
                    if details.get("cli_binary_present") is False
                    else "codex_auth_missing"
                    if details.get("credential_file_present") is False
                    else "engine_unhealthy"
                )
                logger.warning(
                    "Durable Link runner unavailable: Codex preflight failed reason=%s",
                    app.state.link_task_runner_unavailable_reason,
                )
                return
            from openjarvis.server.link_task_runner import LinkTaskExecutionRunner

            link_runner = LinkTaskExecutionRunner(
                app=app,
                store=app.state.supervisor_store,
                concurrency=int(os.environ.get("OPENJARVIS_LINK_TASK_WORKERS", "1")),
                min_available_memory_mib=int(os.environ.get("OPENJARVIS_LINK_MIN_AVAILABLE_MEMORY_MIB", "2048")),
                execution_timeout=float(os.environ.get("OPENJARVIS_LINK_TASK_TIMEOUT_SECONDS", "900")),
            )
            app.state.link_task_runner = link_runner
            await link_runner.start()
            app.state.link_task_runner_unavailable_reason = None
        except (TypeError, ValueError):
            app.state.link_task_runner_unavailable_reason = "runner_start_failed"
            logger.exception("Durable Link task runner configuration is invalid")
        except Exception:
            app.state.link_task_runner_unavailable_reason = "runner_start_failed"
            logger.exception("Durable Link task runner failed during startup")

    @app.on_event("shutdown")
    async def _stop_durable_link_task_runner() -> None:
        # Goal monitor steps may be polling this durable queue. Stop the goal
        # scheduler before its child Link runner is torn down.
        from openjarvis.server.goal_routes import shutdown_goal_runtime
        from openjarvis.server.revenue_routes import shutdown_revenue_runtime

        await shutdown_revenue_runtime(app)
        await shutdown_goal_runtime(app)
        web_scheduler = getattr(app.state, "web_automation_scheduler", None)
        if web_scheduler is not None:
            await asyncio.to_thread(web_scheduler.close)
        link_runner = getattr(app.state, "link_task_runner", None)
        if link_runner is not None:
            await link_runner.stop()
            app.state.link_task_runner = None
            app.state.link_task_runner_unavailable_reason = "runner_stopped"

    @app.on_event("startup")
    async def _start_native_overlay_ipc() -> None:
        """Start the owner-scoped same-user event socket on macOS only."""
        if sys.platform != "darwin":
            return
        context = getattr(app.state, "thozha_web_auth", None)
        auth_config = getattr(context, "config", None)
        store = getattr(app.state, "supervisor_store", None)
        if auth_config is None or store is None:
            app.state.native_overlay_ipc_reason = "web_owner_auth_unavailable"
            return
        try:
            from types import SimpleNamespace

            from openjarvis.core.paths import get_config_dir
            from openjarvis.server.overlay_ipc import (
                NativeOverlayProcessManager,
                OverlayIPCServer,
            )
            from openjarvis.server.thozha_web_supervisor import (
                _require_web_task_owner,
                resolve_web_device_ids,
            )

            owner_principal = SimpleNamespace(user_id=auth_config.owner_id)

            def authorize_task(task_id: str) -> bool:
                allowed = resolve_web_device_ids(owner_principal, store)
                _require_web_task_owner(store, task_id, allowed)
                return True

            socket_path = get_config_dir() / "native-overlay" / "events.sock"
            cursor_dir = socket_path.parent / "cursors"
            cursor_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            cursor_info = cursor_dir.lstat()
            if cursor_info.st_uid != os.getuid() or not stat.S_ISDIR(cursor_info.st_mode):
                raise PermissionError("overlay cursor directory is not owned by this user")
            os.chmod(cursor_dir, 0o700)
            os.environ["THOZHA_OVERLAY_IPC_PATH"] = str(socket_path)
            os.environ["THOZHA_OVERLAY_CURSOR_DIR"] = str(cursor_dir)
            os.environ["THOZHA_OVERLAY_GUIDANCE_ONLY"] = "1"
            bridge = OverlayIPCServer(
                socket_path=socket_path,
                supervisor_store=store,
                authorize_task=authorize_task,
            )
            await bridge.start()
            app.state.native_overlay_ipc = bridge
            helper = (
                pathlib.Path(__file__).resolve().parents[1]
                / "mac_control_vendor"
                / "opencomputer"
                / "build"
                / "opencomputer-native"
            )
            allowed_apps = {
                item.strip()
                for item in os.environ.get(
                    "THOZHA_MAC_CONTROL_ALLOWED_APPS", ""
                ).split(",")
                if item.strip()
                and re.fullmatch(r"[A-Za-z0-9._-]{3,255}", item.strip())
            }
            manager = NativeOverlayProcessManager(
                supervisor_store=store,
                authorize_task=authorize_task,
                helper_path=helper,
                socket_path=socket_path,
                cursor_directory=cursor_dir,
                allowed_apps=allowed_apps,
                max_helpers=4,
            )
            await manager.start()
            app.state.native_overlay_manager = manager
            app.state.native_overlay_ipc_reason = None
        except Exception as exc:
            app.state.native_overlay_ipc_reason = "startup_failed"
            logger.warning(
                "Native overlay IPC disabled error_type=%s", type(exc).__name__
            )

    @app.on_event("shutdown")
    async def _stop_native_overlay_ipc() -> None:
        manager = getattr(app.state, "native_overlay_manager", None)
        if manager is not None:
            await manager.close()
            app.state.native_overlay_manager = None
        bridge = getattr(app.state, "native_overlay_ipc", None)
        if bridge is not None:
            await bridge.close()
            app.state.native_overlay_ipc = None

    # Exposed so WebSocket handlers can authenticate the handshake (the HTTP
    # AuthMiddleware never sees WS upgrade requests). Empty = auth disabled.
    app.state.api_key = api_key

    @app.on_event("shutdown")
    async def _shutdown_managed_runtime() -> None:
        # Quiesce every producer before touching the shared MCP pool. Route
        # workers are registered under this lock, so none can slip in after
        # the snapshot. The scheduler has a two-phase stop because closing an
        # MCP transport may be what releases an in-flight tick.
        with app.state._managed_worker_lock:
            app.state._managed_runtime_stopping = True
            managed_workers = list(app.state._managed_workers)

        # Stop external listener threads before draining ticks or closing the
        # shared MCP pool. Channel callbacks are wired to that same pool by
        # ``serve`` and otherwise could race teardown or survive app restart.
        channel_bridge = getattr(app.state, "channel_bridge", None)
        disconnect_channels = getattr(channel_bridge, "disconnect", None)
        if callable(disconnect_channels):
            try:
                disconnect_channels()
            except Exception:
                logger.debug("Channel bridge shutdown failed", exc_info=True)

        def _join_workers(timeout: float) -> None:
            deadline = time.monotonic() + timeout
            for thread in managed_workers:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                thread.join(timeout=remaining)

        scheduler = getattr(app.state, "agent_scheduler", None)
        scheduler_wait = None
        scheduler_drained = True
        if scheduler is not None:
            try:
                request_stop = getattr(scheduler, "request_stop", None)
                wait_stopped = getattr(scheduler, "wait_stopped", None)
                if callable(request_stop) and callable(wait_stopped):
                    request_stop()
                    scheduler_wait = wait_stopped
                    scheduler_drained = bool(
                        wait_stopped(timeout=_MANAGED_SHUTDOWN_GRACE_SECONDS)
                    )
                else:
                    scheduler.stop()
                    scheduler_drained = not bool(
                        getattr(scheduler, "is_running", False)
                    )
            except Exception:
                scheduler_drained = False
                logger.debug("Agent scheduler shutdown failed", exc_info=True)

        # Give normal work a brief chance to finish before cancellation.
        _join_workers(timeout=_MANAGED_SHUTDOWN_GRACE_SECONDS)
        with app.state._mcp_clients_lock:
            mcp_clients_to_close = list(app.state._mcp_clients)
        for client in mcp_clients_to_close:
            try:
                client.close()
            except Exception:
                logger.debug("MCP client shutdown failed", exc_info=True)

        # Transport closure interrupts blocked MCP reads. Drain the workers a
        # second time so shutdown does not return while they still own runtime
        # state. Any stragglers can no longer issue transport requests because
        # MCPClient marks itself closed before closing its transport.
        if scheduler_wait is not None:
            try:
                scheduler_drained = bool(
                    scheduler_wait(timeout=_MANAGED_SHUTDOWN_DRAIN_SECONDS)
                )
            except Exception:
                scheduler_drained = False
                logger.debug("Agent scheduler drain failed", exc_info=True)
        _join_workers(timeout=_MANAGED_SHUTDOWN_DRAIN_SECONDS)
        alive = [thread.name for thread in managed_workers if thread.is_alive()]
        if alive:
            logger.warning("Managed workers did not stop during shutdown: %s", alive)

        # A backend created by ``serve`` or lazily by a managed route belongs
        # to this app process. Close it only after every tracked consumer has
        # been drained; injected/borrowed backends remain the caller's concern.
        owned_memory_backend = None
        runtime_drained = scheduler_drained and not alive
        if runtime_drained:
            with app.state._memory_backend_lock:
                if app.state._owns_memory_backend:
                    owned_memory_backend = app.state.memory_backend
                    app.state.memory_backend = None
                    app.state._owns_memory_backend = False
        else:
            # A live worker may itself hold _memory_backend_lock while opening
            # the backend. Respect the bounded shutdown deadline: do not wait
            # on that lock or mutate ownership until every consumer is gone.
            logger.warning(
                "Skipping memory backend cleanup because managed runtime "
                "consumers did not stop"
            )
        close_memory = getattr(owned_memory_backend, "close", None)
        if callable(close_memory):
            try:
                close_memory()
            except Exception:
                logger.debug("Memory backend shutdown failed", exc_info=True)

    # Wire up trace store if traces are enabled.
    #
    # We deliberately do NOT subscribe the trace store to the bus. The chat
    # endpoints persist through a TraceCollector that calls store.save()
    # directly (mirroring system/orchestrator.py), and the collector ALSO
    # publishes TRACE_COMPLETE. A store subscribed to that same bus would
    # therefore save every agent trace twice — the second INSERT hitting the
    # UNIQUE constraint on trace_id (a 500 on every completion). Keeping the
    # collector the single writer is what makes the dual code path safe; only
    # the telemetry store is bus-subscribed (see system/builder.py).
    app.state.trace_store = None
    try:
        from openjarvis.core.config import load_config
        from openjarvis.traces.store import TraceStore

        cfg = config if config is not None else load_config()
        if cfg.traces.enabled:
            app.state.trace_store = TraceStore(db_path=cfg.traces.db_path)
    except Exception:
        pass  # traces are optional; don't block server startup

    # Wire up external analytics if enabled (PostHog) — never block startup.
    # Note: we do NOT fire app_opened here. The frontend owns that event
    # because "server started" (this code path) is not the same as "user
    # opened the app" — the server can run headless via cron, daemons,
    # or test suites.
    app.state.analytics_client = None
    app.state.analytics_bridge = None
    try:
        from openjarvis.core.config import load_config

        _cfg = config if config is not None else load_config()
        configure_analytics(app, _cfg)
    except Exception as _exc:
        logger.debug("Analytics init skipped: %s", _exc)

    @app.on_event("shutdown")
    async def _shutdown_analytics() -> None:
        stop_analytics(app)

    # Stop the background memory service cleanly when the server shuts down.
    if memory_service is not None:

        @app.on_event("shutdown")
        async def _shutdown_memory_service() -> None:
            svc = getattr(app.state, "memory_service", None)
            if svc is not None:
                try:
                    svc.stop()
                except Exception:
                    pass

    app.include_router(router)
    app.include_router(dashboard_router)
    app.include_router(comparison_router)
    app.include_router(create_connectors_router())
    app.include_router(create_digest_router())
    app.include_router(upload_router)
    app.include_router(research_router)
    app.include_router(analytics_router)
    from openjarvis.server.supervisor_routes import router as supervisor_router

    app.include_router(supervisor_router)
    from openjarvis.server.goal_routes import configure_goal_runtime
    from openjarvis.server.goal_routes import router as goal_router

    app.include_router(goal_router)
    configure_goal_runtime(app)
    from openjarvis.server.revenue_routes import configure_revenue_runtime, create_revenue_router

    app.include_router(create_revenue_router())
    configure_revenue_runtime(app)

    # Browser APIs use their own password/session identity. They never accept
    # paired Android bearer tokens. Login/session routes are always mounted
    # but return 503 when browser auth is not explicitly configured; the
    # conversation API (and its durable database) is only mounted when the
    # complete browser-auth configuration is valid.
    from openjarvis.server.thozha_web_auth import (
        install_web_auth,
        require_web_session,
    )

    web_auth_context = install_web_auth(app)
    if web_auth_context.store is not None:
        app.router.add_event_handler("shutdown", web_auth_context.store.close)
    if web_auth_context.config is not None:
        from openjarvis.server.thozha_web_memory import (
            WebMemoryStore,
            create_web_memory_router,
        )

        memory_path = os.environ.get("THOZHA_WEB_MEMORY_DB")
        web_memory_store = (
            WebMemoryStore(memory_path) if memory_path else WebMemoryStore()
        )
        from openjarvis.server.thozha_web_conversations import (
            ConversationStore,
            create_web_conversations_router,
        )

        conversation_path = os.environ.get("THOZHA_WEB_CONVERSATION_DB")
        conversation_store = (
            ConversationStore(pathlib.Path(conversation_path).expanduser())
            if conversation_path
            else None
        )
        web_conversations_router = create_web_conversations_router(
            require_web_session,
            store=conversation_store,
            memory_store=web_memory_store,
        )
        app.include_router(web_conversations_router)
        app.router.add_event_handler(
            "shutdown", web_conversations_router.conversation_store.close
        )
        web_memory_router = create_web_memory_router(
            require_web_session, store=web_memory_store
        )
        app.include_router(web_memory_router)
        app.router.add_event_handler("shutdown", web_memory_store.close)

        from openjarvis.server.thozha_web_supervisor import (
            create_web_supervisor_router,
            is_web_device_active,
            is_web_device_mapped,
            resolve_web_device_ids,
        )

        app.include_router(create_web_supervisor_router(require_web_session))
        app.include_router(create_revenue_router(require_web_session))
        from openjarvis.server.thozha_web_devices import create_web_devices_router

        app.include_router(
            create_web_devices_router(
                require_web_session,
                resolve_web_device_ids,
                is_web_device_active,
                is_web_device_mapped,
            )
        )
        from openjarvis.server.thozha_web_speech import create_web_speech_router

        app.include_router(create_web_speech_router(require_web_session))

        # Web automations are opt-in and use a dedicated, owner-only store.
        # They never share the generic scheduler database, and the scheduler
        # is not started unless the durable Link runner is healthy.
        if os.environ.get("THOZHA_WEB_AUTOMATION_ENABLED", "") == "1":
            from openjarvis.core.paths import get_config_dir
            from openjarvis.scheduler.scheduler import (
                TaskScheduler,
                make_web_supervisor_dispatcher,
            )
            from openjarvis.scheduler.store import SchedulerStore
            from openjarvis.server.thozha_automation_routes import (
                create_automation_router,
            )

            automation_db = os.environ.get("THOZHA_WEB_AUTOMATION_DB")
            if automation_db:
                scheduler_store = SchedulerStore(automation_db)
            else:
                scheduler_store = SchedulerStore(
                    get_config_dir() / "thozha_web_automations.db"
                )
            try:
                poll_interval = int(
                    os.environ.get("THOZHA_WEB_AUTOMATION_POLL_SECONDS", "5")
                )
                if not 1 <= poll_interval <= 120:
                    raise ValueError("poll interval must be 1..120 seconds")
            except ValueError as exc:
                logger.warning(
                    "Invalid Web automation poll interval; using safe default: %s",
                    type(exc).__name__,
                )
                poll_interval = 5
            web_scheduler = TaskScheduler(
                scheduler_store, system=None, poll_interval=poll_interval
            )
            app.state.web_automation_scheduler = web_scheduler
            app.state.web_automation_scheduler_store = scheduler_store

            def web_device_ids(principal):
                return resolve_web_device_ids(principal, app.state.supervisor_store)

            def web_device_active(owner_id, device_id):
                return is_web_device_active(
                    owner_id, device_id, app.state.supervisor_store
                )

            def web_link_runner_ready():
                runner = getattr(app.state, "link_task_runner", None)
                return bool(getattr(runner, "is_running", False))

            def web_automation_action(principal, action):
                scheduler = app.state.web_automation_scheduler
                if scheduler is None:
                    raise NotImplementedError("Web automation scheduler is unavailable")
                owner_id = (
                    principal.get("user_id")
                    if isinstance(principal, dict)
                    else getattr(principal, "user_id", None)
                )
                if not isinstance(owner_id, str) or not owner_id:
                    raise PermissionError("Web owner identity is unavailable")
                operation = action.get("operation")
                if operation == "create":
                    automation = action.get("automation") or {}
                    metadata = automation.get("metadata") or {}
                    device_id = metadata.get("thozha_web_device_id")
                    if (
                        metadata.get("thozha_web_owner_id") != owner_id
                        or not isinstance(device_id, str)
                        or device_id not in web_device_ids(principal)
                        or not web_device_active(owner_id, device_id)
                    ):
                        raise PermissionError("Web automation device is not authorized")
                    task, created = scheduler.create_web_task(
                        automation.get("prompt", ""),
                        automation.get("schedule_type", ""),
                        automation.get("schedule_value", ""),
                        owner_id=owner_id,
                        device_id=device_id,
                        idempotency_key=action.get("idempotency_key", ""),
                        timezone_name=automation.get("timezone"),
                    )
                    return {
                        "task_id": task.id,
                        "created": created,
                        "status": task.status,
                    }

                automation_id = action.get("automation_id")
                if not isinstance(automation_id, str):
                    raise ValueError("automation ID is required")
                task_record = scheduler.get_task(automation_id)
                if task_record is None:
                    raise KeyError("automation not found")
                metadata = task_record.get("metadata") or {}
                device_id = metadata.get("thozha_web_device_id")
                if (
                    metadata.get("thozha_web_owner_id") != owner_id
                    or not isinstance(device_id, str)
                    or not web_device_active(owner_id, device_id)
                ):
                    raise PermissionError("Web automation device is not authorized")

                if operation == "update":
                    changes = dict(action.get("changes") or {})
                    if "timezone" in changes:
                        changes["timezone_name"] = changes.pop("timezone")
                    task = scheduler.update_task(automation_id, **changes)
                    return {"task_id": task.id, "status": task.status}
                if operation in {"enable", "resume"}:
                    scheduler.resume_task(automation_id)
                    return {"task_id": automation_id, "status": "active"}
                if operation in {"disable", "pause"}:
                    scheduler.pause_task(automation_id)
                    return {"task_id": automation_id, "status": "paused"}
                if operation == "delete":
                    scheduler.delete_task(automation_id)
                    return {"task_id": automation_id, "status": "cancelled"}
                if operation == "manual_trigger":
                    result = scheduler.run_task_once(
                        automation_id,
                        idempotency_key=action.get("idempotency_key", ""),
                    )
                    return {
                        "task_id": automation_id,
                        "supervisor_task_id": result.get("supervisor_task_id"),
                        "state": result.get("state"),
                        "status": result.get("state"),
                    }
                raise NotImplementedError("Web automation operation is unavailable")

            app.include_router(
                create_automation_router(
                    require_web_session=require_web_session,
                    scheduler_provider=lambda request: getattr(
                        request.app.state, "web_automation_scheduler", None
                    ),
                    supervised_action=web_automation_action,
                    resolve_web_device_ids=web_device_ids,
                    is_web_device_active=web_device_active,
                    supervisor_store_provider=lambda request: (
                        request.app.state.supervisor_store
                    ),
                )
            )

            async def start_web_automation_scheduler() -> None:
                if not web_link_runner_ready():
                    logger.warning(
                        "Web automation scheduler remains unavailable: durable Link runner is not active"
                    )
                    return
                dispatcher = make_web_supervisor_dispatcher(
                    app.state.supervisor_store,
                    is_web_device_active=web_device_active,
                    is_link_runner_ready=web_link_runner_ready,
                )
                web_scheduler.configure_web_supervisor_dispatcher(dispatcher)
                web_scheduler.start()

            app.router.add_event_handler("startup", start_web_automation_scheduler)
    elif any(
        os.environ.get(name)
        for name in (
            "THOZHA_WEB_OWNER_ID",
            "THOZHA_WEB_PASSWORD_HASH",
            "THOZHA_WEB_ORIGIN",
        )
    ):
        logger.warning(
            "Thozha Web conversation API disabled: browser authentication "
            "configuration is incomplete or invalid"
        )

    include_all_routes(app)

    # Restore SendBlue channel bindings from database on startup
    _restore_sendblue_bindings(app)

    # Add security headers middleware
    try:
        from openjarvis.server.middleware import create_security_middleware

        middleware_cls = create_security_middleware()
        if middleware_cls is not None:
            app.add_middleware(middleware_cls)
    except Exception as exc:
        logger.debug("Security middleware init skipped: %s", exc)

    # API key authentication middleware
    if api_key:
        try:
            from openjarvis.server.auth_middleware import AuthMiddleware

            app.add_middleware(AuthMiddleware, api_key=api_key)
        except Exception as exc:
            logger.debug("Auth middleware init skipped: %s", exc)

    # Register CORS last so it is the outermost middleware. In addition to
    # handling preflights, this ensures browser clients can read 401 responses
    # produced directly by AuthMiddleware instead of seeing an opaque CORS
    # network error.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Mount webhook routes (always — SendBlue may be configured dynamically)
    if webhook_config:
        try:
            from openjarvis.server.webhook_routes import (
                create_webhook_router,
            )

            webhook_router = create_webhook_router(
                bridge=channel_bridge,
                twilio_auth_token=webhook_config.get("twilio_auth_token", ""),
                bluebubbles_password=webhook_config.get("bluebubbles_password", ""),
                whatsapp_verify_token=webhook_config.get("whatsapp_verify_token", ""),
                whatsapp_app_secret=webhook_config.get("whatsapp_app_secret", ""),
            )
            app.include_router(webhook_router)
        except Exception as exc:
            logger.debug("Webhook routes init skipped: %s", exc)

    # Serve static frontend assets if the static/ directory exists
    static_dir = pathlib.Path(__file__).parent / "static"
    if static_dir.is_dir():
        assets_dir = static_dir / "assets"
        if assets_dir.is_dir():
            app.mount(
                "/assets",
                _NoCacheStaticFiles(directory=assets_dir),
                name="static-assets",
            )

        @app.get("/{full_path:path}")
        async def spa_catch_all(full_path: str):
            """Serve static files directly, fall back to index.html for SPA routes."""
            if full_path == "v1" or full_path.startswith("v1/"):
                raise HTTPException(status_code=404, detail="API route not found")
            if full_path:
                candidate = (static_dir / full_path).resolve()
                # Path traversal prevention
                resolved_root = static_dir.resolve()
                if candidate.is_relative_to(resolved_root) and candidate.is_file():
                    return FileResponse(candidate, headers=_NO_CACHE_HEADERS)
            return FileResponse(
                static_dir / "index.html",
                headers=_NO_CACHE_HEADERS,
            )

    return app


__all__ = ["create_app"]
