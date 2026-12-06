"""Offline regressions for the real SDK wrapper and content-free failures.

These tests never execute a model and are not runtime acceptance evidence.
"""

import asyncio
import io
import json
import logging
from contextlib import aclosing
from types import SimpleNamespace

import pytest

from openjarvis.core.types import Message, Role
from openjarvis.engine import codex_sdk
from openjarvis.engine._base import EngineConnectionError

sdk = pytest.importorskip("openai_codex")
from openai_codex import errors  # noqa: E402
from openai_codex.generated import v2_all as wire  # noqa: E402

SECRET = "private-prompt-image-and-credential-sentinel"


@pytest.fixture(autouse=True)
def no_native_process(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("Offline test attempted native process startup")

    monkeypatch.setattr(codex_sdk.subprocess, "Popen", forbidden)
    monkeypatch.setattr(codex_sdk, "CODEX_HOME", tmp_path / "codex-home")
    monkeypatch.setattr(codex_sdk, "_config_overrides", lambda *a, **k: ())
    monkeypatch.setattr(
        codex_sdk, "_working_directory_for_current_task", lambda: str(tmp_path)
    )


def test_actual_async_transport_declines_approvals_before_process_start():
    client = sdk.AsyncCodex()
    transport = client._client._sync
    codex_sdk._bind_async_read_only_approval_handler(client)
    for method in (
        "item/commandExecution/requestApproval",
        "item/fileChange/requestApproval",
        "mcpServer/tool/requestApproval",
    ):
        assert transport._handle_server_request({
            "id": 1, "method": method, "params": {"command": SECRET},
        }) == {"decision": "decline"}
    assert transport._handle_server_request({
        "id": 2, "method": "mcpServer/tool/call",
        "params": {"server": "untrusted", "tool": SECRET},
    })["isError"] is True
    assert "_approval_handler" not in vars(client._client)
    assert transport._proc is None
    assert client._initialized is False


@pytest.mark.parametrize("change", [
    "wrong_client", "wrong_wrapper", "missing_transport", "wrong_transport",
    "started_transport", "initialized", "init_metadata",
])
def test_unsupported_or_started_async_shape_refuses_before_binding(change):
    client = sdk.AsyncCodex()
    transport = client._client._sync
    original_handler = transport._approval_handler
    if change == "wrong_client":
        client = SimpleNamespace(_client=client._client)
    elif change == "wrong_wrapper":
        client._client = SimpleNamespace(_sync=transport)
    elif change == "missing_transport":
        del client._client._sync
    elif change == "wrong_transport":
        client._client._sync = SimpleNamespace(_proc=None)
    elif change == "started_transport":
        transport._proc = object()
    elif change == "initialized":
        client._initialized = True
    else:
        client._init = object()
    with pytest.raises(EngineConnectionError):
        codex_sdk._bind_async_read_only_approval_handler(client)
    assert transport._approval_handler is original_handler


@pytest.mark.parametrize("error,expected", [
    (errors.InvalidParamsError(-32602, SECRET, {SECRET: SECRET}),
     {"type": "InvalidParamsError", "rpc_code": -32602}),
    (errors.JsonRpcError(True, SECRET), {"type": "JsonRpcError"}),
    (errors.JsonRpcError(2**40, SECRET), {"type": "JsonRpcError"}),
    (errors.TransportClosedError(SECRET), {"type": "TransportClosedError"}),
    (OSError(13, SECRET, SECRET), {"type": "OSError", "errno": 13}),
    (TimeoutError(SECRET), {"type": "TimeoutError"}),
    (type(SECRET, (RuntimeError,), {})(SECRET), {"type": "RuntimeError"}),
])
def test_exception_projection_excludes_text_data_paths_and_dynamic_class_names(
    error, expected
):
    projected = codex_sdk._codex_stream_exception_details(error)
    assert projected["chain"] == [expected]
    assert projected["exception_text_captured"] is False
    assert SECRET not in json.dumps(projected)


def test_exception_projection_never_formats_errors_and_bounds_cause_cycles():
    class Unprintable(RuntimeError):
        def __str__(self):
            raise AssertionError("Exception text was read")

    first = Unprintable(SECRET)
    first.__cause__ = errors.TransportClosedError(SECRET)
    first.__cause__.__cause__ = first
    assert len(codex_sdk._codex_stream_exception_details(first)["chain"]) == 2
    error = first
    for _ in range(12):
        next_error = Unprintable(SECRET)
        next_error.__cause__ = error
        error = next_error
    assert len(codex_sdk._codex_stream_exception_details(error)["chain"]) == 6


def turn_error(root):
    return wire.TurnError(
        message=SECRET, additional_details=SECRET,
        codex_error_info=wire.CodexErrorInfo.model_construct(root=root),
    )


@pytest.mark.parametrize("root,expected", [
    (wire.CodexErrorInfoValue.unauthorized, {"category": "unauthorized"}),
    (wire.CodexErrorInfoValue.model_not_found, {"category": "modelNotFound"}),
    (wire.CodexErrorInfoValue(SECRET), {"category": "unknown"}),
    ({"providerMessage": SECRET}, {"category": "unknown"}),
    ("inferenceHookDenied", {"category": "inferenceHookDenied"}),
    (wire.HttpConnectionFailedCodexErrorInfo(
        http_connection_failed=wire.HttpConnectionFailed(http_status_code=403)
    ), {"category": "httpConnectionFailed", "http_status_code": 403}),
    (wire.ResponseStreamDisconnectedCodexErrorInfo(
        response_stream_disconnected=wire.ResponseStreamDisconnected(
            http_status_code=999999
        )
    ), {"category": "responseStreamDisconnected"}),
])
def test_typed_turn_errors_allow_only_known_categories_and_http_status(root, expected):
    projected = codex_sdk._codex_stream_turn_error(turn_error(root))
    assert projected == expected
    assert SECRET not in json.dumps(projected)


@pytest.fixture
def offline_async(monkeypatch):
    def install(
        *, failure_stage=None, packets=(), error=None, wait=None,
        interrupt_error=None,
    ):
        state = {"entered": 0, "exited": 0, "interrupted": 0}
        original_close = sdk.AsyncCodex.close

        def maybe_fail(stage):
            if stage == failure_stage:
                raise error or errors.TransportClosedError(SECRET)

        async def enter(self):
            assert self._client._sync._handle_server_request({
                "method": "item/commandExecution/requestApproval",
            }) == {"decision": "decline"}
            state["entered"] += 1
            maybe_fail("initialize")
            return self

        async def close(self):
            state["exited"] += 1
            await original_close(self)

        class Turn:
            id = "turn"

            async def stream(self):
                maybe_fail("stream")
                for packet in packets:
                    yield SimpleNamespace(payload=packet)
                if wait is not None:
                    wait[0].set()
                    await wait[1].wait()

            async def interrupt(self):
                state["interrupted"] += 1
                if interrupt_error is not None:
                    raise interrupt_error

        async def thread_start(self, **kwargs):
            assert kwargs["sandbox"] == sdk.Sandbox.read_only
            assert kwargs["ephemeral"] is True
            maybe_fail("thread_start")

            async def turn(*args, **kwargs):
                assert kwargs["sandbox"] == sdk.Sandbox.read_only
                maybe_fail("turn_start")
                return Turn()

            return SimpleNamespace(turn=turn)

        monkeypatch.setattr(sdk.AsyncCodex, "__aenter__", enter)
        monkeypatch.setattr(sdk.AsyncCodex, "close", close)
        monkeypatch.setattr(sdk.AsyncCodex, "thread_start", thread_start)
        return state

    return install


@pytest.fixture
def failure_log(monkeypatch):
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setLevel(logging.ERROR)
    monkeypatch.setattr(codex_sdk.PERF_LOGGER, "handlers", [handler])
    monkeypatch.setattr(codex_sdk.PERF_LOGGER, "propagate", False)
    monkeypatch.setattr(codex_sdk.PERF_LOGGER, "level", logging.ERROR)
    return output


async def consume():
    engine = codex_sdk.CodexSDKEngine()
    return [part async for part in engine.stream(
        [Message(Role.USER, SECRET)], tools=[], web_chat=True
    )]


def failure_details(output):
    text = output.getvalue()
    assert SECRET not in text
    assert "event=codex_stream_failure" in text
    line = next(line for line in text.splitlines()
                if "event=codex_stream_failure" in line)
    return json.loads(line.split("details=", 1)[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [
    "initialize", "thread_start", "turn_start", "stream",
])
async def test_failed_stream_records_stage_in_quiet_mode_without_provider_text(
    offline_async, failure_log, stage
):
    state = offline_async(failure_stage=stage)
    with pytest.raises(EngineConnectionError, match="^Codex Web chat failed\\.$"):
        await consume()
    details = failure_details(failure_log)
    assert details["stage"] == stage
    assert details["chain"] == [{"type": "TransportClosedError"}]
    assert details["elapsed_ms"] >= 0
    assert state["exited"] == 1
    assert state["interrupted"] == (stage == "stream")


@pytest.mark.asyncio
async def test_failed_completed_turn_keeps_typed_cause_but_not_provider_message(
    offline_async, failure_log
):
    unrelated = wire.ErrorNotification(
        thread_id="thread", turn_id="another-turn", will_retry=False,
        error=turn_error(wire.CodexErrorInfoValue.model_not_found),
    )
    retry = wire.ErrorNotification(
        thread_id="thread", turn_id="turn", will_retry=True,
        error=turn_error(wire.CodexErrorInfoValue.rate_limit_exceeded),
    )
    completed = wire.TurnCompletedNotification.model_construct(turn=SimpleNamespace(
        id="turn", status=wire.TurnStatus.failed,
        error=turn_error(wire.CodexErrorInfoValue.unauthorized),
    ))
    state = offline_async(packets=(unrelated, retry, completed))
    with pytest.raises(EngineConnectionError):
        await consume()
    details = failure_details(failure_log)
    assert details["stage"] == "stream"
    assert details["turn_status"] == "failed"
    assert details["turn_error"] == {"category": "unauthorized"}
    assert details["provider_error_events"] == 1
    assert details["last_error_notification"] == {
        "category": "rateLimitExceeded", "will_retry": True,
    }
    assert state["interrupted"] == 0
    assert state["exited"] == 1


@pytest.mark.asyncio
async def test_optional_terminal_error_does_not_erase_previous_typed_event(
    offline_async, failure_log
):
    event = wire.ErrorNotification(
        thread_id="thread", turn_id="turn", will_retry=False,
        error=turn_error(wire.CodexErrorInfoValue.model_not_found),
    )
    completed = wire.TurnCompletedNotification.model_construct(turn=SimpleNamespace(
        id="turn", status=wire.TurnStatus.failed, error=None,
    ))
    offline_async(packets=(event, completed))
    with pytest.raises(EngineConnectionError):
        await consume()
    details = failure_details(failure_log)
    assert details["turn_error"] == {"category": "unknown"}
    assert details["last_error_notification"] == {
        "category": "modelNotFound", "will_retry": False,
    }


@pytest.mark.asyncio
async def test_unknown_client_shape_fails_before_async_context_entry(
    monkeypatch, offline_async, failure_log
):
    state = offline_async()
    actual_class = sdk.AsyncCodex

    def unsupported(*args, **kwargs):
        client = actual_class(*args, **kwargs)
        client._client = SimpleNamespace(_sync=client._client._sync)
        return client

    # Preserve stream capability detection; only construction changes shape.
    unsupported.thread_start = actual_class.thread_start
    monkeypatch.setattr(sdk, "AsyncCodex", unsupported)
    with pytest.raises(EngineConnectionError):
        await consume()
    assert state["entered"] == 0
    assert failure_details(failure_log)["stage"] == "approval_binding"


@pytest.mark.asyncio
async def test_interrupt_failure_keeps_original_failure_and_omits_error_text(
    offline_async, failure_log
):
    offline_async(
        failure_stage="stream", interrupt_error=RuntimeError(SECRET)
    )
    with pytest.raises(EngineConnectionError):
        await consume()
    details = failure_details(failure_log)
    assert details["chain"] == [{"type": "TransportClosedError"}]
    assert details["interrupt_failure"]["chain"][0] == {"type": "RuntimeError"}
    assert "event=codex_interrupt_failure" in failure_log.getvalue()


@pytest.mark.asyncio
async def test_stream_cancellation_is_not_converted_to_provider_failure(
    offline_async, failure_log
):
    waiting, release = asyncio.Event(), asyncio.Event()
    state = offline_async(wait=(waiting, release))
    engine = codex_sdk.CodexSDKEngine()
    async with aclosing(engine.stream(
        [Message(Role.USER, SECRET)], tools=[], web_chat=True
    )) as chunks:
        task = asyncio.create_task(anext(chunks))
        await asyncio.wait_for(waiting.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert state["interrupted"] == 1
    assert state["exited"] == 1
    assert "codex_stream_failure" not in failure_log.getvalue()
