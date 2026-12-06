from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import sys
import time
import uuid
from pathlib import Path

import psutil
import pytest

from openjarvis.server.overlay_ipc import (
    NativeOverlayProcessManager,
    OverlayIPCServer,
    overlay_event_record,
)
from openjarvis.tasks.supervisor import SupervisorStore

OWNER = "device:" + "a" * 32


def _task(store: SupervisorStore, suffix: str = "one") -> str:
    return store.create_link_task(
        "Show a harmless task status",
        capability_scope=["assistant"],
        idempotency_key=f"overlay-ipc-test-{suffix}-0001",
        owner_actor=OWNER,
    )["task_id"]


def _send(writer: asyncio.StreamWriter, value: dict) -> None:
    writer.write(json.dumps(value, separators=(",", ":")).encode() + b"\n")


async def _read(reader: asyncio.StreamReader) -> dict:
    return json.loads(await asyncio.wait_for(reader.readline(), timeout=2))


def test_real_persisted_event_serializes_with_subscription_task_id_and_minimal_payload(
    tmp_path,
):
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    task_id = _task(store)
    store.record_event(
        task_id,
        "task.state",
        {
            "from": "CREATED",
            "to": "RUNNING",
            "task_id": "b" * 32,
            "summary": "private user content",
            "step": "web output injection",
        },
    )
    persisted = store.events(task_id)[-1]
    frame = overlay_event_record(task_id, persisted)
    assert frame == {
        "task_id": task_id,
        "seq": persisted["seq"],
        "task_seq": persisted["task_seq"],
        "event_type": "task.state",
        "payload": {"state": "RUNNING"},
    }
    assert frame["task_id"] != persisted["payload"].get("task_id")
    store.close()


def test_unix_ipc_replays_actual_records_acknowledges_and_reconnects(tmp_path):
    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"))
        task_id = _task(store)
        initial = store.events(task_id)[-1]
        cursor = initial["seq"]
        task_cursor = initial["task_seq"]
        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        socket_path = socket_dir / "native-overlay" / "events.sock"
        bridge = OverlayIPCServer(
            socket_path=socket_path,
            supervisor_store=store,
            authorize_task=lambda value: value == task_id,
            poll_interval=0.05,
            ack_timeout=2,
        )
        await bridge.start()
        assert stat.S_IMODE(socket_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(socket_path.parent.stat().st_mode) == 0o700

        reader, writer = await asyncio.open_unix_connection(str(socket_path))
        _send(
            writer,
            {
                "type": "subscribe",
                "task_id": task_id,
                "after_seq": cursor,
                "after_task_seq": task_cursor,
            },
        )
        assert (await _read(reader))["type"] == "subscribed"
        store.record_event(
            task_id, "task.state", {"to": "RUNNING", "target": "not rendered"}
        )
        first = await _read(reader)
        assert first["type"] == "event"
        event = first["event"]
        assert event["task_id"] == task_id
        assert event["seq"] == cursor + 1
        assert event["task_seq"] == task_cursor + 1
        assert event["payload"] == {"state": "RUNNING"}
        _send(
            writer, {"type": "ack", "seq": event["seq"], "task_seq": event["task_seq"]}
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

        store.record_event(task_id, "task.progress", {"step": "Working"})
        reader2, writer2 = await asyncio.open_unix_connection(str(socket_path))
        _send(
            writer2,
            {
                "type": "subscribe",
                "task_id": task_id,
                "after_seq": event["seq"],
                "after_task_seq": event["task_seq"],
            },
        )
        await writer2.drain()
        subscribed = await _read(reader2)
        assert subscribed["after_seq"] == event["seq"]
        assert subscribed["after_task_seq"] == event["task_seq"]
        replay = await _read(reader2)
        assert replay["event"]["seq"] == event["seq"] + 1
        _send(
            writer2,
            {
                "type": "ack",
                "seq": replay["event"]["seq"],
                "task_seq": replay["event"]["task_seq"],
            },
        )
        await writer2.drain()
        writer2.close()
        await writer2.wait_closed()
        await bridge.close()
        assert not socket_path.exists()
        shutil.rmtree(socket_dir, ignore_errors=True)
        store.close()

    asyncio.run(scenario())


def test_ipc_rejects_cross_task_and_fabricated_client_events(tmp_path):
    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"))
        allowed_task = _task(store, "allowed")
        other_task = _task(store, "other")
        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=lambda value: value == allowed_task,
            poll_interval=0.05,
            ack_timeout=1,
        )
        await bridge.start()
        reader, writer = await asyncio.open_unix_connection(str(bridge.socket_path))
        _send(writer, {"type": "subscribe", "task_id": other_task, "after_seq": 0})
        await writer.drain()
        assert (await _read(reader))["type"] == "denied"
        writer.close()
        await writer.wait_closed()

        initial = store.events(allowed_task)[-1]
        cursor = initial["seq"]
        reader2, writer2 = await asyncio.open_unix_connection(str(bridge.socket_path))
        _send(
            writer2,
            {
                "type": "subscribe",
                "task_id": allowed_task,
                "after_seq": cursor,
                "after_task_seq": initial["task_seq"],
            },
        )
        await writer2.drain()
        assert (await _read(reader2))["type"] == "subscribed"
        store.record_event(allowed_task, "task.progress", {"step": "running"})
        frame = await _read(reader2)
        assert frame["type"] == "event"
        _send(writer2, {"type": "event", "event": {"task_id": other_task, "seq": 99}})
        await writer2.drain()
        assert await asyncio.wait_for(reader2.readline(), timeout=1) == b""
        assert store.events(allowed_task)[-1]["seq"] == frame["event"]["seq"]
        writer2.close()
        await writer2.wait_closed()
        await bridge.close()
        shutil.rmtree(socket_dir, ignore_errors=True)
        store.close()

    asyncio.run(scenario())


@pytest.mark.skipif(sys.platform == "win32", reason="owner IPC uses Unix-domain sockets")
def test_native_overlay_manager_keeps_owner_task_helper_alive_during_approval_wait(
    tmp_path,
):
    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"), run_recovery=False)
        task_id = _task(store, "persistent-helper")
        run = store.link_task_run(task_id)
        store.start_link_task(
            task_id,
            objective_digest=run["objective_digest"],
            objective_text_digest=run["objective_digest"],
            capability_scope=["assistant"],
            idempotency_key=run["idempotency_key"],
        )
        store.transition(task_id, "WAITING_APPROVAL", expected="RUNNING")
        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=lambda value: value == task_id,
            poll_interval=0.05,
            ack_timeout=2,
        )
        await bridge.start()
        manager = NativeOverlayProcessManager(
            supervisor_store=store,
            authorize_task=lambda value: value == task_id,
            # Use the active test interpreter as a portable long-lived child;
            # common Unix coreutils paths may be symlinks, which production
            # correctly refuses as helper executables.
            helper_path=Path(sys.executable).resolve(strict=True),
            socket_path=bridge.socket_path,
            cursor_directory=socket_dir / "cursors",
            allowed_apps={"com.thozha.fixture"},
            poll_interval=0.05,
            max_helpers=2,
        )
        try:
            await manager.start()
            for _ in range(40):
                if task_id in manager._processes:
                    break
                await asyncio.sleep(0.05)
            process = manager._processes.get(task_id)
            assert process is not None and process.poll() is None
            pid = process.pid
            # Waiting for an owner decision keeps the same task-scoped helper
            # alive even after the model MCP child returns.
            await asyncio.sleep(0.2)
            assert manager._processes[task_id].pid == pid
            assert manager._processes[task_id].poll() is None
        finally:
            await manager.close()
            await bridge.close()
            shutil.rmtree(socket_dir, ignore_errors=True)
            store.close()

    asyncio.run(scenario())


def test_ipc_rejects_wrong_peer_uid_before_subscription(tmp_path):
    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"))
        task_id = _task(store, "wrong-uid")
        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=lambda value: value == task_id,
            peer_uid=os.getuid() + 1,
        )
        await bridge.start()
        reader, writer = await asyncio.open_unix_connection(str(bridge.socket_path))
        _send(
            writer,
            {
                "type": "subscribe",
                "task_id": task_id,
                "after_seq": 0,
                "after_task_seq": 0,
            },
        )
        await writer.drain()
        assert await _read(reader) == {"type": "denied"}
        writer.close()
        await writer.wait_closed()
        await bridge.close()
        shutil.rmtree(socket_dir, ignore_errors=True)
        store.close()

    asyncio.run(scenario())


def test_ipc_detects_mismatched_resume_cursors_and_requests_replay(tmp_path):
    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"))
        task_id = _task(store, "bad-cursor")
        initial = store.events(task_id)[-1]
        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=lambda value: value == task_id,
        )
        await bridge.start()
        reader, writer = await asyncio.open_unix_connection(str(bridge.socket_path))
        _send(
            writer,
            {
                "type": "subscribe",
                "task_id": task_id,
                "after_seq": initial["seq"],
                "after_task_seq": initial["task_seq"] + 7,
            },
        )
        await writer.drain()
        gap = await _read(reader)
        assert gap["type"] == "gap"
        assert gap["task_id"] == task_id
        assert gap["expected_task_seq"] == initial["task_seq"] + 8
        assert await asyncio.wait_for(reader.readline(), timeout=1) == b""
        writer.close()
        await writer.wait_closed()
        await bridge.close()
        shutil.rmtree(socket_dir, ignore_errors=True)
        store.close()

    asyncio.run(scenario())


def test_legacy_supervisor_db_backfills_per_task_event_sequence(tmp_path):
    db_path = tmp_path / "supervisor.db"
    store = SupervisorStore(str(db_path))
    task_a = _task(store, "migration-a")
    task_b = _task(store, "migration-b")
    store.record_event(task_a, "task.progress", {})
    store.record_event(task_b, "task.progress", {})
    store.record_event(task_a, "task.progress", {})
    before = store.events(task_a)
    assert before[-1]["seq"] - before[-2]["seq"] > 1
    store.close()

    import sqlite3

    with sqlite3.connect(db_path) as db:
        db.execute("DROP INDEX idx_task_events_task_sequence")
        db.execute("ALTER TABLE task_events DROP COLUMN task_seq")

    migrated = SupervisorStore(str(db_path))
    events = migrated.events(task_a)
    assert [event["task_seq"] for event in events] == list(range(1, len(events) + 1))
    migrated.close()


def test_authorization_revocation_disconnects_active_subscription(tmp_path):
    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"))
        task_id = _task(store)
        allowed = True

        def authorize(value):
            return allowed and value == task_id

        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=authorize,
            poll_interval=0.05,
            ack_timeout=1,
        )
        await bridge.start()
        reader, writer = await asyncio.open_unix_connection(str(bridge.socket_path))
        initial = store.events(task_id)[-1]
        _send(
            writer,
            {
                "type": "subscribe",
                "task_id": task_id,
                "after_seq": initial["seq"],
                "after_task_seq": initial["task_seq"],
            },
        )
        await writer.drain()
        assert (await _read(reader))["type"] == "subscribed"
        allowed = False
        assert (await _read(reader))["type"] == "revoked"
        assert await asyncio.wait_for(reader.readline(), timeout=1) == b""
        writer.close()
        await writer.wait_closed()
        await bridge.close()
        shutil.rmtree(socket_dir, ignore_errors=True)
        store.close()

    asyncio.run(scenario())


def test_persisted_cancellation_is_delivered_then_subscription_closes(tmp_path):
    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"))
        task_id = _task(store, "cancel")
        initial = store.events(task_id)[-1]
        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=lambda value: value == task_id,
            poll_interval=0.05,
            ack_timeout=1,
        )
        await bridge.start()
        reader, writer = await asyncio.open_unix_connection(str(bridge.socket_path))
        _send(
            writer,
            {
                "type": "subscribe",
                "task_id": task_id,
                "after_seq": initial["seq"],
                "after_task_seq": initial["task_seq"],
            },
        )
        await writer.drain()
        assert (await _read(reader))["type"] == "subscribed"
        store.cancel_link_task(task_id, actor=OWNER)

        cancelled = None
        terminal = None
        for _ in range(15):
            frame = await _read(reader)
            if frame["type"] != "event":
                terminal = frame
                break
            event = frame["event"]
            _send(
                writer,
                {"type": "ack", "seq": event["seq"], "task_seq": event["task_seq"]},
            )
            await writer.drain()
            if event["event_type"] == "task.cancelled":
                cancelled = event
        assert cancelled is not None
        assert terminal == {"type": "closed", "task_id": task_id, "reason": "terminal"}
        writer.close()
        await writer.wait_closed()
        await bridge.close()
        shutil.rmtree(socket_dir, ignore_errors=True)
        store.close()

    asyncio.run(scenario())


def test_native_opencomputer_headless_supervisor_event_roundtrip(tmp_path):
    binary = os.environ.get("THOZHA_OPENCOMPUTER_NATIVE_TEST_BINARY", "")
    if not binary or not Path(binary).is_file():
        pytest.skip(
            "Set THOZHA_OPENCOMPUTER_NATIVE_TEST_BINARY to the compiled helper "
            "to run native IPC verification."
        )

    async def scenario():
        store = SupervisorStore(str(tmp_path / "supervisor.db"))
        task_id = _task(store, "native")
        initial = store.events(task_id)[-1]
        socket_dir = Path("/tmp") / f"toipc-{uuid.uuid4().hex[:12]}"
        cursor_dir = socket_dir / "cursors"
        cursor_dir.mkdir(parents=True, mode=0o700)
        cursor_file = cursor_dir / f"{task_id}.cursor"
        cursor_file.write_text(
            json.dumps({"global_seq": initial["seq"], "task_seq": initial["task_seq"]})
        )
        cursor_file.chmod(0o600)
        bridge = OverlayIPCServer(
            socket_path=socket_dir / "events.sock",
            supervisor_store=store,
            authorize_task=lambda value: value == task_id,
            poll_interval=0.05,
            ack_timeout=2,
        )
        await bridge.start()
        env = os.environ.copy()
        env.update(
            {
                "OPENCOMPUTER_APPS": "",
                "OPENCOMPUTER_LOG": "0",
                "OPENCOMPUTER_OVERLAY": "0",
                "THOZHA_OVERLAY_GUIDANCE_ONLY": "1",
                "THOZHA_OVERLAY_IPC_PATH": str(bridge.socket_path),
                "THOZHA_OVERLAY_CURSOR_DIR": str(cursor_dir),
                "JARVIS_SUPERVISOR_TASK_ID": task_id,
            }
        )
        process = await asyncio.create_subprocess_exec(
            binary,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
        )
        helper_process = psutil.Process(process.pid)
        cpu_start = helper_process.cpu_times()
        started = time.monotonic()
        peak_rss = helper_process.memory_info().rss

        async def status():
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(b'{"method":"overlayStatus"}\n')
            await process.stdin.drain()
            response = json.loads(
                await asyncio.wait_for(process.stdout.readline(), timeout=3)
            )
            return response["result"]["activity"]

        try:
            initial_status = await status()
            assert initial_status["guidanceOnly"] is True
            assert initial_status["pillVisible"] is False
            for _ in range(40):
                if initial_status["supervisorIPCConnected"]:
                    break
                await asyncio.sleep(0.05)
                initial_status = await status()
            assert initial_status["supervisorIPCConnected"] is True
            assert initial_status["supervisorTaskSequence"] == initial["task_seq"], (
                initial_status
            )
            store.record_event(
                task_id,
                "task.state",
                {"to": "RUNNING", "step": "Inspecting an authorized app"},
            )
            expected = initial["task_seq"] + 1
            current = initial_status
            for _ in range(40):
                await asyncio.sleep(0.05)
                current = await status()
                peak_rss = max(peak_rss, helper_process.memory_info().rss)
                if current["supervisorTaskSequence"] == expected:
                    break
            assert current["supervisorIPCConnected"] is True, current
            assert current["supervisorTaskId"] == task_id, current
            assert current["supervisorTaskSequence"] == expected
            assert current["supervisorTaskActive"] is True
            assert current["pillVisible"] is False

            store.cancel_link_task(task_id, actor=OWNER)
            for _ in range(40):
                await asyncio.sleep(0.05)
                current = await status()
                peak_rss = max(peak_rss, helper_process.memory_info().rss)
                if current["supervisorTaskId"] == "":
                    break
            assert current["supervisorTaskId"] == ""
            assert current["pillVisible"] is False
            cpu_end = helper_process.cpu_times()
            if os.environ.get("THOZHA_REPORT_NATIVE_OVERLAY_METRICS") == "1":
                print(
                    "headless_overlay_resources",
                    {
                        "elapsed_ms": round((time.monotonic() - started) * 1000),
                        "peak_rss_bytes": peak_rss,
                        "user_cpu_ms": round((cpu_end.user - cpu_start.user) * 1000, 2),
                        "system_cpu_ms": round(
                            (cpu_end.system - cpu_start.system) * 1000, 2
                        ),
                    },
                    flush=True,
                )
        finally:
            if process.stdin is not None:
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except TimeoutError:
                process.kill()
                await process.wait()
            await bridge.close()
            shutil.rmtree(socket_dir, ignore_errors=True)
            store.close()

    asyncio.run(scenario())
