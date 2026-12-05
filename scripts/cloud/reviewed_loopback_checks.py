#!/usr/bin/env python3
"""Run only nine reviewed localhost fixtures, without external programs or DNS.

Usage: openjarvis/.venv/bin/python -I scripts/cloud/reviewed_loopback_checks.py

This is a CPython audit diagnostic for the fixed, reviewed tests below, not a
kernel sandbox or a runner for arbitrary tests. Native extensions can bypass
Python audit events. The broad offline_backend.py kernel policy stays unchanged.
No real OpenCode process, browser, model, provider, or npm command is exercised.
Only literal 127.0.0.1 and ::1 TCP addresses and anonymous Unix socketpairs are
permitted. Reverse lookup of these literals returns the literal without DNS.
uvloop and automatic pytest plugins are disabled so these fixtures use stdlib
network paths. The unrelated optional Codex engine is unavailable in this
interpreter because its module initialization probes an external interpreter.
The fixed output is /tmp/thozha-followup-loopback.xml.
"""

from __future__ import annotations

import collections
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_IDS = (
    (
        "tests.agents.test_opencode_v2_protocol::"
        "test_startup_generated_password_authenticates_over_http[v1]"
    ),
    (
        "tests.agents.test_opencode_v2_protocol::"
        "test_startup_generated_password_authenticates_over_http[v2]"
    ),
    (
        "tests.cli.test_gui_cmd::"
        "test_gui_rejects_occupied_frontend_port_before_launch"
    ),
    (
        "tests.server.test_daemon_lifecycle::"
        "test_ephemeral_port_is_registered_after_startup_and_cleared"
    ),
    (
        "tests.server.test_daemon_lifecycle::"
        "test_failed_bind_does_not_overwrite_an_existing_server"
    ),
    (
        "tests.server.test_daemon_lifecycle::"
        "test_second_live_server_cannot_replace_registered_owner"
    ),
    "tests.tools.test_task_browser::test_fixture_proxy_denies_all_egress",
    (
        "tests.tools.test_task_browser::"
        "test_browser_cancellation_drains_owned_context_and_driver[True]"
    ),
    (
        "tests.tools.test_task_browser::"
        "test_browser_cancellation_drains_owned_context_and_driver[False]"
    ),
)
_NODES = tuple(
    module.replace(".", "/") + ".py::" + test
    for module, test in (node.split("::", 1) for node in _IDS)
)
_DENIED: collections.Counter[str] = collections.Counter()
_PROGRAM_EVENTS = {
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn",
    "os.spawn", "os.fork", "os.forkpty", "pty.spawn",
}


def _deny(event: str) -> None:
    _DENIED[event] += 1
    raise PermissionError(f"Reviewed loopback guard denied {event}")


def _literal(host: object) -> str:
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="strict")
    if host not in ("127.0.0.1", "::1"):
        _deny("DNS or non-loopback address")
    return str(host)


def _address(address: object) -> None:
    if not isinstance(address, tuple) or len(address) not in (2, 4):
        _deny("non-IP address")
    _literal(address[0])
    if not isinstance(address[1], int) or not 0 <= address[1] <= 65535:
        _deny("non-numeric port")


def _audit(event: str, args: tuple) -> None:
    if event in _PROGRAM_EVENTS:
        _deny(event)
    if event == "socket.__new__":
        family, kind = args[1:3]
        if family not in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
            _deny("socket family")
        flags = socket.SOCK_NONBLOCK | socket.SOCK_CLOEXEC
        if kind & ~flags != socket.SOCK_STREAM:
            _deny("non-stream socket")
    elif event in ("socket.bind", "socket.connect"):
        _address(args[1])
    elif event in ("socket.sendto", "socket.sendmsg"):
        _deny(event)
    elif event == "socket.getaddrinfo":
        _literal(args[0])
        if not isinstance(args[1], int):
            _deny("service name lookup")
    elif event in (
        "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
    ):
        _deny(event)


def _install_guard() -> None:
    sys.addaudithook(_audit)
    original = socket.getaddrinfo

    def numeric_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        host = _literal(host)
        if not isinstance(port, int):
            _deny("service name lookup")
        return original(
            host, port, family, type, proto,
            flags | socket.AI_NUMERICHOST | socket.AI_NUMERICSERV,
        )

    # HTTPServer.server_bind asks for a display name. Resolve no names at all.
    socket.getaddrinfo = numeric_getaddrinfo
    socket.getfqdn = lambda host="": _literal(host)
    socket.gethostbyaddr = lambda host: (_literal(host), [], [_literal(host)])
    socket.gethostbyname = _literal
    socket.gethostbyname_ex = lambda host: (
        _literal(host), [], [_literal(host)],
    )
    # uvloop's native networking does not necessarily emit CPython audit events.
    sys.modules["uvloop"] = None
    # Optional-engine registration catches this ImportError. None of the fixed
    # fixtures uses Codex; do not run its import-time interpreter probe.
    sys.modules["openjarvis.engine.codex_sdk"] = None

    with socket.socket() as probe:
        probes = (
            lambda: probe.connect(("192.0.2.1", 443)),
            lambda: probe.bind(("0.0.0.0", 0)),
            lambda: original("guard-denied.invalid", 443),
            lambda: subprocess.Popen([sys.executable, "-c", "pass"], env={}),
        )
        for check in probes:
            try:
                check()
            except PermissionError:
                pass
            else:
                raise RuntimeError("Loopback guard self-check failed")
        probe.bind(("127.0.0.1", 0))
    print("Guard self-check: external IP, wildcard bind, DNS, process launch denied.",
          flush=True)
    _DENIED.clear()


class _FixedCollection:
    def pytest_collection_finish(self, session) -> None:
        actual = tuple(item.nodeid for item in session.items)
        if len(actual) != len(_NODES) or set(actual) != set(_NODES):
            raise RuntimeError("Refusing a collection other than the reviewed nine")


def main() -> int:
    if len(sys.argv) != 1 or sys.platform != "linux":
        raise SystemExit("This fixed Linux diagnostic takes no arguments")
    recorded = json.loads(
        (_ROOT / "docs/evidence/cloud-test-summary.json").read_text()
    )["failure_classification"]["loopback_blocked_by_inherited_kernel_guard"]
    if tuple(recorded) != _IDS:
        raise SystemExit("Recorded fixture selection changed; review is required")
    # No inherited sockets or credential-bearing provider/proxy environment.
    for entry in Path("/proc/self/fd").iterdir():
        if entry.name.isdigit() and int(entry.name) > 2:
            try:
                os.close(int(entry.name))
            except OSError:
                pass
    with tempfile.TemporaryDirectory(prefix="thozha-loopback-home-") as home:
        os.environ.clear()
        os.environ.update({
            "HOME": home,
            "PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "CI": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "OPENJARVIS_NO_UPDATE_CHECK": "1",
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "DO_NOT_TRACK": "1",
            "PIP_NO_INDEX": "1",
            "UV_OFFLINE": "1",
            "NPM_CONFIG_OFFLINE": "true",
        })
        sys.path[:0] = [
            str(_ROOT / "openjarvis"), str(_ROOT / "openjarvis/src"),
            str(_ROOT / "jarvis-link/host/src"),
        ]
        os.chdir(_ROOT / "openjarvis")
        _install_guard()
        signal.alarm(90)
        import pytest

        print("Reviewed fixed subset: 9 tests; Python audit policy, not kernel isolation.",
              flush=True)
        result = pytest.main([
            "-q", "--tb=short", "-o", "addopts=", "-p", "pytest_asyncio.plugin",
            "-p", "no:cacheprovider",
            "--junitxml=/tmp/thozha-followup-loopback.xml", *_NODES,
        ], plugins=[_FixedCollection()])
        signal.alarm(0)
        print("Denied operations during test execution:", dict(_DENIED), flush=True)
        return int(result) if result else (1 if _DENIED else 0)


if __name__ == "__main__":
    raise SystemExit(main())
