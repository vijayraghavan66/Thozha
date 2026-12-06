#!/usr/bin/env python3
"""Run Linux test commands with a kernel-enforced, inherited IP-network block.

This diagnostic runner deliberately blocks localhost as well as external IP
traffic. It is not a substitute for ordinary localhost integration acceptance.
It never falls back to an unguarded run if libseccomp or its policy is unavailable.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import socket
import subprocess
import sys


class _Argument(ctypes.Structure):
    _fields_ = [
        ("argument", ctypes.c_uint),
        ("operation", ctypes.c_int),
        ("value", ctypes.c_uint64),
        ("mask", ctypes.c_uint64),
    ]


def install_network_block() -> None:
    """Allow Unix IPC; deny every other socket family for this process tree."""
    if sys.platform != "linux":
        raise RuntimeError("The offline kernel guard requires Linux")
    library = ctypes.util.find_library("seccomp")
    if not library:
        raise RuntimeError("libseccomp is required; refusing an unguarded run")
    seccomp = ctypes.CDLL(library, use_errno=True)
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_syscall_resolve_name.restype = ctypes.c_int
    seccomp.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(_Argument),
    ]
    seccomp.seccomp_rule_add_array.restype = ctypes.c_int
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_load.restype = ctypes.c_int
    policy = seccomp.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not policy:
        raise RuntimeError("Cannot allocate the offline seccomp policy")
    try:
        # SCMP_ACT_ERRNO(EACCES); SCMP_CMP_NE on the socket-domain argument.
        condition = _Argument(0, 1, socket.AF_UNIX, 0)
        for name in (b"socket", b"socketpair"):
            number = seccomp.seccomp_syscall_resolve_name(name)
            if number < 0:
                raise RuntimeError(f"Cannot resolve guarded syscall {name!r}")
            result = seccomp.seccomp_rule_add_array(
                policy,
                0x00050000 | errno.EACCES,
                number,
                1,
                ctypes.byref(condition),
            )
            if result != 0:
                raise RuntimeError(f"Cannot install offline rule: errno {-result}")
        result = seccomp.seccomp_load(policy)
        if result != 0:
            raise RuntimeError(f"Cannot load offline policy: errno {-result}")
    finally:
        seccomp.seccomp_release(policy)


def safe_environment() -> dict[str, str]:
    """Retain interpreter/OS paths, never ambient provider or proxy credentials."""
    allowed = {
        "PATH",
        "HOME",
        "TMPDIR",
        "TMP",
        "TEMP",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "VIRTUAL_ENV",
        "PYTHONPATH",
        "TZ",
        "CI",
        "COLUMNS",
        "LINES",
    }
    environment = {key: value for key, value in os.environ.items() if key in allowed}
    environment.update(
        {
            "OPENJARVIS_NO_UPDATE_CHECK": "1",
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "DO_NOT_TRACK": "1",
            "PIP_NO_INDEX": "1",
            "UV_OFFLINE": "1",
            "NPM_CONFIG_OFFLINE": "true",
            "THOZHA_OFFLINE_KERNEL_GUARD": "1",
        }
    )
    return environment


def self_test() -> None:
    # Use libc in a newly exec'd descendant as well as Python in this process,
    # proving the boundary is inherited kernel policy, not a socket mock.
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            created = socket.socket(family, socket.SOCK_STREAM)
        except OSError as exc:
            if exc.errno != errno.EACCES:
                raise RuntimeError("Unexpected offline self-test failure") from exc
        else:
            created.close()
            raise RuntimeError("Offline guard failed: IP socket creation succeeded")
    source = (
        "import ctypes,errno; libc=ctypes.CDLL(None,use_errno=True); "
        "assert libc.socket(2,1,0)==-1 and ctypes.get_errno()==errno.EACCES; "
        "assert libc.socket(10,1,0)==-1 and ctypes.get_errno()==errno.EACCES"
    )
    subprocess.run([sys.executable, "-c", source], check=True, env=safe_environment())
    print("Offline guard passed: IPv4/IPv6 blocked in parent and exec'd descendant.")
    print("Localhost IP tests are also blocked; classify their failures separately.")


def main() -> None:
    arguments = sys.argv[1:]
    if not arguments or arguments == ["--help"]:
        print("Usage: offline_backend.py --self-test | -- COMMAND [ARG ...]")
        return
    # No inherited descriptor above stdio may provide an already-open IP socket.
    os.closerange(3, os.sysconf("SC_OPEN_MAX"))
    install_network_block()
    if arguments == ["--self-test"]:
        self_test()
        return
    if arguments[0] != "--" or len(arguments) < 2:
        raise RuntimeError("Specify the guarded command after --")
    self_test()
    sys.stdout.flush()
    sys.stderr.flush()
    os.execvpe(arguments[1], arguments[1:], safe_environment())


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Offline runner refused: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
