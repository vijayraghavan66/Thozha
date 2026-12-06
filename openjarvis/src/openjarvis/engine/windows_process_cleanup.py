"""Windows cleanup for processes registered by a task's trusted runtime.

There is deliberately no global PID/name scan or orphan adoption. A root must
have a live Popen handle and a current-owner identity captured at registration.
Descendants are discovered only beneath those roots and revalidated before
termination. Configured desktop applications are preserved as user work.
"""

from __future__ import annotations

import ntpath
import os
from dataclasses import dataclass
from typing import Any

import psutil


def normalized_executable(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path))


@dataclass(frozen=True)
class ProcessBinding:
    pid: int
    created: float
    owner: str
    executable: str
    command: tuple[str, ...]
    parent: int
    handle: Any = None


def _identity(process, *, handle=None) -> ProcessBinding:
    command = tuple(process.cmdline())
    executable = process.exe()
    if (
        not executable
        or not command
        or len(command) > 256
        or any(not isinstance(item, str) for item in command)
        or sum(map(len, command)) > 64 * 1024
    ):
        raise ValueError("process identity is unavailable or exceeds its bound")
    return ProcessBinding(
        process.pid,
        process.create_time(),
        process.username().casefold(),
        normalized_executable(executable),
        command,
        process.ppid(),
        handle,
    )


def capture_registered_process(handle) -> ProcessBinding | None:
    """Pin identity while the trusted Popen handle still identifies a live root."""
    try:
        if handle.poll() is not None or handle.pid == os.getpid():
            return None
        owner = psutil.Process(os.getpid()).username().casefold()
        identity = _identity(psutil.Process(handle.pid), handle=handle)
        if (
            identity.owner != owner
            or identity.parent != os.getpid()
            or handle.poll() is not None
        ):
            return None
        return identity
    except (psutil.Error, OSError, ValueError, AttributeError):
        return None


def _current(binding: ProcessBinding):
    process = psutil.Process(binding.pid)
    actual = _identity(process)
    if (
        actual.pid != binding.pid
        or actual.created != binding.created
        or actual.owner != binding.owner
        or actual.executable != binding.executable
        or actual.command != binding.command
        or actual.parent != binding.parent
        or binding.handle is not None
        and binding.handle.poll() is not None
    ):
        raise PermissionError("registered process identity changed")
    return process


def stop_registered_processes(
    bindings: list[ProcessBinding],
    *,
    runtime_paths: set[str],
    preserved_app_paths: set[str],
) -> bool:
    """Stop bounded, owner-matched runtime trees; return False if unconfirmed."""
    if not bindings or len(bindings) > 128:
        return False
    allowed = {normalized_executable(path) for path in runtime_paths}
    allowed.update(binding.executable for binding in bindings)
    preserved = {normalized_executable(path) for path in preserved_app_paths}
    ordered: list[ProcessBinding] = []
    seen: set[int] = set()
    complete = True
    try:
        owner = psutil.Process(os.getpid()).username().casefold()
    except (psutil.Error, OSError):
        return False

    def visit(binding: ProcessBinding, depth: int) -> None:
        nonlocal complete
        if binding.pid in seen:
            return
        if depth > 16 or len(seen) >= 128 or binding.owner != owner:
            complete = False
            return
        seen.add(binding.pid)
        try:
            process = _current(binding)
            children = process.children(recursive=False)
            if len(children) > 128:
                complete = False
                children = []
            for child in children:
                child_binding = _identity(child)
                if (
                    child_binding.parent != binding.pid
                    or child_binding.owner != owner
                    or child_binding.created < binding.created
                ):
                    complete = False
                    continue
                if child_binding.executable in preserved:
                    # A native task may explicitly launch a user application.
                    # Cancellation stops automation, not that app's unsaved work.
                    if child_binding.executable in allowed:
                        complete = False  # app/runtime executable ambiguity
                    continue
                if child_binding.executable not in allowed:
                    complete = False
                    continue
                visit(child_binding, depth + 1)
            ordered.append(binding)
        except psutil.NoSuchProcess:
            # A root that vanished before enumeration cannot establish whether
            # it left descendants. It is not rediscovered by a guessed PID.
            complete = False
        except (psutil.Error, OSError, ValueError):
            complete = False

    for binding in bindings:
        visit(binding, 0)
    pending = []
    for binding in ordered:
        try:
            process = _current(binding)
            if binding.handle is not None:
                binding.handle.terminate()  # Windows Popen uses its process handle.
            else:
                process.terminate()  # psutil also checks its captured PID identity.
            pending.append((binding, process))
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError, ValueError):
            complete = False
    try:
        _gone, alive = psutil.wait_procs([process for _, process in pending], timeout=2)
        alive_pids = {process.pid for process in alive}
        killed = []
        for binding, _process in pending:
            if binding.pid not in alive_pids:
                continue
            try:
                process = _current(binding)
                if binding.handle is not None:
                    binding.handle.kill()
                else:
                    process.kill()
                killed.append(process)
            except psutil.NoSuchProcess:
                continue
            except (psutil.Error, OSError, ValueError):
                complete = False
        _gone, alive = psutil.wait_procs(killed, timeout=2)
        if alive:
            complete = False
    except (psutil.Error, OSError, ValueError):
        complete = False
    return complete
