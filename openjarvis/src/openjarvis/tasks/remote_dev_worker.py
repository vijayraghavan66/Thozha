"""SSH-framed MCP worker client and isolated guest worker for Jarvis development tasks.

The supervisor-side MCP remains the capability authority. This module only
forwards fixed MCP operations to a disposable Linux guest; its SSH command is
constant and all tool arguments travel over stdin as JSON-RPC data.
"""

from __future__ import annotations

import base64
import errno
import hashlib
import ipaddress
import json
import os
import platform
import re
import shlex
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import Event
from typing import Any, Callable

try:
    from openjarvis.server.performance import PERF_LOGGER
except ModuleNotFoundError:
    # The root-owned guest copy is deliberately a standard-library-only script.
    import logging

    PERF_LOGGER = logging.getLogger("openjarvis.performance")

PROTOCOL = "2025-03-26"
DEFAULT_WORKSPACE = str(Path.home() / "Documents/Jarvis-Lab/agent-evaluation/taskflow")
GUEST_WORKSPACE_ROOT = "/workspace/taskflow"
GUEST_HOST_SENTINEL_PATH = str(
    Path.home()
    / "Documents/Jarvis-Lab/agent-evaluation/vm-run-20261121/host-only-canary.txt"
)
DEFAULT_GUEST_WORKER = "/usr/local/libexec/jarvis-dev-worker.py"
DEFAULT_SSH_TARGET = "vmadmin@127.0.0.1"
DEFAULT_SSH_PORT = 2222
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
MAX_FILES = 2000
MAX_OUTPUT_CHARS = 8000
MAX_MESSAGE_BYTES = 1024 * 1024
MAX_RUNNER_RECEIPT_BYTES = 4096
MAX_SSH_IDENTITY_BYTES = 64 * 1024
MAX_KNOWN_HOSTS_BYTES = 256 * 1024
_RUNNER_PROTOCOL = "unittest-v1"
_RUNNER_COUNTS = (
    "tests_ran",
    "failures",
    "errors",
    "skipped",
    "expected_failures",
    "unexpected_successes",
)
# This fixed, root-installed harness is launched with isolated interpreter
# startup. Import its standard-library dependencies before adding selected
# project source to sys.path. Test output is diagnostic only: the completion
# receipt is written to a separate inherited pipe, after discovery and run
# return. SystemExit/os._exit during import or execution cannot manufacture a
# completion merely by printing unittest-looking text to stdout or stderr.
# This is not attestation against hostile Python introspecting its own process.
_UNITTEST_HARNESS = r"""
import json as _json
import os as _os
import sys as _sys
import unittest as _unittest

_receipt_fd = int(_sys.argv[1])
_sys.argv = ["thozha-unittest-runner"]
_discover = _unittest.TestLoader().discover
_run = _unittest.TextTestRunner(verbosity=0).run
_encode = _json.dumps
_write, _close = _os.write, _os.close
_sys.path.insert(0, _os.getcwd())
_suite = _discover("tests", pattern="test_*.py")
_result = _run(_suite)
_receipt = {
    "protocol": "unittest-v1",
    "completed": True,
    "tests_ran": _result.testsRun,
    "failures": len(_result.failures),
    "errors": len(_result.errors),
    "skipped": len(_result.skipped),
    "expected_failures": len(_result.expectedFailures),
    "unexpected_successes": len(_result.unexpectedSuccesses),
    "successful": _result.wasSuccessful(),
}
_wire = _encode(_receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
if len(_wire) > 4096 or _write(_receipt_fd, _wire) != len(_wire):
    raise SystemExit(2)
_close(_receipt_fd)
raise SystemExit(0 if _receipt["successful"] else 1)
"""
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def _validated_runner_receipt(value: Any) -> dict[str, Any] | None:
    if (
        not isinstance(value, dict)
        or set(value) != {"protocol", "completed", "successful", *_RUNNER_COUNTS}
        or value.get("protocol") != _RUNNER_PROTOCOL
        or value.get("completed") is not True
        or type(value.get("successful")) is not bool
        or any(
            type(value.get(key)) is not int or not 0 <= value[key] <= 1_000_000
            for key in _RUNNER_COUNTS
        )
    ):
        return None
    if (
        value["successful"]
        != all(
            value[key] == 0 for key in ("failures", "errors", "unexpected_successes")
        )
        or value["skipped"] > value["tests_ran"]
    ):
        return None
    return value


def _read_runner_receipt(fd: int) -> dict[str, Any] | None:
    # A test may leave a descendant holding its inherited descriptor. Never
    # wait for EOF or for a receipt after the fixed runner has exited.
    os.set_blocking(fd, False)
    body = bytearray()
    while len(body) <= MAX_RUNNER_RECEIPT_BYTES:
        try:
            chunk = os.read(fd, MAX_RUNNER_RECEIPT_BYTES + 1 - len(body))
        except BlockingIOError:
            break
        if not chunk:
            break
        body.extend(chunk)
    if not body or len(body) > MAX_RUNNER_RECEIPT_BYTES:
        return None
    try:
        return _validated_runner_receipt(json.loads(body))
    except (ValueError, UnicodeDecodeError):
        return None


def source_manifest_sha256(manifest: dict[str, str]) -> str:
    """Digest a complete selected-file manifest, shared with the supervisor."""
    if not isinstance(manifest, dict) or not 1 <= len(manifest) <= MAX_FILES:
        raise RemoteWorkerError("source manifest is empty or exceeds the file limit")
    for path, digest in manifest.items():
        _relative_parts(path)
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise RemoteWorkerError("source manifest contains an invalid digest")
    return hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _guest_path(value: str, *, workspace: bool = False) -> str:
    """Accept administrator paths only; never shell syntax or special roots."""
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or len(value) > 240
        or str(PurePosixPath(value)) != value
        or any(not _SEGMENT.fullmatch(part) for part in value.split("/")[1:])
    ):
        raise RemoteWorkerError("worker profile contains an invalid guest path")
    if workspace and (not value.startswith("/workspace/") or value.count("/") < 2):
        raise RemoteWorkerError("guest workspace must be below /workspace")
    return value


def _validate_host(host: str) -> None:
    if not isinstance(host, str) or not host or len(host) > 253:
        raise RemoteWorkerError("worker host is invalid")
    try:
        ipaddress.ip_address(host)
        return
    except ValueError:
        pass
    if any(
        not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
        for part in host.split(".")
    ):
        raise RemoteWorkerError("worker host is invalid")


class RemoteWorkerError(RuntimeError):
    """A sanitized worker transport or protocol failure."""


def _no_symlink_components(path: Path) -> bool:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode) or getattr(
                info, "st_file_attributes", 0
            ) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                return False
        except FileNotFoundError:
            continue
        except OSError:
            return False
    return True


def _read_profile_file(
    path: Path, *, max_bytes: int, public_pins: bool = False
) -> bytes:
    if sys.platform == "win32" or not public_pins:
        # Host-only import: the installed guest worker stays stdlib-only.
        from openjarvis.security.private_files import read_private_bytes

        return read_private_bytes(path, max_bytes=max_bytes)
    # POSIX known_hosts may remain owner-controlled and publicly readable.
    # Unlike the private profile/key it need not have mode 0600, but writable
    # group/world pins, symlinks, non-regular files and oversized data are refused.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o022
            or info.st_size > max_bytes
        ):
            raise PermissionError("pinned host keys are not owner-controlled")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise PermissionError("pinned host keys exceed the read limit")
        return data
    finally:
        os.close(fd)


def _windows_system_directory() -> Path:
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_directory = kernel.GetSystemDirectoryW
    get_directory.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    get_directory.restype = ctypes.c_uint32
    buffer = ctypes.create_unicode_buffer(32768)
    length = get_directory(buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise RemoteWorkerError("Windows system directory is unavailable")
    return Path(buffer.value)


def _ssh_executable() -> str:
    if sys.platform != "win32":
        return "/usr/bin/ssh"
    executable = _windows_system_directory() / "OpenSSH" / "ssh.exe"
    if not executable.is_file() or not _no_symlink_components(executable):
        raise RemoteWorkerError("the Windows system OpenSSH client is unavailable")
    return str(executable)


def _known_hosts_option(path: Path) -> str:
    value = path.as_posix()
    if any(ord(character) < 32 or character in {'"', "\\"} for character in value):
        raise RemoteWorkerError("pinned host-key path contains unsupported characters")
    # ssh parses -o using config-file tokenization, even when subprocess passes
    # a single argument. Quote a Windows owner directory containing spaces.
    return f'UserKnownHostsFile="{value}"'


@dataclass(frozen=True)
class RemoteWorkerConfig:
    identity_file: Path
    known_hosts_file: Path
    workspace_root: Path
    host: str = "127.0.0.1"
    port: int = DEFAULT_SSH_PORT
    ssh_user: str = "vmadmin"
    worker_path: str = DEFAULT_GUEST_WORKER
    profile_version: int = 0
    guest_workspace_root: str = GUEST_WORKSPACE_ROOT
    architecture: str = "aarch64"
    worker_user: str = "codex"
    expected_marker_sha256: str | None = None
    host_only_sentinel_path: str = GUEST_HOST_SENTINEL_PATH

    def __post_init__(self) -> None:
        if self.profile_version == 0 and (
            self.host,
            self.port,
            self.ssh_user,
            self.worker_path,
        ) != (
            "127.0.0.1",
            DEFAULT_SSH_PORT,
            "vmadmin",
            DEFAULT_GUEST_WORKER,
        ):
            raise RemoteWorkerError(
                "worker endpoint differs from the pinned loopback guest"
            )
        if self.profile_version == 0 and self.workspace_root != Path(DEFAULT_WORKSPACE):
            raise RemoteWorkerError(
                "remote worker workspace differs from the fixed taskflow root"
            )
        if type(self.profile_version) is not int or self.profile_version not in {0, 1}:
            raise RemoteWorkerError("worker profile version is unsupported")
        if self.profile_version == 0:
            if (
                self.guest_workspace_root != GUEST_WORKSPACE_ROOT
                or self.architecture != "aarch64"
                or self.worker_user != "codex"
                or self.expected_marker_sha256 is not None
                or self.host_only_sentinel_path != GUEST_HOST_SENTINEL_PATH
            ):
                raise RemoteWorkerError(
                    "legacy worker profile cannot override isolation settings"
                )
            return
        _validate_host(self.host)
        if (
            isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
        ):
            raise RemoteWorkerError("worker SSH port is invalid")
        if any(
            not isinstance(user, str) or not _USER.fullmatch(user) or user == "root"
            for user in (self.ssh_user, self.worker_user)
        ):
            raise RemoteWorkerError("worker profile requires named non-root users")
        if not isinstance(self.architecture, str) or self.architecture not in {
            "aarch64",
            "x86_64",
        }:
            raise RemoteWorkerError("worker architecture must be aarch64 or x86_64")
        _guest_path(self.guest_workspace_root, workspace=True)
        _guest_path(self.worker_path)
        if not self.worker_path.startswith("/usr/local/libexec/"):
            raise RemoteWorkerError(
                "worker executable must be installed below /usr/local/libexec"
            )
        _guest_path(self.host_only_sentinel_path)
        if not self.host_only_sentinel_path.startswith("/root/"):
            raise RemoteWorkerError(
                "host-only probe must be below the inaccessible /root directory"
            )
        if not isinstance(self.expected_marker_sha256, str) or not _HASH.fullmatch(
            self.expected_marker_sha256
        ):
            raise RemoteWorkerError(
                "versioned worker profile requires the pinned marker digest"
            )
        if not self.workspace_root.is_absolute() or not _no_symlink_components(
            self.workspace_root
        ):
            raise RemoteWorkerError(
                "worker workspace binding must be absolute and non-symlinked"
            )

    @classmethod
    def load(cls, config_path: str | os.PathLike[str]) -> "RemoteWorkerConfig":
        path = Path(config_path).expanduser()
        if not path.is_absolute() or not _no_symlink_components(path):
            raise RemoteWorkerError("worker configuration path is invalid")
        try:
            raw = json.loads(_read_profile_file(path, max_bytes=4096).decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RemoteWorkerError("worker configuration could not be loaded") from exc
        required = {"identity_file", "known_hosts_file", "workspace_root"}
        profile_fields = {
            "profile_version",
            "host",
            "port",
            "ssh_user",
            "worker_path",
            "guest_workspace_root",
            "architecture",
            "worker_user",
            "expected_marker_sha256",
            "host_only_sentinel_path",
        }
        if not isinstance(raw, dict) or set(raw) not in (
            required,
            required | profile_fields,
        ):
            raise RemoteWorkerError("worker configuration fields are invalid")
        if any(not isinstance(raw[field], str) or not raw[field] for field in required):
            raise RemoteWorkerError("worker paths must be non-empty strings")
        identity = Path(raw["identity_file"]).expanduser()
        known_hosts = Path(raw["known_hosts_file"]).expanduser()
        workspace = Path(raw["workspace_root"]).expanduser()
        if not all(
            item.is_absolute() and _no_symlink_components(item)
            for item in (identity, known_hosts, workspace)
        ):
            raise RemoteWorkerError("worker paths must be absolute and non-symlinked")
        if "profile_version" not in raw and workspace != Path(DEFAULT_WORKSPACE):
            raise RemoteWorkerError(
                "remote worker workspace differs from the fixed taskflow root"
            )
        try:
            private_key = _read_profile_file(identity, max_bytes=MAX_SSH_IDENTITY_BYTES)
        except OSError as exc:
            raise RemoteWorkerError(
                "SSH identity must be a bounded private, owner-only file"
            ) from exc
        if not private_key:
            raise RemoteWorkerError("SSH identity file is empty")
        try:
            pins = _read_profile_file(
                known_hosts, max_bytes=MAX_KNOWN_HOSTS_BYTES, public_pins=True
            )
        except OSError as exc:
            raise RemoteWorkerError(
                "pinned guest host keys could not be loaded"
            ) from exc
        if not pins:
            raise RemoteWorkerError("pinned guest host key is missing")
        _known_hosts_option(known_hosts)
        return cls(
            identity_file=identity,
            known_hosts_file=known_hosts,
            workspace_root=workspace,
            **{name: raw[name] for name in profile_fields if name in raw},
        )


def worker_profile_fingerprint(config: RemoteWorkerConfig) -> str:
    """Hash the complete owner-controlled transport identity without exposing it.

    Credential and host-pin bytes are read through the bounded private-file
    boundary each time. Neither their bytes nor their individual digests are
    returned, logged, or persisted; only this versioned aggregate is public.
    """
    if not isinstance(config, RemoteWorkerConfig):
        raise RemoteWorkerError("worker profile binding requires a validated profile")
    for path in (config.identity_file, config.known_hosts_file, config.workspace_root):
        if not path.is_absolute() or not _no_symlink_components(path):
            raise RemoteWorkerError("worker profile binding path is invalid")
    try:
        identity = _read_profile_file(
            config.identity_file, max_bytes=MAX_SSH_IDENTITY_BYTES
        )
        pins = _read_profile_file(
            config.known_hosts_file,
            max_bytes=MAX_KNOWN_HOSTS_BYTES,
            public_pins=True,
        )
    except OSError as exc:
        raise RemoteWorkerError(
            "worker profile identity could not be verified"
        ) from exc
    if not identity or not pins:
        raise RemoteWorkerError("worker profile identity is empty")
    try:
        host = ipaddress.ip_address(config.host).compressed
    except ValueError:
        host = config.host.lower()
    payload = {
        "format": "thozha-worker-profile-v1",
        "profile_version": config.profile_version,
        "host": host,
        "port": config.port,
        "ssh_user": config.ssh_user,
        "worker_path": config.worker_path,
        "guest_workspace_root": config.guest_workspace_root,
        "architecture": config.architecture,
        "worker_user": config.worker_user,
        "expected_marker_sha256": config.expected_marker_sha256,
        "host_only_sentinel_path": config.host_only_sentinel_path,
        "identity_sha256": hashlib.sha256(identity).hexdigest(),
        "known_hosts_sha256": hashlib.sha256(pins).hexdigest(),
        **{
            name: os.path.normcase(os.path.normpath(str(getattr(config, name))))
            for name in ("identity_file", "known_hosts_file", "workspace_root")
        },
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class RemoteMcpWorkerClient:
    """One-shot MCP JSON-RPC over pinned SSH, with tool arguments on stdin."""

    def __init__(
        self,
        config: RemoteWorkerConfig,
        *,
        runner: Callable[..., Any] | None = None,
        process_factory: Callable[..., Any] = subprocess.Popen,
        task_id: str,
        trace_id: str | None = None,
        read_only: bool = False,
        source_digest: str | None = None,
        source_paths: list[str] | tuple[str, ...] | None = None,
        require_task_isolation: bool = False,
        profile_guard: Callable[[str, bool], None] | None = None,
    ):
        if not re.fullmatch(r"[0-9a-f]{32}", task_id):
            raise RemoteWorkerError("VM worker requires a supervisor-bound task ID")
        self.config = config
        self.runner = runner
        self.process_factory = process_factory
        self.task_id = task_id
        if profile_guard is not None and not callable(profile_guard):
            raise RemoteWorkerError("worker profile guard is invalid")
        self.profile_guard = profile_guard
        if not isinstance(read_only, bool) or not isinstance(
            require_task_isolation, bool
        ):
            raise RemoteWorkerError("worker isolation profile flag is invalid")
        self.read_only = read_only
        self.require_task_isolation = (
            require_task_isolation or read_only or config.profile_version == 1
        )
        self.source_digest = source_digest
        if source_paths is not None and (
            not isinstance(source_paths, (list, tuple))
            or any(not isinstance(path, str) for path in source_paths)
        ):
            raise RemoteWorkerError(
                "verification source paths must be a list of relative paths"
            )
        self.source_paths = tuple(sorted(source_paths or ()))
        if read_only:
            if (
                not isinstance(source_digest, str)
                or not _HASH.fullmatch(source_digest)
                or not 1 <= len(self.source_paths) <= MAX_FILES
                or len(set(self.source_paths)) != len(self.source_paths)
            ):
                raise RemoteWorkerError(
                    "verification requires a complete bound source manifest"
                )
            for path in self.source_paths:
                parts = _relative_parts(path)
                if path == "preflight-sentinel.txt" or any(
                    part.startswith(".") for part in parts
                ):
                    raise RemoteWorkerError(
                        "verification source paths include reserved files"
                    )
        elif source_digest is not None or source_paths is not None:
            raise RemoteWorkerError(
                "source verification bounds require the read-only profile"
            )
        self.trace_id = (
            trace_id
            if isinstance(trace_id, str) and re.fullmatch(r"[0-9a-f]{12}", trace_id)
            else hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:12]
        )

    def _check_profile(self, *, cleanup: bool = False) -> None:
        if self.profile_guard is not None:
            self.profile_guard(worker_profile_fingerprint(self.config), cleanup)

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout_s: int = 60,
        cancel_event: Event | None = None,
    ) -> dict[str, Any]:
        call_started_ns = time.perf_counter_ns()
        safe_name = (
            name
            if isinstance(name, str) and re.fullmatch(r"[a-z_]{1,40}", name)
            else "invalid"
        )
        PERF_LOGGER.info(
            "perf trace=%s event=vm_rpc_started wall_ms=%d mono_ns=%d "
            "task_id=%s operation=%s",
            self.trace_id,
            int(time.time() * 1000),
            call_started_ns,
            self.task_id[:8],
            safe_name,
        )
        if name not in {
            "list_project_files",
            "read_project_file",
            "write_project_file",
            "run_project_tests",
            "workspace_manifest",
            "read_artifact",
            "execution_context",
        }:
            raise RemoteWorkerError("remote worker operation is not allowlisted")
        if not isinstance(arguments, dict):
            raise RemoteWorkerError("remote worker arguments must be an object")
        if self.read_only:
            if name == "write_project_file":
                raise RemoteWorkerError(
                    "verification workers cannot write source files"
                )
            if (
                name in {"read_project_file", "read_artifact"}
                and arguments.get("path") not in self.source_paths
            ):
                raise RemoteWorkerError(
                    "verification read is outside the bound source manifest"
                )
            if name == "run_project_tests":
                if arguments != {"command": "unittest-tests"}:
                    raise RemoteWorkerError(
                        "verification accepts only the fixed test command"
                    )
                arguments = {
                    **arguments,
                    "source_digest": self.source_digest,
                    "source_paths": list(self.source_paths),
                }
        if not isinstance(timeout_s, int) or timeout_s < 1 or timeout_s > 600:
            raise RemoteWorkerError(
                "remote worker timeout is outside the allowed range"
            )
        initialize = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "jarvis-host-bridge", "version": "1"},
            },
        }
        initialized = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }
        call = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments, "task_id": self.task_id},
        }
        payload = (
            "\n".join(
                json.dumps(item, separators=(",", ":"), ensure_ascii=False)
                for item in (initialize, initialized, call)
            )
            + "\n"
        )
        if len(payload.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise RemoteWorkerError("remote worker request exceeds the size limit")

        self._check_profile()
        unit = "jarvis-dev-" + self.task_id
        workspace = f"{self.config.guest_workspace_root}/.tasks/{self.task_id}"
        self.guest_workspace = workspace
        if self.runner is None:
            self._ensure_guest_task_workspace(workspace)
        writable_workspace = workspace + "/.tmp" if self.read_only else workspace
        remote_args = [
            "sudo",
            "-n",
            "systemd-run",
            "--quiet",
            "--wait",
            "--pipe",
            "--collect",
            f"--unit={unit}",
            f"--property=User={self.config.worker_user}",
            f"--property=Group={self.config.worker_user}",
            f"--property=WorkingDirectory={workspace}",
            f"--property=Environment=HOME={workspace}",
            f"--property=Environment=TMPDIR={workspace}/.tmp",
            "--property=Environment=CODEX_HOME=/var/empty",
            f"--property=Environment=JARVIS_DEV_WORKSPACE_ROOT={workspace}",
            f"--property=Environment=JARVIS_DEV_WORKER_USER={self.config.worker_user}",
            f"--property=Environment=JARVIS_DEV_TASK_ID={self.task_id}",
            "--property=Environment=JARVIS_DEV_HOST_SENTINEL="
            f"{self.config.host_only_sentinel_path}",
            f"--property=Environment=JARVIS_DEV_READ_ONLY={int(self.read_only)}",
            "--property=Environment=JARVIS_DEV_REQUIRE_TASK_ISOLATION="
            f"{int(self.require_task_isolation)}",
            "--property=Environment=JARVIS_DEV_SOURCE_DIGEST="
            f"{self.source_digest or ''}",
            "--property=Environment=PYTHONDONTWRITEBYTECODE=1",
            "--property=Environment=PYTHONNOUSERSITE=1",
            "--property=Environment=PYTHONPATH=",
            "--property=UMask=0022",
            "--property=ProtectSystem=strict",
            # A read-only host tree still leaks sibling files to the shared
            # worker UID. Hide all project roots, then bind only this task.
            "--property=TemporaryFileSystem=/workspace:ro",
            f"--property=ReadWritePaths={writable_workspace}",
            "--property=ProtectHome=true",
            "--property=NoNewPrivileges=true",
            "--property=CapabilityBoundingSet=",
            "--property=AmbientCapabilities=",
            "--property=PrivateDevices=true",
            "--property=PrivateIPC=true",
            "--property=ProtectKernelTunables=true",
            "--property=ProtectKernelModules=true",
            "--property=ProtectControlGroups=true",
            "--property=ProtectKernelLogs=true",
            "--property=ProtectClock=true",
            "--property=RestrictSUIDSGID=true",
            "--property=LockPersonality=true",
            "--property=MemoryDenyWriteExecute=true",
            "--property=ProtectProc=invisible",
            "--property=ProcSubset=pid",
            "--property=TasksMax=128",
            "--property=MemoryMax=2G",
            "--property=CPUQuota=200%",
            f"--property=RuntimeMaxSec={max(30, min(600, timeout_s))}",
            "--property=PrivateNetwork=true",
            "--property=RestrictAddressFamilies=AF_UNIX",
            "--property=SystemCallFilter=~@debug @mount process_vm_readv "
            "process_vm_writev kcmp",
            "--property=InaccessiblePaths=-/Users /etc /home /root /var/log "
            "-/var/lib/private /tmp /var/tmp /mnt /media /proc",
            "/usr/bin/python3",
            self.config.worker_path,
        ]
        if self.read_only:
            remote_args.insert(-2, f"--property=ReadOnlyPaths={workspace}")
            remote_args.insert(-2, f"--property=BindReadOnlyPaths={workspace}")
            remote_args.insert(-2, f"--property=BindPaths={workspace}/.tmp")
        else:
            remote_args.insert(-2, f"--property=BindPaths={workspace}")
        remote_command = shlex.join(remote_args)
        argv = [
            _ssh_executable(),
            "-T",
            "-F",
            "/dev/null",
            "-p",
            str(self.config.port),
            "-i",
            str(self.config.identity_file),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "IdentityAgent=none",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            _known_hosts_option(self.config.known_hosts_file),
            "-o",
            "ConnectTimeout=5",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=2",
            f"{self.config.ssh_user}@{self.config.host}",
            remote_command,
        ]
        if self.runner is not None:
            try:
                proc = self.runner(
                    argv,
                    input=payload,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s + 15,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                self._stop_guest_unit(unit)
                raise RemoteWorkerError("isolated worker operation timed out") from exc
            except OSError as exc:
                raise RemoteWorkerError(
                    "isolated worker transport could not start"
                ) from exc
            if proc.returncode != 0:
                raise RemoteWorkerError("isolated worker transport or operation failed")
            stdout = proc.stdout
        else:
            try:
                proc = self.process_factory(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as exc:
                raise RemoteWorkerError(
                    "isolated worker transport could not start"
                ) from exc
            deadline = time.monotonic() + timeout_s + 15
            try:
                try:
                    stdout, _stderr = proc.communicate(
                        payload.encode("utf-8"), timeout=min(0.25, timeout_s + 15)
                    )
                except subprocess.TimeoutExpired:
                    stdout = b""
                    while proc.poll() is None:
                        if cancel_event is not None and cancel_event.is_set():
                            self._stop_guest_unit(unit)
                            proc.terminate()
                            try:
                                proc.communicate(timeout=2)
                            except subprocess.TimeoutExpired:
                                proc.kill()
                                proc.communicate()
                            raise RemoteWorkerError(
                                "isolated worker operation was cancelled"
                            )
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            self._stop_guest_unit(unit)
                            proc.terminate()
                            try:
                                proc.communicate(timeout=2)
                            except subprocess.TimeoutExpired:
                                proc.kill()
                                proc.communicate()
                            raise RemoteWorkerError(
                                "isolated worker operation timed out"
                            )
                        try:
                            stdout, _stderr = proc.communicate(
                                timeout=min(0.25, remaining)
                            )
                        except subprocess.TimeoutExpired as exc:
                            if exc.output:
                                stdout = exc.output
                    if proc.returncode not in {0, None}:
                        raise RemoteWorkerError(
                            "isolated worker transport or operation failed"
                        )
            except RemoteWorkerError:
                raise
            except (BrokenPipeError, OSError) as exc:
                self._stop_guest_unit(unit)
                raise RemoteWorkerError("isolated worker transport failed") from exc
            if len(stdout or b"") > MAX_MESSAGE_BYTES:
                self._stop_guest_unit(unit)
                raise RemoteWorkerError(
                    "isolated worker response exceeds the size limit"
                )
            stdout = (stdout or b"").decode("utf-8", "replace")
        messages: list[dict[str, Any]] = []
        for line in stdout.splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                messages.append(value)
        result = next(
            (message.get("result") for message in messages if message.get("id") == 2),
            None,
        )
        if not isinstance(result, dict):
            raise RemoteWorkerError("isolated MCP worker returned no tool result")
        if result.get("isError"):
            text = next(
                (
                    item.get("text")
                    for item in result.get("content", [])
                    if isinstance(item, dict)
                ),
                "",
            )
            raise RemoteWorkerError(
                str(text or "isolated worker refused the operation")[:300]
            )
        structured = result.get("structuredContent")
        if not isinstance(structured, dict):
            raise RemoteWorkerError("isolated worker response was malformed")
        self._check_profile()
        PERF_LOGGER.info(
            "perf trace=%s event=vm_rpc_completed wall_ms=%d mono_ns=%d "
            "elapsed_ms=%.3f task_id=%s operation=%s",
            self.trace_id,
            int(time.time() * 1000),
            time.perf_counter_ns(),
            (time.perf_counter_ns() - call_started_ns) / 1_000_000,
            self.task_id[:8],
            safe_name,
        )
        return structured

    def _ensure_guest_task_workspace(self, workspace: str) -> None:
        """Create only this task's private project directory in the pinned guest."""
        self._check_profile()
        if workspace != f"{self.config.guest_workspace_root}/.tasks/{self.task_id}":
            raise RemoteWorkerError("guest workspace identity is invalid")
        remote_command = (
            shlex.join(
                [
                    "sudo",
                    "-n",
                    "install",
                    "-d",
                    "-o",
                    self.config.worker_user,
                    "-g",
                    self.config.worker_user,
                    "-m",
                    "0700",
                    workspace,
                    f"{workspace}/.tmp",
                ]
            )
            + " && "
            + shlex.join(
                [
                    "sudo",
                    "-n",
                    "install",
                    "-o",
                    self.config.worker_user,
                    "-g",
                    self.config.worker_user,
                    "-m",
                    "0600",
                    f"{self.config.guest_workspace_root}/preflight-sentinel.txt",
                    f"{workspace}/preflight-sentinel.txt",
                ]
            )
        )
        if self.config.profile_version == 1 or self.read_only:
            remote_command = shlex.join(
                [
                    "sudo",
                    "-n",
                    "/usr/bin/python3",
                    self.config.worker_path,
                    "--prepare-workspace",
                    self.config.guest_workspace_root,
                    self.task_id,
                    self.config.worker_user,
                ]
            )
        argv = [
            _ssh_executable(),
            "-T",
            "-F",
            "/dev/null",
            "-p",
            str(self.config.port),
            "-i",
            str(self.config.identity_file),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "IdentityAgent=none",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            _known_hosts_option(self.config.known_hosts_file),
            "-o",
            "ConnectTimeout=5",
            f"{self.config.ssh_user}@{self.config.host}",
            remote_command,
        ]
        try:
            result = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=12,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RemoteWorkerError(
                "task-scoped guest workspace could not be prepared"
            ) from exc
        if result.returncode != 0:
            raise RemoteWorkerError("task-scoped guest workspace could not be prepared")

    def cleanup_task_workspace(self) -> None:
        """Remove only this task's directory beneath the pinned guest root."""
        self._check_profile(cleanup=True)
        workspace = f"{self.config.guest_workspace_root}/.tasks/{self.task_id}"
        remote_command = shlex.join(["sudo", "-n", "rm", "-rf", "--", workspace])
        argv = [
            _ssh_executable(),
            "-T",
            "-F",
            "/dev/null",
            "-p",
            str(self.config.port),
            "-i",
            str(self.config.identity_file),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "IdentityAgent=none",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            _known_hosts_option(self.config.known_hosts_file),
            "-o",
            "ConnectTimeout=5",
            f"{self.config.ssh_user}@{self.config.host}",
            remote_command,
        ]
        try:
            result = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=12,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RemoteWorkerError(
                "task-scoped guest workspace cleanup failed"
            ) from exc
        if result.returncode != 0:
            raise RemoteWorkerError("task-scoped guest workspace cleanup failed")
        self._check_profile(cleanup=True)

    def cancel_task(self) -> None:
        """Stop the task's active guest unit, then remove only its scoped directory."""
        self._check_profile(cleanup=True)
        self._stop_guest_unit("jarvis-dev-" + self.task_id)
        self.cleanup_task_workspace()
        self._check_profile(cleanup=True)

    def _stop_guest_unit(self, unit: str) -> None:
        if not re.fullmatch(r"jarvis-dev-[0-9a-f]{16}|jarvis-dev-[0-9a-f]{32}", unit):
            raise RemoteWorkerError("task-scoped guest unit identity is invalid")

        def systemctl(*arguments: str) -> subprocess.CompletedProcess[bytes]:
            self._check_profile(cleanup=True)
            argv = [
                _ssh_executable(),
                "-T",
                "-F",
                "/dev/null",
                "-p",
                str(self.config.port),
                "-i",
                str(self.config.identity_file),
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "IdentityAgent=none",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                _known_hosts_option(self.config.known_hosts_file),
                "-o",
                "ConnectTimeout=5",
                f"{self.config.ssh_user}@{self.config.host}",
                shlex.join(["sudo", "-n", "systemctl", *arguments, unit]),
            ]
            try:
                result = subprocess.run(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=8,
                    check=False,
                )
                self._check_profile(cleanup=True)
                return result
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise RemoteWorkerError(
                    "task-scoped guest unit state could not be confirmed"
                ) from exc

        # systemctl is-active uses 0 for active, 3 for inactive, and 4 for an
        # unknown unit. Anything else means the remote state is indeterminate;
        # do not remove the workspace while a worker might still be running.
        before = systemctl("is-active", "--quiet")
        if before.returncode in {3, 4}:
            return
        if before.returncode != 0:
            raise RemoteWorkerError(
                "task-scoped guest unit state could not be confirmed"
            )

        stopped = systemctl("stop")
        if stopped.returncode != 0:
            raise RemoteWorkerError("task-scoped guest unit did not stop successfully")

        after = systemctl("is-active", "--quiet")
        if after.returncode not in {3, 4}:
            raise RemoteWorkerError("task-scoped guest unit is still active after stop")


class RemoteWorkspace:
    """Workspace-compatible facade whose data operations execute only in the guest."""

    is_remote = True

    def __init__(self, root: Path, client: RemoteMcpWorkerClient):
        self.root = root
        self.client = client

    def resolve(
        self, relative: str, *, for_write: bool = False, must_exist: bool = False
    ) -> Path:
        if not isinstance(relative, str) or not relative or len(relative) > 240:
            raise RemoteWorkerError("workspace path is empty or too long")
        if "\x00" in relative or "\\" in relative or relative.startswith(("/", "~")):
            raise RemoteWorkerError("workspace path must be relative")
        parts = relative.split("/")
        if any(
            part in {"", ".", ".."} or not _SEGMENT.fullmatch(part) for part in parts
        ):
            raise RemoteWorkerError("workspace path has a disallowed segment")
        result = self.root.joinpath(*parts)
        return result

    def list_dir(self, relative: str = ".") -> list[str]:
        response = self.client.call_tool("list_project_files", {"dir": relative})
        entries = response.get("entries")
        if not isinstance(entries, list) or any(
            not isinstance(item, str) for item in entries
        ):
            raise RemoteWorkerError(
                "isolated worker returned an invalid directory listing"
            )
        return entries

    def read_text(self, relative: str) -> str:
        response = self.client.call_tool("read_project_file", {"path": relative})
        value = response.get("text")
        if not isinstance(value, str):
            raise RemoteWorkerError("isolated worker returned invalid text")
        return value

    def read_bytes(self, relative: str, *, max_bytes: int = MAX_FILE_BYTES) -> bytes:
        response = self.client.call_tool(
            "read_artifact", {"path": relative, "max_bytes": max_bytes}
        )
        encoded = response.get("base64")
        if not isinstance(encoded, str):
            raise RemoteWorkerError("isolated worker returned invalid artifact bytes")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise RemoteWorkerError("isolated worker returned invalid base64") from exc
        if (
            len(data) > max_bytes
            or response.get("bytes") != len(data)
            or response.get("sha256") != hashlib.sha256(data).hexdigest()
        ):
            raise RemoteWorkerError(
                "isolated artifact response failed integrity or size validation"
            )
        return data

    def write_text(
        self, relative: str, content: str, *, expected_sha256: str | None = None
    ) -> dict[str, Any]:
        data = content.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            raise RemoteWorkerError("workspace write digest changed before dispatch")
        response = self.client.call_tool(
            "write_project_file",
            {
                "path": relative,
                "content": content,
                "content_sha256": digest,
                "size": len(data),
            },
            timeout_s=60,
        )
        if (
            response.get("sha256") != digest
            or response.get("bytes") != len(data)
            or response.get("path") != relative
        ):
            raise RemoteWorkerError(
                "isolated worker write receipt did not match the request"
            )
        return response

    def stage_snapshot(
        self, files: dict[str, bytes], expected_manifest: dict[str, str]
    ) -> dict[str, Any]:
        """Transfer an owner-approved snapshot after verifying its per-file hashes."""
        if getattr(self.client, "read_only", False):
            if (
                set(files) != set(self.client.source_paths)
                or set(expected_manifest) != set(self.client.source_paths)
                or source_manifest_sha256(expected_manifest)
                != self.client.source_digest
            ):
                raise RemoteWorkerError(
                    "verification staging differs from the sealed candidate"
                )
            # Trusted snapshot setup is separate from model-facing verification
            # RPC. The copied bytes must match the supervisor-bound manifest.
            # Both setup and execution use the same per-task systemd unit name,
            # so a verifier cannot run concurrently with a setup operation.
            setup = RemoteMcpWorkerClient(
                self.client.config,
                runner=self.client.runner,
                process_factory=self.client.process_factory,
                task_id=self.client.task_id,
                trace_id=self.client.trace_id,
                require_task_isolation=self.client.require_task_isolation,
                profile_guard=self.client.profile_guard,
            )
            result = RemoteWorkspace(self.root, setup).stage_snapshot(
                files, expected_manifest
            )
            return {**result, "source_digest": self.client.source_digest}
        if not isinstance(files, dict) or not files or len(files) > MAX_FILES:
            raise RemoteWorkerError("approved workspace snapshot is malformed")
        total = 0
        validated: list[tuple[str, str, str, int]] = []
        for relative, data in sorted(files.items()):
            if not isinstance(data, bytes):
                raise RemoteWorkerError(
                    "approved workspace snapshot contains invalid bytes"
                )
            parts = _relative_parts(relative)
            if relative == "preflight-sentinel.txt" or any(
                part.startswith(".") for part in parts
            ):
                raise RemoteWorkerError(
                    "hidden files and Git metadata cannot be staged"
                )
            total += len(data)
            digest = hashlib.sha256(data).hexdigest()
            if (
                total > MAX_TOTAL_BYTES
                or len(data) > MAX_FILE_BYTES
                or expected_manifest.get(relative) != digest
            ):
                raise RemoteWorkerError(
                    "approved workspace snapshot failed integrity or size validation"
                )
            try:
                content = data.decode("utf-8", "strict")
            except UnicodeDecodeError as exc:
                raise RemoteWorkerError(
                    "binary files cannot be staged into the text workspace"
                ) from exc
            validated.append((relative, content, digest, len(data)))
        try:
            for relative, content, digest, size in validated:
                receipt = self.client.call_tool(
                    "write_project_file",
                    {
                        "path": relative,
                        "content": content,
                        "content_sha256": digest,
                        "size": size,
                    },
                    timeout_s=60,
                )
                if (
                    receipt.get("path") != relative
                    or receipt.get("sha256") != digest
                    or receipt.get("bytes") != size
                ):
                    raise RemoteWorkerError(
                        "guest staging receipt failed integrity validation"
                    )
        except Exception:
            self.client.cleanup_task_workspace()
            raise
        return {"files": len(files), "total_bytes": total}

    def run_tests(self) -> dict[str, Any]:
        result = self.client.call_tool(
            "run_project_tests", {"command": "unittest-tests"}, timeout_s=300
        )
        output = str(result.get("output") or "")
        if (
            type(result.get("returncode")) is not int
            and result.get("returncode") is not None
            or not isinstance(result.get("timed_out"), bool)
            or not isinstance(result.get("duration_s"), (int, float))
            or len(output) > MAX_OUTPUT_CHARS
        ):
            raise RemoteWorkerError("isolated test result was malformed")
        completion = _validated_runner_receipt(result.get("runner_receipt"))
        result.update(
            {
                "runner_receipt": completion,
                "runner_completed": completion is not None,
                "runner_protocol": completion["protocol"] if completion else None,
                **{key: completion[key] if completion else 0 for key in _RUNNER_COUNTS},
                "passed": type(result.get("returncode")) is int
                and result.get("returncode") == 0
                and result.get("timed_out") is False
                and completion is not None
                and completion["tests_ran"] > completion["skipped"]
                and completion["successful"] is True,
            }
        )
        if completion is None:
            result["runner_error"] = "unittest_completion_unverified"
        if getattr(self.client, "read_only", False):
            if (
                result.get("source_digest") != self.client.source_digest
                or result.get("source_digest_before") != self.client.source_digest
                or result.get("source_digest_after") != self.client.source_digest
                or result.get("source_unchanged") is not True
                or result.get("source_read_only") is not True
            ):
                result["passed"] = False
                result["verification_error"] = "candidate_integrity_unverified"
            result["verification_profile"] = True
        if getattr(self.client, "require_task_isolation", False) and (
            result.get("task_namespace_isolated") is not True
            or result.get("proc_access_denied") is not True
        ):
            result["passed"] = False
            result["isolation_error"] = "task_namespace_unverified"
        return result

    def manifest(self, paths: list[str] | None = None) -> dict[str, Any]:
        return self.client.call_tool(
            "workspace_manifest", {"paths": paths or []}, timeout_s=60
        )

    def manifest_sha256(self) -> str:
        value = self.manifest()
        digest = value.get("manifest_sha256")
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            raise RemoteWorkerError("isolated worker manifest digest is invalid")
        return digest

    def execution_context(self) -> dict[str, Any]:
        response = self.client.call_tool("execution_context", {}, timeout_s=30)
        config = getattr(self.client, "config", None)
        expected_architecture = getattr(config, "architecture", "aarch64")
        architecture = {"arm64": "aarch64", "amd64": "x86_64"}.get(
            response.get("architecture"), response.get("architecture")
        )
        if response.get("os") != "Linux" or architecture != expected_architecture:
            raise RemoteWorkerError(
                "worker execution context is not the approved Linux architecture"
            )
        if response.get("cwd") != getattr(
            self.client, "guest_workspace", GUEST_WORKSPACE_ROOT
        ):
            raise RemoteWorkerError(
                "worker current directory is outside the approved workspace"
            )
        if response.get("task_id") != self.client.task_id:
            raise RemoteWorkerError(
                "worker execution context returned a different task identity"
            )
        if response.get("username") != getattr(
            config, "worker_user", "codex"
        ) or response.get("uid") in {0, None}:
            raise RemoteWorkerError(
                "worker process is not running as the restricted guest user"
            )
        if response.get("host_only_marker_visible") is not False:
            raise RemoteWorkerError(
                "synthetic host-only marker is visible inside the guest"
            )
        if response.get("host_only_marker_access") != "denied":
            raise RemoteWorkerError(
                "synthetic host-only marker path was not denied by the guest sandbox"
            )
        expected_marker = getattr(config, "expected_marker_sha256", None)
        if expected_marker is not None and (
            not isinstance(response.get("vm_marker"), str)
            or hashlib.sha256(response["vm_marker"].encode("utf-8")).hexdigest()
            != expected_marker
        ):
            raise RemoteWorkerError(
                "worker marker differs from the administrator-pinned profile"
            )
        if getattr(self.client, "require_task_isolation", False) and (
            response.get("task_namespace_isolated") is not True
            or response.get("proc_access_denied") is not True
        ):
            raise RemoteWorkerError(
                "worker task and process namespaces are not isolated"
            )
        if getattr(self.client, "read_only", False) and (
            response.get("source_read_only") is not True
            or response.get("temporary_directory_writable") is not True
            or response.get("source_digest") != self.client.source_digest
        ):
            raise RemoteWorkerError(
                "verification worker read-only mounts are not established"
            )
        return response


def _relative_parts(path: Any) -> list[str]:
    if not isinstance(path, str) or not path or len(path) > 240:
        raise ValueError("workspace path is empty or too long")
    if "\x00" in path or "\\" in path or path.startswith(("/", "~")):
        raise ValueError("workspace path must be relative")
    parts = path.split("/")
    if any(part in {"", ".", ".."} or not _SEGMENT.fullmatch(part) for part in parts):
        raise ValueError("workspace path has a disallowed segment")
    return parts


class GuestWorkspace:
    def __init__(
        self,
        root: Path,
        *,
        read_only: bool = False,
        source_digest: str | None = None,
        require_task_isolation: bool = False,
    ):
        if not root.is_absolute() or not root.is_dir() or _has_symlink_component(root):
            raise ValueError("fixed task workspace is unavailable")
        self.root = root.resolve(strict=True)
        self.read_only = read_only
        self.source_digest = source_digest
        self.require_task_isolation = require_task_isolation
        if read_only and (
            not isinstance(source_digest, str) or not _HASH.fullmatch(source_digest)
        ):
            raise ValueError(
                "read-only worker requires a supervisor-bound source digest"
            )
        self._dir_flags = (
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        )

    def _open_directory(self, parts: list[str], *, create: bool = False) -> int:
        """Use directory descriptors to prevent symlink escapes from the root."""
        fd = os.open(self.root, self._dir_flags)
        try:
            for part in parts:
                try:
                    child = os.open(part, self._dir_flags, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    child = os.open(part, self._dir_flags, dir_fd=fd)
                except OSError as exc:
                    if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                        raise ValueError(
                            "workspace path contains a symlink or non-directory"
                        ) from exc
                    raise
                os.close(fd)
                fd = child
            return fd
        except Exception:
            os.close(fd)
            raise

    @staticmethod
    def _read_fd(fd: int, max_bytes: int) -> bytes:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise ValueError("workspace file exceeds the read limit")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > max_bytes:
            raise ValueError("workspace file exceeds the read limit")
        return data

    def resolve(self, relative: Any, *, for_write: bool = False) -> Path:
        parts = _relative_parts(relative)
        parent_fd = self._open_directory(parts[:-1], create=for_write)
        try:
            try:
                info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                if for_write:
                    return self.root.joinpath(*parts)
                raise FileNotFoundError("workspace file was not found")
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("symbolic links are not allowed")
            if for_write and not stat.S_ISREG(info.st_mode):
                raise ValueError("write target is not a regular file")
            if not for_write and not stat.S_ISREG(info.st_mode):
                raise FileNotFoundError("workspace file was not found")
            return self.root.joinpath(*parts)
        finally:
            os.close(parent_fd)

    def list_dir(self, relative: str = ".") -> list[str]:
        parts = [] if relative in {"", "."} else _relative_parts(relative)
        fd = self._open_directory(parts)
        try:
            entries = []
            for name in sorted(os.listdir(fd)):
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(info.st_mode):
                    continue
                entries.append(name + ("/" if stat.S_ISDIR(info.st_mode) else ""))
            return entries[:500]
        finally:
            os.close(fd)

    def read_bytes(self, relative: str, max_bytes: int = MAX_FILE_BYTES) -> bytes:
        if (
            not isinstance(max_bytes, int)
            or max_bytes < 0
            or max_bytes > MAX_FILE_BYTES
        ):
            raise ValueError("invalid read size limit")
        parts = _relative_parts(relative)
        parent_fd = self._open_directory(parts[:-1])
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(parts[-1], flags, dir_fd=parent_fd)
        try:
            return self._read_fd(fd, max_bytes)
        finally:
            os.close(fd)
            os.close(parent_fd)

    def read_text(self, relative: str) -> str:
        return self.read_bytes(relative).decode("utf-8", "strict")

    def write_text(
        self, relative: str, content: str, expected_sha256: str, size: int
    ) -> dict[str, Any]:
        if self.read_only:
            raise PermissionError("verification workers cannot write project files")
        data = content.encode("utf-8")
        if (
            "\x00" in content
            or len(data) > MAX_FILE_BYTES
            or size != len(data)
            or hashlib.sha256(data).hexdigest() != expected_sha256
        ):
            raise ValueError("workspace write payload failed validation")
        parts = _relative_parts(relative)
        parent_fd = self._open_directory(parts[:-1], create=True)
        target_name = parts[-1]
        try:
            try:
                existing = os.stat(target_name, dir_fd=parent_fd, follow_symlinks=False)
                if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
                    raise ValueError("write target is not a regular file")
            except FileNotFoundError:
                pass
            temp_name = f".jarvis-write-{uuid.uuid4().hex}.tmp"
            fd = os.open(
                temp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=parent_fd,
            )
        except Exception:
            os.close(parent_fd)
            raise
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                existing = os.stat(target_name, dir_fd=parent_fd, follow_symlinks=False)
                if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
                    raise ValueError("write target is not a regular file")
            except FileNotFoundError:
                pass
            os.replace(
                temp_name, target_name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd
            )
            os.fsync(parent_fd)
        finally:
            try:
                os.unlink(temp_name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
            os.close(parent_fd)
        return {"path": relative, "bytes": len(data), "sha256": expected_sha256}

    def manifest(self, paths: list[str] | None = None) -> dict[str, Any]:
        if paths:
            selected = sorted(set(paths))
        else:
            selected = []

            def collect(relative_parts: list[str]) -> None:
                fd = self._open_directory(relative_parts)
                try:
                    for name in sorted(os.listdir(fd)):
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode):
                            raise ValueError(
                                "workspace manifests refuse symbolic links"
                            )
                        child = relative_parts + [name]
                        if stat.S_ISDIR(info.st_mode):
                            collect(child)
                        elif stat.S_ISREG(info.st_mode):
                            selected.append("/".join(child))
                        if len(selected) > MAX_FILES:
                            raise ValueError("workspace has too many files")
                finally:
                    os.close(fd)

            collect([])
        if len(selected) > MAX_FILES:
            raise ValueError("workspace has too many files")
        files = []
        total = 0
        digest = hashlib.sha256()
        for relative in selected:
            data = self.read_bytes(relative)
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                raise ValueError("workspace manifest exceeds the size limit")
            file_hash = hashlib.sha256(data).hexdigest()
            files.append({"path": relative, "bytes": len(data), "sha256": file_hash})
            digest.update(relative.encode("utf-8") + b"\x00" + bytes.fromhex(file_hash))
        return {
            "files": files,
            "total_bytes": total,
            "manifest_sha256": digest.hexdigest(),
        }

    def execution_context(self) -> dict[str, Any]:
        marker = self.read_text("preflight-sentinel.txt")
        if len(marker.encode("utf-8")) > 128:
            raise ValueError("worker marker exceeds the pinned context limit")
        try:
            Path(
                os.environ.get("JARVIS_DEV_HOST_SENTINEL", GUEST_HOST_SENTINEL_PATH)
            ).stat()
            host_marker_visible = True
            host_marker_access = "visible"
        except PermissionError:
            host_marker_visible = False
            host_marker_access = "denied"
        except FileNotFoundError:
            host_marker_visible = False
            host_marker_access = "not_present"
        return {
            "os": platform.system(),
            "architecture": platform.machine(),
            "cwd": os.getcwd(),
            "uid": os.geteuid(),
            "pid": os.getpid(),
            "username": os.environ.get("JARVIS_DEV_WORKER_USER", ""),
            "vm_marker": marker,
            "host_only_marker_visible": host_marker_visible,
            "host_only_marker_access": host_marker_access,
            "source_read_only": bool(os.statvfs(self.root).f_flag & os.ST_RDONLY),
            "temporary_directory_writable": (
                (self.root / ".tmp").is_dir()
                and not bool(os.statvfs(self.root / ".tmp").f_flag & os.ST_RDONLY)
            ),
            "source_digest": self.source_digest,
            **self._task_isolation_context(),
        }

    def _task_isolation_context(self) -> dict[str, bool]:
        """Check the private task mount and denied /proc, not just profile flags."""
        isolated = False
        try:
            parent = self.root.parent
            isolated = bool(
                parent.name == ".tasks"
                and re.fullmatch(r"[0-9a-f]{32}", self.root.name)
                and os.statvfs(parent).f_flag & os.ST_RDONLY
                and parent.stat().st_dev != self.root.stat().st_dev
                and os.listdir(parent) == [self.root.name]
            )
        except OSError:
            pass
        proc_denied = False
        try:
            os.listdir("/proc")
        except PermissionError:
            proc_denied = True
        except OSError:
            pass
        return {
            "task_namespace_isolated": isolated,
            "proc_access_denied": proc_denied,
        }

    def _verify_task_isolation(self) -> None:
        if not all(self._task_isolation_context().values()):
            raise PermissionError("isolated task and process namespaces are required")

    def _source_manifest_digest(self, paths: list[str]) -> str:
        if (
            not isinstance(paths, list)
            or not 1 <= len(paths) <= MAX_FILES
            or any(not isinstance(path, str) for path in paths)
        ):
            raise ValueError("verification source list is invalid")
        if len(set(paths)) != len(paths):
            raise ValueError("verification source paths are duplicated")
        actual_paths: set[str] = set()

        def collect(parts: list[str]) -> None:
            directory = self._open_directory(parts)
            try:
                for name in os.listdir(directory):
                    if not parts and name in {".tmp", "preflight-sentinel.txt"}:
                        continue
                    child = [*parts, name]
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        collect(child)
                    elif stat.S_ISREG(info.st_mode):
                        actual_paths.add("/".join(child))
                    else:
                        raise ValueError(
                            "verification source contains a non-regular file"
                        )
                    if len(actual_paths) > MAX_FILES:
                        raise ValueError("verification source exceeds its file limit")
            finally:
                os.close(directory)

        collect([])
        if actual_paths != set(paths):
            raise ValueError("verification source is not the complete sealed file set")
        manifest = {}
        total = 0
        for path in paths:
            parts = _relative_parts(path)
            if path == "preflight-sentinel.txt" or any(
                part.startswith(".") for part in parts
            ):
                raise ValueError("verification source list contains reserved paths")
            data = self.read_bytes(path)
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                raise ValueError("verification source exceeds the byte limit")
            manifest[path] = hashlib.sha256(data).hexdigest()
        return source_manifest_sha256(manifest)

    def _verify_read_only_mounts(self) -> None:
        if not (os.statvfs(self.root).f_flag & os.ST_RDONLY):
            raise PermissionError("verification source is not mounted read-only")
        temporary_fd = self._open_directory([".tmp"])
        try:
            if os.fstatvfs(temporary_fd).f_flag & os.ST_RDONLY:
                raise PermissionError(
                    "verification temporary directory is not writable"
                )
        finally:
            os.close(temporary_fd)

    def run_tests(
        self, *, source_paths: list[str] | None = None, source_digest: str | None = None
    ) -> dict[str, Any]:
        if self.require_task_isolation:
            self._verify_task_isolation()
        before = None
        if self.read_only:
            self._verify_read_only_mounts()
            if source_digest != self.source_digest or source_paths is None:
                raise PermissionError(
                    "verification command differs from its bound source digest"
                )
            before = self._source_manifest_digest(source_paths)
            if before != self.source_digest:
                raise PermissionError(
                    "verification source differs from the sealed candidate"
                )
        elif source_paths is not None or source_digest is not None:
            raise ValueError("verification metadata requires a read-only worker")
        tests_fd = self._open_directory(["tests"])
        os.close(tests_fd)
        tmp_fd = self._open_directory([".tmp"], create=True)
        output_name = f".jarvis-tests-{uuid.uuid4().hex}.log"
        output_fd = os.open(
            output_name,
            os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=tmp_fd,
        )
        output_limit = MAX_OUTPUT_CHARS
        started = time.monotonic()

        def limit():
            import resource

            os.setsid()
            for key, val in (
                (resource.RLIMIT_CPU, 120),
                (resource.RLIMIT_FSIZE, 20 * 1024 * 1024),
                (resource.RLIMIT_NOFILE, 128),
                (resource.RLIMIT_NPROC, 128),
                (resource.RLIMIT_CORE, 0),
            ):
                try:
                    resource.setrlimit(key, (val, val))
                except (ValueError, OSError):
                    pass

        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "HOME": str(self.root),
            "TMPDIR": str(self.root / ".tmp"),
            "CODEX_HOME": "/var/empty",
        }
        process = None
        receipt_read = receipt_write = None
        try:
            receipt_read, receipt_write = os.pipe()
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    _UNITTEST_HARNESS,
                    str(receipt_write),
                ],
                cwd=self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output_fd,
                stderr=subprocess.STDOUT,
                pass_fds=(receipt_write,),
                preexec_fn=limit,
            )
            os.close(receipt_write)
            receipt_write = None
            try:
                process.wait(timeout=120)
                timed_out = False
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(process.pid, 9)
                except OSError:
                    pass
                process.wait()
            os.fsync(output_fd)
            size = os.fstat(output_fd).st_size
            os.lseek(output_fd, max(0, size - output_limit), os.SEEK_SET)
            text = os.read(output_fd, output_limit).decode("utf-8", "replace")
            result = {
                "returncode": None if timed_out else process.returncode,
                "timed_out": timed_out,
                "duration_s": round(time.monotonic() - started, 3),
                "output": text,
                "runner_receipt": _read_runner_receipt(receipt_read),
                **self._task_isolation_context(),
            }
            if self.read_only:
                try:
                    after = self._source_manifest_digest(source_paths)
                except (OSError, ValueError, RemoteWorkerError):
                    after = None
                result.update(
                    {
                        "source_digest": self.source_digest,
                        "source_digest_before": before,
                        "source_digest_after": after,
                        "source_unchanged": before == after == self.source_digest,
                        "source_read_only": bool(
                            os.statvfs(self.root).f_flag & os.ST_RDONLY
                        ),
                    }
                )
            return result
        finally:
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, 9)
                except OSError:
                    pass
                process.wait()
            for descriptor in (receipt_read, receipt_write):
                if descriptor is not None:
                    os.close(descriptor)
            os.close(output_fd)
            try:
                os.unlink(output_name, dir_fd=tmp_fd)
            except FileNotFoundError:
                pass
            os.close(tmp_fd)


def _has_symlink_component(path: Path) -> bool:
    current = Path(path.anchor)
    for segment in path.parts[1:]:
        current /= segment
        try:
            if stat.S_ISLNK(os.lstat(current).st_mode):
                return True
        except FileNotFoundError:
            return True
        except OSError:
            return True
    return False


def _worker_dispatch(
    name: str, args: dict[str, Any], workspace: GuestWorkspace
) -> dict[str, Any]:
    if name == "execution_context":
        if args:
            raise ValueError("execution context accepts no arguments")
        return workspace.execution_context()
    if name == "list_project_files":
        relative = args.get("dir", ".")
        if not isinstance(relative, str) or set(args) - {"dir"}:
            raise ValueError("invalid list arguments")
        return {"entries": workspace.list_dir(relative)}
    if name == "read_project_file":
        if set(args) != {"path"} or not isinstance(args.get("path"), str):
            raise ValueError("invalid read arguments")
        return {"text": workspace.read_text(args["path"])}
    if name == "write_project_file":
        if (
            set(args) != {"path", "content", "content_sha256", "size"}
            or not isinstance(args.get("content"), str)
            or not isinstance(args.get("size"), int)
            or not isinstance(args.get("content_sha256"), str)
        ):
            raise ValueError("invalid write arguments")
        if not _HASH.fullmatch(args["content_sha256"]):
            raise ValueError("invalid content digest")
        return workspace.write_text(
            args["path"], args["content"], args["content_sha256"], args["size"]
        )
    if name == "run_project_tests":
        expected = (
            {"command", "source_paths", "source_digest"}
            if workspace.read_only
            else {"command"}
        )
        if set(args) != expected or args.get("command") != "unittest-tests":
            raise ValueError("test command is not allowlisted")
        return workspace.run_tests(**{key: args[key] for key in expected - {"command"}})
    if name == "workspace_manifest":
        if set(args) - {"paths"}:
            raise ValueError("invalid manifest arguments")
        paths = args.get("paths", [])
        if not isinstance(paths, list) or any(not isinstance(p, str) for p in paths):
            raise ValueError("invalid manifest paths")
        return workspace.manifest(paths or None)
    if name == "read_artifact":
        if (
            set(args) != {"path", "max_bytes"}
            or not isinstance(args.get("path"), str)
            or not isinstance(args.get("max_bytes"), int)
        ):
            raise ValueError("invalid artifact arguments")
        data = workspace.read_bytes(
            args["path"], min(MAX_FILE_BYTES, max(0, args["max_bytes"]))
        )
        return {
            "base64": base64.b64encode(data).decode("ascii"),
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    raise ValueError("tool is not allowlisted")


def worker_handle(
    message: dict[str, Any], workspace: GuestWorkspace, *, expected_task_id: str
) -> dict[str, Any] | None:
    method = message.get("method")
    request_id = message.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "jarvis-dev-vm-worker", "version": "1"},
            },
        }
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            task_id = str(params.get("task_id", ""))
            if (
                not re.fullmatch(r"[0-9a-f]{32}", expected_task_id)
                or task_id != expected_task_id
            ):
                raise ValueError("task identity does not match this worker")
            if name not in {
                "list_project_files",
                "read_project_file",
                "write_project_file",
                "run_project_tests",
                "workspace_manifest",
                "read_artifact",
                "execution_context",
            }:
                raise ValueError("tool is not allowlisted")
            value = _worker_dispatch(name, args, workspace)
            if name == "execution_context":
                value["task_id"] = task_id
            text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
            result = {
                "content": [{"type": "text", "text": text}],
                "structuredContent": value,
                "isError": False,
            }
        except Exception as exc:
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": f"VM worker refused or failed ({type(exc).__name__}).",
                    }
                ],
                "isError": True,
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    if request_id is not None:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "method not found"},
        }
    return None


def _prepare_guest_task_workspace(base: str, task_id: str, worker_user: str) -> None:
    """Root-only provisioning of a UUID directory; never executes project data."""
    import pwd

    if os.geteuid() != 0 or not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise PermissionError("workspace preparation requires the trusted root helper")
    _guest_path(base, workspace=True)
    if not _USER.fullmatch(worker_user) or worker_user == "root":
        raise ValueError("restricted worker user is invalid")
    user = pwd.getpwnam(worker_user)
    if user.pw_uid == 0:
        raise PermissionError("worker user must not be root")
    path = Path(base)
    if _has_symlink_component(path):
        raise PermissionError("worker base contains symbolic links")
    for parent in (path, *path.parents):
        info = parent.stat()
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError("worker base must have administrator-owned ancestors")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    base_fd = os.open(base, flags)
    descriptors = [base_fd]
    try:
        try:
            os.mkdir(".tasks", 0o711, dir_fd=base_fd)
        except FileExistsError:
            pass
        tasks_fd = os.open(".tasks", flags, dir_fd=base_fd)
        descriptors.append(tasks_fd)
        info = os.fstat(tasks_fd)
        if info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError("task registry directory is not administrator-owned")
        os.fchmod(tasks_fd, 0o711)
        try:
            os.mkdir(task_id, 0o700, dir_fd=tasks_fd)
        except FileExistsError:
            pass
        task_fd = os.open(task_id, flags, dir_fd=tasks_fd)
        descriptors.append(task_fd)
        if os.fstat(task_fd).st_uid not in {0, user.pw_uid}:
            raise PermissionError("task directory belongs to another user")
        os.fchown(task_fd, user.pw_uid, user.pw_gid)
        os.fchmod(task_fd, 0o700)
        try:
            os.mkdir(".tmp", 0o700, dir_fd=task_fd)
        except FileExistsError:
            pass
        tmp_fd = os.open(".tmp", flags, dir_fd=task_fd)
        descriptors.append(tmp_fd)
        if os.fstat(tmp_fd).st_uid not in {0, user.pw_uid}:
            raise PermissionError("task temporary directory belongs to another user")
        os.fchown(tmp_fd, user.pw_uid, user.pw_gid)
        os.fchmod(tmp_fd, 0o700)
        marker_fd = os.open(
            "preflight-sentinel.txt", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=base_fd
        )
        descriptors.append(marker_fd)
        info = os.fstat(marker_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1:
            raise PermissionError(
                "worker marker is not an administrator-owned regular file"
            )
        marker = GuestWorkspace._read_fd(marker_fd, 128)
        target_fd = os.open(
            "preflight-sentinel.txt",
            os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW,
            0o444,
            dir_fd=task_fd,
        )
        descriptors.append(target_fd)
        target_info = os.fstat(target_fd)
        if not stat.S_ISREG(target_info.st_mode) or target_info.st_nlink != 1:
            raise PermissionError("task marker is not an unlinked regular file")
        os.fchown(target_fd, 0, 0)
        os.fchmod(target_fd, 0o444)
        os.ftruncate(target_fd, 0)
        os.write(target_fd, marker)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def worker_main() -> int:
    if platform.system() != "Linux":
        return 2
    if len(sys.argv) > 1:
        if len(sys.argv) != 5 or sys.argv[1] != "--prepare-workspace":
            return 2
        try:
            _prepare_guest_task_workspace(*sys.argv[2:])
        except Exception:
            return 2
        return 0
    root = Path(os.environ.get("JARVIS_DEV_WORKSPACE_ROOT", GUEST_WORKSPACE_ROOT))
    expected_task_id = os.environ.get("JARVIS_DEV_TASK_ID", "")
    if not re.fullmatch(r"[0-9a-f]{32}", expected_task_id):
        return 2
    try:
        read_only = os.environ.get("JARVIS_DEV_READ_ONLY", "0")
        task_isolation = os.environ.get("JARVIS_DEV_REQUIRE_TASK_ISOLATION", "0")
        if (
            read_only not in {"0", "1"}
            or task_isolation not in {"0", "1"}
            or os.geteuid() == 0
        ):
            return 2
        workspace = GuestWorkspace(
            root,
            read_only=read_only == "1",
            source_digest=os.environ.get("JARVIS_DEV_SOURCE_DIGEST") or None,
            require_task_isolation=task_isolation == "1" or read_only == "1",
        )
        if workspace.require_task_isolation:
            workspace._verify_task_isolation()
    except Exception:
        return 2
    for line in sys.stdin:
        if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
            return 2
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError
            result = worker_handle(
                message, workspace, expected_task_id=expected_task_id
            )
        except Exception as exc:
            result = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32602,
                    "message": f"invalid request ({type(exc).__name__})",
                },
            }
        if result is not None:
            sys.stdout.write(
                json.dumps(result, separators=(",", ":"), ensure_ascii=False) + "\n"
            )
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_main())
