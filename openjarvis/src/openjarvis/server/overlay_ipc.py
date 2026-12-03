"""Owner-scoped, server-to-native local event bridge for the Mac overlay.

The Unix socket is a read-only projection of persisted Supervisor rows. A local
peer may subscribe to one task and ACK delivered sequence numbers; it cannot
submit event payloads or change the task bound to the connection.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import socket
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

_TASK_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_STATE_VALUES = frozenset(
    {
        "CREATED",
        "QUEUED",
        "PLANNING",
        "RUNNING",
        "VERIFYING",
        "WAITING_APPROVAL",
        "PAUSED",
        "NEEDS_REVIEW",
        "EXPIRED",
        "COMPLETED",
        "FAILED",
        "REJECTED",
        "CANCELLED",
    }
)
_KNOWN_PREFIXES = (
    "task.",
    "link_task.",
    "approval.",
    "development.",
    "workspace.",
    "authorization.",
    "agent.",
    "mac.",
    "finder.",
    "browser.",
    "research.",
)
_MAX_LINE = 4096
_MAX_CONNECTIONS = 4


def overlay_event_record(task_id: str, event: dict[str, Any]) -> dict[str, Any]:
    """Make the canonical minimal frame; task identity comes from subscription."""
    seq = event.get("seq")
    task_seq = event.get("task_seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq <= 0:
        raise ValueError("invalid persisted sequence")
    if not isinstance(task_seq, int) or isinstance(task_seq, bool) or task_seq <= 0:
        raise ValueError("invalid persisted task sequence")
    event_type = event.get("event_type")
    if not isinstance(event_type, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}", event_type
    ):
        event_type = "overlay.noop"
    if not event_type.startswith(_KNOWN_PREFIXES):
        event_type = "overlay.noop"
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    state = (
        payload.get("to")
        if isinstance(payload.get("to"), str)
        else payload.get("state")
    )
    safe_payload = (
        {"state": state} if isinstance(state, str) and state in _STATE_VALUES else {}
    )
    return {
        "task_id": task_id,
        "seq": seq,
        "task_seq": task_seq,
        "event_type": event_type,
        "payload": safe_payload,
    }


class OverlayIPCServer:
    """Same-user local subscription server backed by an authoritative store."""

    def __init__(
        self,
        *,
        socket_path: Path,
        supervisor_store: Any,
        authorize_task: Callable[[str], bool | Awaitable[bool]],
        peer_uid: int | None = None,
        poll_interval: float = 0.5,
        ack_timeout: float = 8.0,
    ) -> None:
        self.socket_path = Path(socket_path)
        self.store = supervisor_store
        self.authorize_task = authorize_task
        self.expected_uid = os.getuid() if peer_uid is None else peer_uid
        self.poll_interval = min(2.0, max(0.1, poll_interval))
        self.ack_timeout = min(30.0, max(1.0, ack_timeout))
        self._server: asyncio.AbstractServer | None = None
        self._slots = asyncio.Semaphore(_MAX_CONNECTIONS)
        self._active: set[asyncio.Task] = set()
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        if self._server is not None:
            return
        self._prepare_path()
        self._server = await asyncio.start_unix_server(
            self._handle_client,
            path=str(self.socket_path),
            limit=_MAX_LINE,
            backlog=_MAX_CONNECTIONS,
        )
        os.chmod(self.socket_path, 0o600)

    async def close(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        writers = list(self._writers)
        for writer in writers:
            writer.close()
        if server is not None:
            await server.wait_closed()
        active = list(self._active)
        for task in active:
            task.cancel()
        if active:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*active, return_exceptions=True), timeout=2.0
                )
            except TimeoutError:
                pass
        try:
            info = self.socket_path.lstat()
            if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
                self.socket_path.unlink()
        except FileNotFoundError:
            pass

    def _prepare_path(self) -> None:
        # Darwin sockaddr_un.sun_path is 104 bytes including its NUL byte.
        if len(os.fsencode(self.socket_path)) >= 104:
            raise ValueError("overlay IPC socket path exceeds the macOS limit")
        parent = self.socket_path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent_info = parent.lstat()
        if parent_info.st_uid != os.getuid() or not stat.S_ISDIR(parent_info.st_mode):
            raise PermissionError("overlay IPC directory is not owned by this user")
        os.chmod(parent, 0o700)
        try:
            existing = self.socket_path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.getuid():
            raise PermissionError(
                "refusing to replace an unowned or non-socket IPC path"
            )
        self.socket_path.unlink()


    def _peer_uid(self, writer: asyncio.StreamWriter) -> int | None:
        peer = writer.get_extra_info("socket")
        if peer is None:
            return None
        # asyncio exposes a restricted TransportSocket wrapper on some Python
        # versions; peer credentials live on its private wrapped socket.
        peer_socket = getattr(peer, "_sock", peer)
        getpeereid = getattr(peer_socket, "getpeereid", None)
        if callable(getpeereid):
            try:
                uid, _gid = getpeereid()
                return int(uid)
            except OSError:
                return None
        if hasattr(socket, "SO_PEERCRED"):
            try:
                credentials = peer_socket.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
                )
                pid, uid, _gid = struct.unpack("3i", credentials)
                return int(uid) if pid > 0 else None
            except OSError:
                return None
        if sys.platform == "darwin":
            try:
                getpeereid = ctypes.CDLL(None).getpeereid
                uid = ctypes.c_uint32()
                gid = ctypes.c_uint32()
                getpeereid.argtypes = [
                    ctypes.c_int,
                    ctypes.POINTER(ctypes.c_uint32),
                    ctypes.POINTER(ctypes.c_uint32),
                ]
                getpeereid.restype = ctypes.c_int
                if (
                    getpeereid(
                        peer_socket.fileno(), ctypes.byref(uid), ctypes.byref(gid)
                    )
                    == 0
                ):
                    return int(uid.value)
            except (AttributeError, OSError):
                return None
        return None

    async def _authorized(self, task_id: str) -> bool:
        try:
            result = self.authorize_task(task_id)
            if hasattr(result, "__await__"):
                result = await result
            return result is True
        except Exception:
            return False

    async def _send(
        self, writer: asyncio.StreamWriter, message: dict[str, Any]
    ) -> None:
        writer.write(
            json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode()
            + b"\n"
        )
        await writer.drain()

    async def _read_object(self, reader: asyncio.StreamReader) -> dict[str, Any] | None:
        raw = await reader.readline()
        if not raw:
            return None
        if len(raw) > _MAX_LINE or not raw.endswith(b"\n"):
            raise ValueError("invalid IPC frame length")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("IPC frame must be an object")
        return value

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._active.add(task)
        self._writers.add(writer)
        acquired = False
        try:
            if self._peer_uid(writer) != self.expected_uid:
                await self._send(writer, {"type": "denied"})
                return
            try:
                await asyncio.wait_for(self._slots.acquire(), timeout=0.1)
                acquired = True
            except TimeoutError:
                await self._send(writer, {"type": "busy"})
                return

            request = await asyncio.wait_for(self._read_object(reader), timeout=3.0)
            if request is None or set(request) - {
                "type",
                "task_id",
                "after_seq",
                "after_task_seq",
            }:
                await self._send(writer, {"type": "denied"})
                return
            task_id = request.get("task_id")
            cursor = request.get("after_seq", 0)
            task_cursor = request.get("after_task_seq", 0)
            if (
                request.get("type") != "subscribe"
                or set(request) - {"type", "task_id", "after_seq", "after_task_seq"}
                or not isinstance(task_id, str)
                or not _TASK_ID_RE.fullmatch(task_id)
                or not isinstance(cursor, int)
                or isinstance(cursor, bool)
                or cursor < 0
                or not isinstance(task_cursor, int)
                or isinstance(task_cursor, bool)
                or task_cursor < 0
                or not await self._authorized(task_id)
            ):
                await self._send(writer, {"type": "denied"})
                return

            if not self.store.event_cursor_matches(task_id, cursor, task_cursor):
                latest_cursor = self.store.latest_event(task_id)
                await self._send(
                    writer,
                    {
                        "type": "gap",
                        "task_id": task_id,
                        "expected_task_seq": task_cursor + 1,
                        "received_task_seq": (latest_cursor or {}).get("task_seq", 0),
                        "after_seq": cursor,
                    },
                )
                return

            latest = self.store.latest_event(task_id)
            task_record = self.store.get_task(task_id) or {}
            subscribed: dict[str, Any] = {
                "type": "subscribed",
                "task_id": task_id,
                "after_seq": cursor,
                "after_task_seq": task_cursor,
            }
            # When the client's durable cursor is current, seed the display
            # from authoritative task state. If it is behind, replay records
            # first so a later snapshot cannot be overwritten by older events.
            if latest and cursor == latest["seq"] and task_cursor == latest["task_seq"]:
                subscribed["state"] = task_record.get("state", "UNKNOWN")
            await self._send(writer, subscribed)
            while True:
                if not await self._authorized(task_id):
                    await self._send(writer, {"type": "revoked", "task_id": task_id})
                    return
                page = self.store.events_after(task_id, cursor, 100)
                sent = False
                for persisted in page:
                    if not await self._authorized(task_id):
                        await self._send(
                            writer, {"type": "revoked", "task_id": task_id}
                        )
                        return
                    record = overlay_event_record(task_id, persisted)
                    seq = record["seq"]
                    event_task_seq = record["task_seq"]
                    if seq <= cursor:
                        continue
                    if event_task_seq != task_cursor + 1:
                        await self._send(
                            writer,
                            {
                                "type": "gap",
                                "task_id": task_id,
                                "expected_task_seq": task_cursor + 1,
                                "received_task_seq": event_task_seq,
                                "after_seq": cursor,
                            },
                        )
                        return
                    await self._send(writer, {"type": "event", "event": record})
                    ack = await asyncio.wait_for(
                        self._read_object(reader), timeout=self.ack_timeout
                    )
                    if ack != {"type": "ack", "seq": seq, "task_seq": event_task_seq}:
                        return
                    cursor = seq
                    task_cursor = event_task_seq
                    sent = True
                if not sent:
                    task_record = self.store.get_task(task_id) or {}
                    if task_record.get("state") in {
                        "COMPLETED",
                        "FAILED",
                        "REJECTED",
                        "CANCELLED",
                    }:
                        await self._send(
                            writer,
                            {
                                "type": "closed",
                                "task_id": task_id,
                                "reason": "terminal",
                            },
                        )
                        return
                    await asyncio.sleep(self.poll_interval)
        except (
            asyncio.CancelledError,
            ConnectionError,
            OSError,
            ValueError,
            json.JSONDecodeError,
            TimeoutError,
        ):
            return
        finally:
            if acquired:
                self._slots.release()
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            if task is not None:
                self._active.discard(task)
            self._writers.discard(writer)


class NativeOverlayProcessManager:
    """Keep the guidance-only native helper alive for each active owner task.

    The model's MCP subprocess is short-lived around approval waits. This
    manager owns a separate helper lifetime so persisted Supervisor status
    remains visible while the model is paused for the owner's decision.
    """

    _ACTIVE_STATES = frozenset(
        {
            "CREATED",
            "PLANNING",
            "RUNNING",
            "VERIFYING",
            "WAITING_APPROVAL",
            "PAUSED",
            "NEEDS_REVIEW",
        }
    )

    def __init__(
        self,
        *,
        supervisor_store: Any,
        authorize_task: Callable[[str], bool | Awaitable[bool]],
        helper_path: Path,
        socket_path: Path,
        cursor_directory: Path,
        allowed_apps: set[str] | frozenset[str],
        poll_interval: float = 0.5,
        max_helpers: int = 16,
    ) -> None:
        self.store = supervisor_store
        self.authorize_task = authorize_task
        self.helper_path = Path(helper_path)
        self.socket_path = Path(socket_path)
        self.cursor_directory = Path(cursor_directory)
        self.allowed_apps = tuple(sorted(allowed_apps))
        self.poll_interval = min(2.0, max(0.2, poll_interval))
        self.max_helpers = min(32, max(1, max_helpers))
        self._processes: dict[str, subprocess.Popen] = {}
        self._stop_deadline: dict[str, float] = {}
        self._monitor: asyncio.Task | None = None
        self._closed = False

    async def start(self) -> None:
        if self._monitor is None:
            self._monitor = asyncio.create_task(
                self._run(), name="thozha-native-overlay-process-manager"
            )

    async def close(self) -> None:
        self._closed = True
        monitor, self._monitor = self._monitor, None
        if monitor is not None:
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass
        processes, self._processes = self._processes, {}
        self._stop_deadline.clear()
        for process in processes.values():
            await asyncio.to_thread(self._stop_process, process)

    async def _run(self) -> None:
        while not self._closed:
            try:
                desired = await asyncio.to_thread(self._authorized_active_task_ids)
                desired = set(sorted(desired)[: self.max_helpers])
                for task_id in desired - self._processes.keys():
                    self._start_task_helper(task_id)
                now = time.monotonic()
                for task_id in desired:
                    self._stop_deadline.pop(task_id, None)
                for task_id in self._processes.keys() - desired:
                    deadline = self._stop_deadline.setdefault(task_id, now + 5.0)
                    if now >= deadline:
                        process = self._processes.pop(task_id)
                        self._stop_deadline.pop(task_id, None)
                        await asyncio.to_thread(self._stop_process, process)
                for task_id, process in list(self._processes.items()):
                    if process.poll() is not None:
                        self._processes.pop(task_id, None)
                        self._stop_deadline.pop(task_id, None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A transient database or process error must not take down the
                # Web server. The next bounded poll will reconcile again.
                import logging

                logging.getLogger(__name__).warning(
                    "Native overlay process reconciliation failed error_type=%s",
                    type(exc).__name__,
                )
            await asyncio.sleep(self.poll_interval)

    def _authorized_active_task_ids(self) -> list[str]:
        result: list[str] = []
        for task in self.store.recent_tasks(500):
            task_id = task.get("id")
            state = task.get("state")
            if not isinstance(task_id, str) or state not in self._ACTIVE_STATES:
                continue
            try:
                metadata = json.loads(task.get("recovery_json") or "{}")
            except (TypeError, ValueError):
                continue
            if (
                metadata.get("source") != "jarvis_link"
                or not isinstance(metadata.get("owner_actor"), str)
                or not metadata["owner_actor"].startswith("device:")
            ):
                continue
            try:
                if self.authorize_task(task_id):
                    result.append(task_id)
            except Exception:
                continue
        return result

    def _start_task_helper(self, task_id: str) -> None:
        if (
            not re.fullmatch(r"[0-9a-f]{32}", task_id)
            or not self.helper_path.is_absolute()
            or not self.helper_path.is_file()
            or self.helper_path.is_symlink()
            or not self.socket_path.is_socket()
        ):
            return
        env = {
            "PATH": os.defpath,
            "HOME": str(Path.home()),
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "OPENCOMPUTER_AGENT": "Thozha",
            "OPENCOMPUTER_APPS": ",".join(self.allowed_apps),
            "OPENCOMPUTER_OVERLAY": "1",
            "OPENCOMPUTER_LOG": "0",
            "THOZHA_OVERLAY_GUIDANCE_ONLY": "1",
            "THOZHA_OVERLAY_IPC_PATH": str(self.socket_path),
            "THOZHA_OVERLAY_CURSOR_DIR": str(self.cursor_directory),
            "JARVIS_SUPERVISOR_TASK_ID": task_id,
        }
        try:
            process = subprocess.Popen(
                [str(self.helper_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )
        except OSError:
            return
        self._processes[task_id] = process

    @staticmethod
    def _stop_process(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            process.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
            try:
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1.0)
