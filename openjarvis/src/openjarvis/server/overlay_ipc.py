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
import sys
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
