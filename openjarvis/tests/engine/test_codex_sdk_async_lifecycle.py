"""Offline lifecycle regressions using the installed SDK's real async entry.

Only process creation, its I/O and initialization replies are inert fixtures.
These tests do not authenticate, execute a model or establish runtime acceptance.
"""

import asyncio
import io
import json
import threading
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace

import pytest

from openjarvis.core.types import Message, Role
from openjarvis.engine import codex_sdk
from openjarvis.engine._base import EngineConnectionError

sdk = pytest.importorskip("openai_codex")
from openai_codex import client as sdk_client  # noqa: E402
from openai_codex.errors import TransportClosedError  # noqa: E402
from openai_codex.models import InitializeResponse  # noqa: E402

SECRET = "private-native-error-sentinel"


class ProcessHandle:
    """A portable owned handle; accessing a numeric PID is forbidden."""

    def __init__(self):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.returncode = None
        self.ended = threading.Event()
        self.exit_on_terminate = True
        self.kill_error = False
        self.terminations = 0
        self.kills = 0
        self.waits = []

    @property
    def pid(self):
        raise AssertionError("Cleanup must use the owned handle, not a PID")

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminations += 1
        if self.exit_on_terminate:
            self.returncode = -15
            self.ended.set()

    def kill(self):
        self.kills += 1
        if self.kill_error:
            raise OSError(13, SECRET)
        self.returncode = -9
        self.ended.set()

    def wait(self, timeout):
        self.waits.append(timeout)
        if self.returncode is None:
            raise codex_sdk.subprocess.TimeoutExpired("inert-process", timeout)
        return self.returncode


@pytest.fixture
def transport(monkeypatch, tmp_path):
    before = set(codex_sdk._ACTIVE_ASYNC_CODEX_LIFECYCLES)
    handle = ProcessHandle()
    state = SimpleNamespace(
        process=handle, spawn_entered=threading.Event(),
        release_spawn=threading.Event(), initialize_entered=threading.Event(),
        initialize_finished=threading.Event(), close_entered=asyncio.Event(),
        wait_for_close=False, spawns=0, initializations=0, body_entries=0,
    )
    state.release_spawn.set()

    def popen(*args, **kwargs):
        state.spawns += 1
        state.spawn_entered.set()
        assert state.release_spawn.wait(3), "test did not release process publication"
        return handle

    def initialize(self):
        state.initializations += 1
        state.initialize_entered.set()
        try:
            if state.wait_for_close:
                assert handle.ended.wait(3), "cleanup did not end initialization"
                raise TransportClosedError(SECRET)
            return InitializeResponse(userAgent="offline-fixture/0.169.0")
        finally:
            state.initialize_finished.set()

    original_close = sdk.AsyncCodex.close

    async def close(self):
        state.close_entered.set()
        await original_close(self)

    monkeypatch.setattr(sdk_client.subprocess, "Popen", popen)
    monkeypatch.setattr(
        sdk_client, "_resolve_codex_bin", lambda config: Path("offline-only")
    )
    monkeypatch.setattr(sdk_client.CodexClient, "initialize", initialize)
    monkeypatch.setattr(
        sdk_client.CodexClient, "_start_stderr_drain_thread", lambda self: None
    )
    monkeypatch.setattr(
        sdk_client.CodexClient, "_start_reader_thread", lambda self: None
    )
    monkeypatch.setattr(sdk.AsyncCodex, "close", close)
    monkeypatch.setattr(codex_sdk, "CODEX_HOME", tmp_path / "codex")
    monkeypatch.setattr(codex_sdk, "_config_overrides", lambda *a, **k: ())
    monkeypatch.setattr(
        codex_sdk, "_working_directory_for_current_task", lambda: str(tmp_path)
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("PID signalling, shell and process discovery forbidden")

    for name in ("kill", "killpg"):
        if hasattr(codex_sdk.os, name):
            monkeypatch.setattr(codex_sdk.os, name, forbidden)
    monkeypatch.setattr(codex_sdk.subprocess, "run", forbidden)
    monkeypatch.setattr(codex_sdk.subprocess, "check_output", forbidden)
    yield state
    state.release_spawn.set()
    assert not codex_sdk._ASYNC_CODEX_CLEANUP_TASKS
    assert codex_sdk._ACTIVE_ASYNC_CODEX_LIFECYCLES == before


def client_and_diagnostics():
    client = sdk.AsyncCodex(
        config=sdk.CodexConfig(launch_args_override=("offline-only",))
    )
    codex_sdk._bind_async_read_only_approval_handler(client)
    return client, {"stream_id": "offline-test", "stage": "initialize"}


async def signal(event):
    assert await asyncio.to_thread(event.wait, 2), "test barrier was not reached"


async def enter_then_wait(client, diagnostics, state):
    async with codex_sdk._managed_async_codex(client, diagnostics):
        state.body_entries += 1
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_terminal_close_prevents_a_queued_start(transport):
    client, _ = client_and_diagnostics()
    lifecycle = codex_sdk._AsyncCodexLifecycle(client)
    lifecycle.request_stop()
    with pytest.raises(TransportClosedError):
        await client.__aenter__()
    assert transport.spawns == transport.initializations == 0
    assert client._initialized is False
    await client.close()


@pytest.mark.asyncio
async def test_cancel_during_popen_reaps_late_process_before_initialization(transport):
    client, diagnostics = client_and_diagnostics()
    transport.release_spawn.clear()
    task = asyncio.create_task(enter_then_wait(client, diagnostics, transport))
    await signal(transport.spawn_entered)
    assert client._client._sync._proc is None
    task.cancel()
    await asyncio.wait_for(transport.close_entered.wait(), 1)
    transport.release_spawn.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    assert transport.spawns == 1
    assert transport.initializations == transport.body_entries == 0
    assert transport.process.poll() is not None and transport.process.waits
    assert client._client._sync._proc is None
    assert client._initialized is False
    assert diagnostics["cleanup"]["status"] == "completed"


@pytest.mark.asyncio
async def test_cancel_during_real_async_initialization_closes_transport(transport):
    client, diagnostics = client_and_diagnostics()
    transport.wait_for_close = True
    task = asyncio.create_task(enter_then_wait(client, diagnostics, transport))
    await signal(transport.initialize_entered)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    await signal(transport.initialize_finished)
    assert transport.body_entries == 0
    assert transport.process.poll() is not None
    assert client._init is None and client._initialized is False


@pytest.mark.asyncio
async def test_repeated_cancel_keeps_one_independent_cleanup_owner(transport):
    client, diagnostics = client_and_diagnostics()
    transport.release_spawn.clear()
    task = asyncio.create_task(enter_then_wait(client, diagnostics, transport))
    await signal(transport.spawn_entered)
    task.cancel()
    await asyncio.wait_for(transport.close_entered.wait(), 1)
    assert len(codex_sdk._ASYNC_CODEX_CLEANUP_TASKS) == 1
    cleanup = next(iter(codex_sdk._ASYNC_CODEX_CLEANUP_TASKS))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    assert not cleanup.done()
    assert diagnostics["cleanup"]["status"] == "continuing_after_cancellation"
    assert len(codex_sdk._ACTIVE_ASYNC_CODEX_LIFECYCLES) == 1
    transport.release_spawn.set()
    await asyncio.wait_for(asyncio.shield(cleanup), 1)
    assert diagnostics["cleanup"]["status"] == "completed"
    assert transport.initializations == 0


@pytest.mark.asyncio
async def test_cleanup_deadline_is_unconfirmed_until_late_worker_reaps(
    monkeypatch, transport,
):
    monkeypatch.setattr(codex_sdk, "_ASYNC_CODEX_CLEANUP_SECONDS", 0.02)
    client, diagnostics = client_and_diagnostics()
    transport.release_spawn.clear()
    task = asyncio.create_task(enter_then_wait(client, diagnostics, transport))
    await signal(transport.spawn_entered)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    assert diagnostics["cleanup"] == {"status": "unconfirmed", "reason": "deadline"}
    cleanup = next(iter(codex_sdk._ASYNC_CODEX_CLEANUP_TASKS))
    assert not cleanup.done()
    assert len(codex_sdk._ACTIVE_ASYNC_CODEX_LIFECYCLES) == 1
    transport.release_spawn.set()
    await asyncio.wait_for(asyncio.shield(cleanup), 1)
    assert diagnostics["cleanup"]["status"] == "completed"
    assert transport.initializations == transport.body_entries == 0


@pytest.mark.asyncio
async def test_normal_entry_preserves_approval_binding_and_closes_once(transport):
    client, diagnostics = client_and_diagnostics()
    async with codex_sdk._managed_async_codex(client, diagnostics):
        assert client._initialized is True
        assert client._client._sync._handle_server_request({
            "method": "item/commandExecution/requestApproval",
            "params": {"command": SECRET},
        }) == {"decision": "decline"}
    assert transport.spawns == transport.initializations == 1
    assert transport.process.terminations == 1
    assert client._initialized is False
    assert diagnostics["cleanup"] == {"status": "completed"}


@pytest.mark.asyncio
async def test_sdk_close_error_after_proc_clear_still_reaps_owned_handle(
    transport, caplog,
):
    class BrokenInput(io.StringIO):
        def close(self):
            raise OSError(13, SECRET)

    transport.process.stdin = BrokenInput()
    client, diagnostics = client_and_diagnostics()
    with pytest.raises(EngineConnectionError, match="cleanup is not confirmed"):
        async with codex_sdk._managed_async_codex(client, diagnostics):
            pass
    assert client._client._sync._proc is None
    assert transport.process.poll() is not None and transport.process.waits
    assert diagnostics["cleanup"]["status"] == "unconfirmed"
    assert SECRET not in json.dumps(diagnostics)
    assert SECRET not in caplog.text


@pytest.mark.asyncio
async def test_terminate_timeout_kills_and_waits_on_same_portable_handle(transport):
    transport.process.exit_on_terminate = False
    client, diagnostics = client_and_diagnostics()
    async with codex_sdk._managed_async_codex(client, diagnostics):
        pass
    assert transport.process.kills == 1
    assert transport.process.waits == [2, 2]
    assert transport.process.poll() == -9
    assert diagnostics["cleanup"]["status"] == "completed"


@pytest.mark.asyncio
async def test_failed_kill_retains_handle_and_never_claims_cleanup(transport):
    transport.process.exit_on_terminate = False
    transport.process.kill_error = True
    client, diagnostics = client_and_diagnostics()
    try:
        with pytest.raises(EngineConnectionError, match="cleanup is not confirmed"):
            async with codex_sdk._managed_async_codex(client, diagnostics):
                pass
        assert client._client._sync._proc is None
        assert diagnostics["cleanup"]["status"] == "unconfirmed"
        assert len(codex_sdk._ACTIVE_ASYNC_CODEX_LIFECYCLES) == 1
        owner = next(iter(codex_sdk._ACTIVE_ASYNC_CODEX_LIFECYCLES))
        assert owner._owned_process is transport.process
        assert transport.process.poll() is None
        assert SECRET not in json.dumps(diagnostics)
    finally:
        transport.process.kill_error = False
        await client.close()
    assert transport.process.poll() == -9


@pytest.mark.asyncio
async def test_original_failure_survives_sdk_close_timeout(monkeypatch, transport):
    client, diagnostics = client_and_diagnostics()
    original_close = client._client._sync.close

    def close_then_fail():
        original_close()
        raise TimeoutError(SECRET)

    monkeypatch.setattr(client._client._sync, "close", close_then_fail)
    failure = TransportClosedError(SECRET)
    with pytest.raises(TransportClosedError) as caught:
        async with codex_sdk._managed_async_codex(client, diagnostics):
            raise failure
    assert caught.value is failure
    assert diagnostics["cleanup"]["status"] == "unconfirmed"
    assert diagnostics["cleanup"]["chain"] == [{"type": "TimeoutError"}]
    assert "reason" not in diagnostics["cleanup"]
    assert transport.process.poll() is not None
    assert SECRET not in json.dumps(diagnostics)


@pytest.mark.asyncio
async def test_cancellation_at_cleanup_completion_preserves_final_status(
    monkeypatch, transport,
):
    client, diagnostics = client_and_diagnostics()
    original_close = client.close
    parent = asyncio.current_task()

    async def close_then_cancel_parent():
        await original_close()
        parent.cancel()

    monkeypatch.setattr(client, "close", close_then_cancel_parent)
    with pytest.raises(asyncio.CancelledError):
        async with codex_sdk._managed_async_codex(client, diagnostics):
            pass
    assert diagnostics["cleanup"] == {"status": "completed"}
    assert transport.process.poll() is not None


@pytest.mark.asyncio
async def test_web_consumer_cancellation_reaches_initialization_owner(transport):
    from openjarvis.server.thozha_web_conversations import _cancellable_chunks

    transport.release_spawn.clear()
    cancelled = threading.Event()
    engine = codex_sdk.CodexSDKEngine()

    async def consume():
        async with aclosing(engine.stream(
            [Message(Role.USER, SECRET)], tools=[], web_chat=True,
        )) as chunks:
            return [
                chunk async for chunk in _cancellable_chunks(chunks, cancelled.is_set)
            ]

    task = asyncio.create_task(consume())
    await signal(transport.spawn_entered)
    cancelled.set()
    await asyncio.wait_for(transport.close_entered.wait(), 1)
    transport.release_spawn.set()
    assert await asyncio.wait_for(task, 1) == []
    assert transport.spawns == 1
    assert transport.initializations == 0
    assert transport.process.poll() is not None
