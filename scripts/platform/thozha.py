#!/usr/bin/env python3
"""Manage an isolated, loopback-only Thozha source checkout.

This launcher does not install a service, provision a worker, copy credentials,
or grant native computer permissions. Start stays in the foreground; stop uses
an owner-private request file instead of signalling an arbitrary recorded PID.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "openjarvis"
WEB = ROOT / "web"
SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(BACKEND / "src"))

FORMAT = 1
API_PORT = 18000
WEB_PORT = 15174
DEFAULT_STARTUP_TIMEOUT_SECONDS = 45
MAX_STARTUP_TIMEOUT_SECONDS = 120
SAFE_ENV = {
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "TMP",
    "TEMP",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PATHEXT",
    "COMSPEC",
}


class LauncherError(RuntimeError):
    pass


def environment() -> dict[str, str]:
    # Do not pass unrelated API keys or production service settings to children.
    return {key: value for key, value in os.environ.items() if key.upper() in SAFE_ENV}


def python_path() -> Path:
    return (
        BACKEND / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )


def default_state_dir() -> Path:
    base = (
        Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
        if os.name == "nt"
        else Path.home() / ".local" / "state"
    )
    name = hashlib.sha256(str(ROOT).encode()).hexdigest()[:12]
    return base / "ThozhaCloud" / name


def validate_state_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise LauncherError("State directory must be an absolute path without '..'.")
    for current in (path, *path.parents):
        if current.is_symlink() or (
            current.exists()
            and getattr(current.lstat(), "st_file_attributes", 0) & 0x400
        ):
            raise LauncherError("State directory must not traverse a symlink.")
    path = path.resolve()
    if (
        path == Path.home().resolve()
        or path == Path(path.anchor)
        or path == ROOT
        or ROOT in path.parents
    ):
        raise LauncherError("Choose a dedicated state directory outside this checkout.")
    return path


def protect_directory(path: Path) -> None:
    from openjarvis.security.private_files import ensure_private_directory

    try:
        ensure_private_directory(path, parents=True)
    except (OSError, ValueError) as exc:
        raise LauncherError(
            "State directory is not a safe owner-private directory."
        ) from exc


def read_json(path: Path) -> dict:
    from openjarvis.security.private_files import read_private_bytes

    try:
        value = json.loads(read_private_bytes(path, max_bytes=32_768))
    except (OSError, UnicodeError, ValueError) as exc:
        raise LauncherError(f"Invalid state file: {path.name}") from exc
    if not isinstance(value, dict):
        raise LauncherError(f"Invalid state file: {path.name}")
    return value


def write_json(path: Path, value: dict) -> None:
    from openjarvis.security.private_files import write_private_bytes

    if path.is_symlink():
        raise LauncherError("Refusing to replace a symlink.")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        write_private_bytes(
            temporary, (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def psutil_module():
    try:
        import psutil
    except ImportError as exc:
        raise LauncherError(
            "psutil is missing. Run setup, then use the checkout's Python."
        ) from exc
    return psutil


def process_identity(pid: int) -> dict:
    process = psutil_module().Process(pid)
    return {
        "pid": pid,
        "created": process.create_time(),
        "exe": process.exe(),
        "argv": process.cmdline(),
    }


def matching_process(record: dict):
    psutil = psutil_module()
    if not isinstance(record.get("pid"), int) or not isinstance(
        record.get("created"), (int, float)
    ):
        raise LauncherError("Invalid recorded process identity.")
    try:
        process = psutil.Process(record["pid"])
        if abs(process.create_time() - record["created"]) > 0.001:
            return None  # PID reuse must never target a new process.
        if process.exe() != record.get("exe") or process.cmdline() != record.get(
            "argv"
        ):
            raise LauncherError(
                "A recorded process changed identity; inspect it manually."
            )
        return process
    except psutil.NoSuchProcess:
        return None
    except psutil.AccessDenied as exc:
        raise LauncherError("Cannot verify recorded process ownership.") from exc


def manager_is_this_launcher(record: dict) -> bool:
    """Match absolute and checkout-relative script paths in a recorded argv."""
    argv = record.get("argv")
    if not isinstance(argv, list):
        return False
    for argument in argv[1:]:
        if not isinstance(argument, str):
            continue
        candidate = Path(argument)
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        try:
            if candidate.resolve() == SCRIPT:
                return True
        except OSError:
            continue
    return False


def load_config(state: Path) -> dict:
    config = read_json(state / "config.json")
    if config.get("format") != FORMAT or config.get("checkout") != str(ROOT):
        raise LauncherError("Configuration belongs to a different checkout or format.")
    for key in ("api_port", "web_port"):
        if not isinstance(config.get(key), int) or not 1024 <= config[key] <= 65535:
            raise LauncherError(f"Invalid {key}.")
    if config["api_port"] == config["web_port"]:
        raise LauncherError("API and Web ports must differ.")
    if not isinstance(config.get("password_hash"), str) or not config[
        "password_hash"
    ].startswith("pbkdf2_sha256$"):
        raise LauncherError("Missing Web password hash. Run configure.")
    codex_home = config.get("codex_home")
    if not isinstance(codex_home, str) or not Path(codex_home).is_absolute():
        raise LauncherError("Codex home must be an explicit absolute path.")
    return config


def setup(args) -> int:
    uv = shutil.which("uv")
    npm = shutil.which("npm")
    node = shutil.which("node")
    if not uv or (not args.without_web and (not npm or not node)):
        raise LauncherError(
            "Install uv and Node.js 22.12+ before setup. "
            "No system installer is run automatically."
        )
    if not args.without_web:
        version = (
            subprocess.check_output([node, "--version"], text=True).strip().lstrip("v")
        )
        numbers = tuple(int(part) for part in version.split(".")[:2])
        if numbers < (22, 12):
            raise LauncherError("This setup requires Node.js 22.12 or newer.")
    command = [
        uv,
        "sync",
        "--locked",
        "--python",
        "3.12",
        "--extra",
        "dev",
        "--extra",
        "server",
        "--extra",
        "inference-cloud",
        "--extra",
        "codex-sdk",
        "--extra",
        "framework-comparison",
        "--extra",
        "documents",
        "--extra",
        "voice",
    ]
    if args.build_rust:
        if not shutil.which("cargo"):
            raise LauncherError(
                "Rust/Cargo is required for --build-rust; "
                "Windows also needs the MSVC x64 build tools."
            )
        command.extend(["--group", "desktop-native"])
    subprocess.run(command, cwd=BACKEND, check=True)
    if not args.without_web:
        subprocess.run([npm, "ci"], cwd=WEB, check=True)
        subprocess.run([npm, "run", "build"], cwd=WEB, check=True)
    print(
        "Locked source dependencies installed. Run doctor to check runtime readiness."
    )
    if not args.build_rust:
        print(
            "Rust extension was not built; this is a test/development setup, "
            "not full backend acceptance."
        )
    return 0


def configure(args, state: Path) -> int:
    if (
        state.exists()
        and any(state.iterdir())
        and not (state / "config.json").is_file()
    ):
        raise LauncherError(
            "Refusing to adopt a nonempty directory "
            "without this launcher's configuration."
        )
    if (state / "config.json").exists():
        raise LauncherError("Configuration already exists; it was not overwritten.")
    if not sys.stdin.isatty():
        raise LauncherError(
            "Configure requires an interactive terminal so the password is "
            "never passed in argv or an environment variable."
        )
    if args.api_port == args.web_port or not all(
        1024 <= port <= 65535 for port in (args.api_port, args.web_port)
    ):
        raise LauncherError("Use distinct API/Web ports in 1024..65535.")
    sys.path.insert(0, str(BACKEND / "src"))
    from openjarvis.server.thozha_web_auth import hash_password

    password = getpass.getpass("New Web password (12+ characters): ")
    if password != getpass.getpass("Repeat Web password: "):
        raise LauncherError("Passwords did not match.")
    password_hash = hash_password(password)
    del password
    protect_directory(state)
    codex_home = (
        Path(args.codex_home).expanduser() if args.codex_home else state / "codex-home"
    )
    if not codex_home.is_absolute():
        raise LauncherError("--codex-home must be absolute.")
    if args.codex_home is None:
        protect_directory(codex_home)
    write_json(
        state / "config.json",
        {
            "format": FORMAT,
            "checkout": str(ROOT),
            "owner_id": "owner",
            "password_hash": password_hash,
            "codex_home": str(codex_home),
            "api_port": args.api_port,
            "web_port": args.web_port,
        },
    )
    print(
        f"Configured isolated state: {state}\nOwner ID: owner\nWeb URL: http://127.0.0.1:{args.web_port}"
    )
    print("No model account was signed in and no credential was copied.")
    return 0


def native_desktop_environment() -> dict[str, str]:
    """Copy only explicit administrator app policy for the implemented platform."""
    if sys.platform == "win32":
        from openjarvis.windows_desktop import VENDOR, configured_apps

        apps = configured_apps()
        if not apps:
            raise LauncherError(
                "Native Windows mode requires a nonempty THOZHA_WINDOWS_CONTROL_APPS "
                "JSON mapping of exact app IDs to absolute local .exe paths."
            )
        helper = Path(
            os.environ.get(
                "THOZHA_WINDOWS_NATIVE",
                str(VENDOR / "build" / "Thozha.WindowsControl.exe"),
            )
        )
        if (
            not helper.is_absolute()
            or not helper.is_file()
            or helper.suffix.lower() != ".exe"
        ):
            raise LauncherError(
                "Build the Windows native helper before native startup."
            )
        motion = os.environ.get("THOZHA_WINDOWS_REDUCED_MOTION", "0")
        if motion not in {"0", "1"}:
            raise LauncherError("THOZHA_WINDOWS_REDUCED_MOTION must be 0 or 1.")
        return {
            "THOZHA_BACKGROUND_ONLY": "0",
            "THOZHA_WINDOWS_CONTROL_APPS": json.dumps(apps, sort_keys=True),
            "THOZHA_WINDOWS_NATIVE": str(helper),
            "THOZHA_WINDOWS_REDUCED_MOTION": motion,
        }
    if sys.platform == "darwin":
        apps = [
            value.strip()
            for value in os.environ.get("THOZHA_MAC_CONTROL_ALLOWED_APPS", "").split(
                ","
            )
            if value.strip()
        ]
        if (
            not apps
            or len(apps) > 30
            or any(not re.fullmatch(r"[A-Za-z0-9._-]{3,255}", value) for value in apps)
        ):
            raise LauncherError(
                "Native Mac mode requires explicit exact allowed app IDs."
            )
        helper = Path(
            os.environ.get(
                "THOZHA_OPENCOMPUTER_NATIVE",
                str(
                    BACKEND
                    / "src/openjarvis/mac_control_vendor/opencomputer"
                    / "build/opencomputer-native"
                ),
            )
        )
        if not helper.is_absolute() or not helper.is_file():
            raise LauncherError("Build the Mac native helper before native startup.")
        return {
            "THOZHA_BACKGROUND_ONLY": "0",
            "THOZHA_MAC_CONTROL_ALLOWED_APPS": ",".join(sorted(set(apps))),
            "THOZHA_OPENCOMPUTER_NATIVE": str(helper),
        }
    raise LauncherError(
        "Native desktop startup is implemented only for Windows and macOS."
    )


def development_worker_environment(
    config_path: str | Path, workspace_files: list[str] | tuple[str, ...]
) -> dict[str, str]:
    """Opt in to a private profile and an exact local source selection.

    Loading validates configuration only. No SSH connection, staging, task,
    model, approval, or project execution occurs here.
    """
    from openjarvis.tasks.dev_capability import (
        CapabilityError,
        _check_relative,
        canonical_workspace,
    )
    from openjarvis.tasks.remote_dev_worker import RemoteWorkerConfig, RemoteWorkerError

    try:
        path = Path(config_path).expanduser()
        profile = RemoteWorkerConfig.load(path)
        if profile.profile_version != 1:
            raise LauncherError(
                "Source startup requires the complete version 1 worker profile."
            )
        if (
            not workspace_files
            or len(workspace_files) > 2000
            or len(set(workspace_files)) != len(workspace_files)
        ):
            raise LauncherError(
                "Select unique source files with repeated --workspace-file options."
            )
        for relative in workspace_files:
            parts = _check_relative(relative)
            if len(relative) > 240 or any(part.startswith(".") for part in parts):
                raise LauncherError(
                    "Workspace selection contains a hidden or oversized path."
                )
        root = canonical_workspace(str(profile.workspace_root))
    except (CapabilityError, RemoteWorkerError, OSError, ValueError) as exc:
        raise LauncherError(
            "The explicit development worker profile or source selection is invalid."
        ) from exc
    return {
        "JARVIS_DEV_EXECUTION_MODE": "vm",
        "JARVIS_DEV_WORKER_CONFIG": str(path),
        "JARVIS_DEV_WORKSPACE": root,
        "JARVIS_DEV_WORKSPACE_PATHS": json.dumps(list(workspace_files)),
        "THOZHA_WEB_WORKSPACE_PRESETS_JSON": json.dumps(
            {
                "selected-development": {
                    "name": "Selected development workspace",
                    "root": root,
                    "paths": list(workspace_files),
                }
            }
        ),
    }


def _explicit_private_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise LauncherError("Use an absolute private configuration path without '..'.")
    return path


def revenue_workspace_environment(config_path: str | Path) -> dict[str, str]:
    """Read and validate explicit Revenue source selections; never execute them."""
    from openjarvis.revenue.execution import parse_workspace_presets
    from openjarvis.revenue.policy import SERVICE
    from openjarvis.revenue.store import RevenueError
    from openjarvis.security.private_files import (
        check_private_directory,
        read_private_bytes,
    )
    from openjarvis.tasks.dev_capability import CapabilityError, canonical_workspace
    from openjarvis.tasks.workspace_snapshot import snapshot_files

    try:
        path = _explicit_private_path(config_path)
        values = parse_workspace_presets(
            read_private_bytes(path, max_bytes=16_384).decode("utf-8")
        )
        if not values:
            raise LauncherError(
                "Select at least one explicit Revenue workspace preset."
            )
        presets = {}
        for key, value in values.items():
            root = canonical_workspace(str(_explicit_private_path(value["root"])))
            check_private_directory(Path(root))
            files = snapshot_files(
                root, value["paths"], max_bytes=SERVICE["max_total_bytes"]
            )
            if (
                any(len(data) > SERVICE["max_file_bytes"] for data in files.values())
                or any(
                    not name.endswith((".py", ".json", ".txt", ".md")) for name in files
                )
                or not any(
                    name.startswith("tests/test_") and name.endswith(".py")
                    for name in files
                )
            ):
                raise ValueError("source selection exceeds Revenue service limits")
            presets[key] = {name: item for name, item in value.items() if name != "id"}
            presets[key]["root"] = root
        return {
            "THOZHA_REVENUE_WORKSPACE_PRESETS_JSON": json.dumps(
                presets, ensure_ascii=False, sort_keys=True
            )
        }
    except (CapabilityError, RevenueError, OSError, TypeError, ValueError) as exc:
        raise LauncherError(
            "The explicit Revenue workspace file or selected source is invalid or inaccessible."
        ) from exc


def upwork_profile_environment(config_path: str | Path) -> dict[str, str]:
    """Validate a private opt-in profile without fetching or forwarding its token."""
    from openjarvis.revenue.providers import ProviderError, load_upwork_profile
    from openjarvis.security.private_files import read_private_bytes

    try:
        path = _explicit_private_path(config_path)
        data = json.loads(read_private_bytes(path, max_bytes=16_384))
        if not isinstance(data, dict):
            raise TypeError("profile must be an object")
        load_upwork_profile(path, data.get("owner_actor"))
        return {"THOZHA_REVENUE_UPWORK_PROFILE": str(path)}
    except (ProviderError, OSError, TypeError, ValueError) as exc:
        raise LauncherError(
            "The explicit Upwork profile is invalid, disabled, expired, or inaccessible. No provider request was made."
        ) from exc


def provider_proxy_environment(value: str) -> dict[str, str]:
    """Opt in only to an explicitly managed local provider gateway.

    This is an API-process transport setting, not guest network authorization.
    The operator must enforce the gateway's destination restrictions separately.
    Ambient proxies, proxy credentials and TLS overrides are never inherited.
    """
    match = (
        re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/?", value)
        if isinstance(value, str)
        else None
    )
    if not match or not 1024 <= int(match.group(1)) <= 65535:
        raise LauncherError(
            "--provider-proxy requires explicit http://127.0.0.1:PORT "
            "with port 1024..65535 and no credentials, path or query."
        )
    proxy = value.rstrip("/")
    return {
        "HTTP_PROXY": proxy,
        "HTTPS_PROXY": proxy,
        "http_proxy": proxy,
        "https_proxy": proxy,
        "NO_PROXY": "localhost,127.0.0.1,::1",
        "no_proxy": "localhost,127.0.0.1,::1",
    }


def provider_ca_environment(state: Path, value: str | Path) -> dict[str, str]:
    """Snapshot explicitly selected public certificates for API-process TLS.

    The input must use the existing private-file boundary. It may contain only
    PEM certificates, never a key or arbitrary configuration. A digest-named
    private snapshot keeps subsequent source edits out of this runtime's trust.
    Certificate and hostname verification remain enabled in the clients.
    """
    from openjarvis.security.private_files import (
        read_private_bytes,
        write_private_bytes,
    )

    try:
        path = _explicit_private_path(value)
        raw = read_private_bytes(path, max_bytes=1_048_576)
        pattern = rb"-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----"
        certificates = re.findall(pattern, raw)
        if not 1 <= len(certificates) <= 256 or re.sub(pattern, b"", raw).strip():
            raise ValueError("certificate-only PEM bundle required")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=raw.decode("ascii"))
        if context.cert_store_stats()["x509_ca"] < 1:
            raise ValueError("at least one CA certificate required")
        digest = hashlib.sha256(raw).hexdigest()
        directory = state / "provider-ca"
        protect_directory(directory)
        target = directory / (digest + ".pem")
        if target.exists():
            if read_private_bytes(target, max_bytes=1_048_576) != raw:
                raise ValueError("existing certificate snapshot differs")
        else:
            write_private_bytes(target, raw, exclusive=True)
        return {"CODEX_CA_CERTIFICATE": str(target), "SSL_CERT_FILE": str(target)}
    except (OSError, TypeError, ValueError, UnicodeError) as exc:
        raise LauncherError(
            "The explicit provider CA must be an accessible private PEM file containing "
            "1–256 public certificates and at most 1 MiB; no private keys or TLS bypass."
        ) from exc


def runtime_environment(
    state: Path,
    config: dict,
    *,
    native_desktop: bool = False,
    worker_config: str | Path | None = None,
    workspace_files: list[str] | tuple[str, ...] = (),
    revenue_workspaces: str | Path | None = None,
    upwork_profile: str | Path | None = None,
    provider_proxy: str | None = None,
    provider_ca_certificate: str | Path | None = None,
) -> dict[str, str]:
    result = environment()
    result.update(
        {
            "OPENJARVIS_HOME": str(state / "openjarvis"),
            "OPENJARVIS_CODEX_HOME": config["codex_home"],
            "OPENJARVIS_PYTHON": str(python_path()),
            "PYTHONPATH": os.pathsep.join(
                (str(BACKEND / "src"), str(ROOT / "jarvis-link/host/src"))
            ),
            "OPENJARVIS_NO_UPDATE_CHECK": "1",
            "THOZHA_WEB_OWNER_ID": config["owner_id"],
            "THOZHA_WEB_PASSWORD_HASH": config["password_hash"],
            "THOZHA_WEB_ORIGIN": f"http://127.0.0.1:{config['web_port']}",
            "THOZHA_WEB_ALLOW_INSECURE_LOOPBACK_DEV": "1",
            "THOZHA_WEB_SESSION_DB": str(state / "openjarvis" / "web-sessions.db"),
            "JARVIS_COMPANION_WIFI_ENABLED": "0",
            "JARVIS_MCP_OPEN_APP_ENABLED": "0",
            "THOZHA_NATIVE_OVERLAY_IPC_ENABLED": "0",
            "THOZHA_MAC_CONTROL_ALLOWED_APPS": "",
            "THOZHA_BACKGROUND_ONLY": "1",
        }
    )
    if sys.platform == "win32":
        # The authenticated local Windows owner is sufficient to scope local
        # tasks and exact approvals; an Android pairing is optional.
        result["THOZHA_WEB_LOCAL_OWNER_DEVICE"] = "1"
    if native_desktop:
        result.update(native_desktop_environment())
    if worker_config is not None:
        result.update(development_worker_environment(worker_config, workspace_files))
    elif workspace_files:
        raise LauncherError("--workspace-file requires --worker-config.")
    if revenue_workspaces is not None:
        result.update(revenue_workspace_environment(revenue_workspaces))
    if upwork_profile is not None:
        result.update(upwork_profile_environment(upwork_profile))
    if provider_proxy is not None:
        result.update(provider_proxy_environment(provider_proxy))
    if provider_ca_certificate is not None:
        result.update(provider_ca_environment(state, provider_ca_certificate))
    return result


def doctor(state: Path) -> int:
    worker_profile_loaded = False
    run_record_path = state / "run.json"
    if run_record_path.exists():
        run_record = read_json(run_record_path)
        if run_record.get("checkout") != str(ROOT):
            raise LauncherError("Run record belongs to another checkout.")
        worker_profile_loaded = (
            run_record.get("worker_profile_loaded") is True
            and matching_process(run_record["manager"]) is not None
        )
    checks = {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "checkout_python": python_path().is_file(),
        "web_build": (WEB / "dist/index.html").is_file(),
        "node": bool(shutil.which("node")),
        "config_present": (state / "config.json").is_file(),
        "native_desktop_acceptance": "not_checked",
        "worker": "loaded_by_launcher"
        if worker_profile_loaded
        else "not_configured_by_launcher",
        "worker_profile_loaded": worker_profile_loaded,
    }
    for module in ("fastapi", "uvicorn", "psutil", "openai_codex", "openjarvis_rust"):
        checks[module] = importlib.util.find_spec(module) is not None
    if checks["config_present"]:
        config = load_config(state)
        checks["codex_credential_file_present"] = (
            Path(config["codex_home"]) / "auth.json"
        ).is_file()
        checks["model_authentication"] = (
            "unverified"  # A file is not a successful model turn.
        )
    print(json.dumps(checks, indent=2))
    return (
        0
        if all(
            checks[key]
            for key in (
                "checkout_python",
                "web_build",
                "node",
                "fastapi",
                "uvicorn",
                "psutil",
                "openai_codex",
                "openjarvis_rust",
                "config_present",
            )
        )
        else 2
    )


def port_available(port: int) -> bool:
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def healthy(port: int, route: str = "/") -> bool:
    # Local health checks must not use an HTTP proxy inherited from the host.
    try:
        with build_opener(ProxyHandler({})).open(
            f"http://127.0.0.1:{port}{route}", timeout=1
        ) as response:
            return response.status == 200
    except (OSError, URLError):
        return False


def stop_children(
    children: list[subprocess.Popen], *, preserved_app_paths: tuple[str, ...] = ()
) -> None:
    psutil = psutil_module()
    owned = []
    preserved = {
        os.path.normcase(os.path.normpath(path)) for path in preserved_app_paths
    }
    seen: set[int] = set()
    incomplete = False

    def collect(process, *, root: bool = False, depth: int = 0) -> None:
        nonlocal incomplete
        if process.pid in seen:
            return
        if depth > 16 or len(seen) >= 256:
            incomplete = True
            return
        seen.add(process.pid)
        try:
            executable = os.path.normcase(os.path.normpath(process.exe()))
            if executable in preserved:
                # Preserve the entire owner-app subtree, including unsaved work.
                # A runtime/app identity collision cannot establish safe cleanup.
                incomplete |= root
                return
            for descendant in process.children(recursive=False):
                collect(descendant, depth=depth + 1)
            owned.append(process)
        except psutil.NoSuchProcess:
            return
        except psutil.AccessDenied:
            incomplete = True

    for child in children:
        if child.poll() is not None:
            continue
        try:
            process = psutil.Process(child.pid)
            collect(process, root=True)
        except psutil.NoSuchProcess:
            continue
    for process in owned:
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(owned, timeout=8)
    for process in alive:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(alive, timeout=3)
    incomplete |= bool(alive)
    for child in children:
        try:
            child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            raise LauncherError(
                "A managed child did not stop; inspect the recorded process identity."
            )
    if incomplete:
        raise LauncherError(
            "A managed runtime tree could not be safely verified; "
            "its run record remains for inspection. "
            "Configured user apps were preserved."
        )


def status(state: Path) -> int:
    record_path = state / "run.json"
    if not record_path.exists():
        print("STOPPED")
        return 0
    record = read_json(record_path)
    if record.get("checkout") != str(ROOT):
        raise LauncherError("Run record belongs to another checkout.")
    running = matching_process(record["manager"]) is not None
    print(
        json.dumps(
            {
                "state": "RUNNING" if running else "STALE",
                "api_healthy": healthy(record["api_port"], "/health")
                if running
                else False,
                "web_healthy": healthy(record["web_port"]) if running else False,
                "api_url": f"http://127.0.0.1:{record['api_port']}",
                "web_url": f"http://127.0.0.1:{record['web_port']}",
                "native_desktop": record.get("native_desktop", False),
                "worker_profile_loaded": record.get("worker_profile_loaded", False),
                "revenue_workspaces_loaded": record.get(
                    "revenue_workspaces_loaded", False
                ),
                "upwork_profile_loaded": record.get("upwork_profile_loaded", False),
                "provider_proxy_loaded": record.get("provider_proxy_loaded", False),
                "provider_ca_loaded": record.get("provider_ca_loaded", False),
                "provider_ca_sha256": record.get("provider_ca_sha256"),
                "startup_timeout_seconds": record.get(
                    "startup_timeout_seconds", DEFAULT_STARTUP_TIMEOUT_SECONDS
                ),
            },
            indent=2,
        )
    )
    return 0 if running else 2


def stop(state: Path) -> int:
    record_path = state / "run.json"
    if not record_path.exists():
        print("STOPPED")
        return 0
    record = read_json(record_path)
    if record.get("checkout") != str(ROOT) or not manager_is_this_launcher(
        record.get("manager", {})
    ):
        raise LauncherError("Run record is not for this launcher.")
    if matching_process(record["manager"]) is None:
        if any(
            matching_process(child) is not None for child in record.get("children", [])
        ):
            raise LauncherError(
                "Manager has exited but a verified child remains. "
                "Inspect the saved identities; no unrelated process was signalled."
            )
        record_path.unlink()
        (state / "stop.json").unlink(missing_ok=True)
        (state / "run.lock").rmdir()
        print("Removed stale state after verifying recorded processes are absent.")
        return 0
    write_json(state / "stop.json", {"run_id": record["run_id"]})
    deadline = time.monotonic() + 20
    while record_path.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    if record_path.exists():
        raise LauncherError("Stop request timed out. No unverified PID was killed.")
    print("STOPPED")
    return 0


def start(
    state: Path,
    *,
    native_desktop: bool = False,
    worker_config: str | Path | None = None,
    workspace_files: list[str] | tuple[str, ...] = (),
    revenue_workspaces: str | Path | None = None,
    upwork_profile: str | Path | None = None,
    provider_proxy: str | None = None,
    provider_ca_certificate: str | Path | None = None,
    startup_timeout_seconds: int = DEFAULT_STARTUP_TIMEOUT_SECONDS,
) -> int:
    if (
        type(startup_timeout_seconds) is not int
        or not DEFAULT_STARTUP_TIMEOUT_SECONDS
        <= startup_timeout_seconds
        <= MAX_STARTUP_TIMEOUT_SECONDS
    ):
        raise LauncherError(
            "Startup timeout must be an integer from 45 to 120 seconds."
        )
    config = load_config(state)
    protect_directory(state)
    if not python_path().is_file() or not (WEB / "dist/index.html").is_file():
        raise LauncherError("Run setup to install the backend and build web/dist.")
    if importlib.util.find_spec("openjarvis_rust") is None:
        raise LauncherError(
            "The native backend extension is missing. "
            "Run setup --build-rust before application startup."
        )
    if not (Path(config["codex_home"]) / "auth.json").is_file():
        raise LauncherError(
            "The explicitly configured Codex home has no authentication. "
            "Complete official Codex sign-in yourself; "
            "no credential is copied by this launcher."
        )
    if (state / "run.json").exists() or (state / "run.lock").exists():
        raise LauncherError(
            "Existing run state found. "
            "Use status and stop before starting another instance."
        )
    if not all(port_available(config[key]) for key in ("api_port", "web_port")):
        raise LauncherError(
            "A configured loopback port is in use; no process was started."
        )
    node = shutil.which("node")
    vite = WEB / "node_modules/vite/bin/vite.js"
    if not node or not vite.is_file():
        raise LauncherError("Node/Vite is missing. Run setup first.")
    api_env = runtime_environment(
        state,
        config,
        native_desktop=native_desktop,
        worker_config=worker_config,
        workspace_files=workspace_files,
        revenue_workspaces=revenue_workspaces,
        upwork_profile=upwork_profile,
        provider_proxy=provider_proxy,
        provider_ca_certificate=provider_ca_certificate,
    )
    (state / "run.lock").mkdir(mode=0o700)
    protect_directory(state / "logs")
    protect_directory(state / "openjarvis")
    run_id = uuid.uuid4().hex
    record = {
        "checkout": str(ROOT),
        "run_id": run_id,
        "manager": process_identity(os.getpid()),
        "api_port": config["api_port"],
        "web_port": config["web_port"],
        "children": [],
        "native_desktop": native_desktop,
        "worker_profile_loaded": worker_config is not None,
        "revenue_workspaces_loaded": revenue_workspaces is not None,
        "upwork_profile_loaded": upwork_profile is not None,
        "provider_proxy_loaded": provider_proxy is not None,
        "provider_ca_loaded": provider_ca_certificate is not None,
        "provider_ca_sha256": Path(api_env["CODEX_CA_CERTIFICATE"]).stem
        if provider_ca_certificate is not None
        else None,
        "startup_timeout_seconds": startup_timeout_seconds,
    }
    write_json(state / "run.json", record)
    stopping = False

    def request_stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    previous = {
        sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    children = []
    logs = []
    try:
        web_env = environment() | {
            "THOZHA_WEB_UPSTREAM": f"http://127.0.0.1:{config['api_port']}"
        }
        commands = [
            (
                "api",
                [
                    str(python_path()),
                    "-m",
                    "openjarvis.cli",
                    "--quiet",
                    "serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(config["api_port"]),
                    "--engine",
                    "codex_sdk",
                    "--model",
                    "gpt-6-luna",
                ],
                BACKEND,
                api_env,
            ),
            (
                "web",
                [
                    node,
                    str(vite),
                    "preview",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(config["web_port"]),
                    "--strictPort",
                ],
                WEB,
                web_env,
            ),
        ]
        for name, command, cwd, env in commands:
            log_path = state / "logs" / f"{name}.log"
            fd = os.open(
                log_path,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            log = os.fdopen(fd, "ab", buffering=0)
            logs.append(log)
            child = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=os.name != "nt",
            )
            children.append(child)
            record["children"].append(process_identity(child.pid))
            write_json(state / "run.json", record)
        print(
            f"Starting http://127.0.0.1:{config['web_port']} — "
            "Ctrl-C or stop ends this isolated instance.",
            flush=True,
        )
        deadline = time.monotonic() + startup_timeout_seconds
        ready = False
        while not stopping:
            if any(child.poll() is not None for child in children):
                raise LauncherError(
                    f"A child exited. Inspect private logs in {state / 'logs'}."
                )
            if (
                not ready
                and healthy(config["api_port"], "/health")
                and healthy(config["web_port"])
            ):
                ready = True
                print(
                    "API and Web are reachable. "
                    "Model execution and native control remain unverified.",
                    flush=True,
                )
            if not ready and time.monotonic() >= deadline:
                raise LauncherError(
                    "Startup health checks timed out; "
                    "stopping this instance's children."
                )
            request = state / "stop.json"
            if request.exists() and read_json(request).get("run_id") == run_id:
                stopping = True
            time.sleep(0.2)
    finally:
        configured_apps = json.loads(api_env.get("THOZHA_WINDOWS_CONTROL_APPS", "{}"))
        stop_children(children, preserved_app_paths=tuple(configured_apps.values()))
        for log in logs:
            log.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        (state / "run.json").unlink(missing_ok=True)
        (state / "stop.json").unlink(missing_ok=True)
        (state / "run.lock").rmdir()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", default=str(default_state_dir()))
    sub = parser.add_subparsers(dest="command", required=True)
    setup_parser = sub.add_parser("setup")
    setup_parser.add_argument("--build-rust", action="store_true")
    setup_parser.add_argument("--without-web", action="store_true")
    configure_parser = sub.add_parser("configure")
    configure_parser.add_argument("--api-port", type=int, default=API_PORT)
    configure_parser.add_argument("--web-port", type=int, default=WEB_PORT)
    configure_parser.add_argument(
        "--codex-home",
        help="Existing owner-authorized Codex directory; used directly, never copied.",
    )
    for command in ("doctor", "start", "status", "stop"):
        command_parser = sub.add_parser(command)
        if command == "start":
            command_parser.add_argument(
                "--native-desktop",
                action="store_true",
                help="Enable the native adapter for explicitly configured exact apps.",
            )
            command_parser.add_argument(
                "--worker-config",
                help="Private version 1 profile for a provisioned Linux worker.",
            )
            command_parser.add_argument(
                "--workspace-file",
                action="append",
                default=[],
                help="Select one relative file; repeat for source and existing tests.",
            )
            command_parser.add_argument(
                "--revenue-workspaces",
                help="Private JSON file with exact Revenue customer workspace presets; does not enable execution by itself.",
            )
            command_parser.add_argument(
                "--upwork-profile",
                help="Private authorized Upwork search profile; token stays outside Web environment and command arguments.",
            )
            command_parser.add_argument(
                "--provider-proxy",
                help="Explicit restricted provider gateway at http://127.0.0.1:PORT; passed only to the API process, never inherited from the host.",
            )
            command_parser.add_argument(
                "--provider-ca-certificate",
                help="Explicit private PEM file of reviewed public CA certificates; snapshotted for API-only verified TLS. Ambient CA overrides stay filtered.",
            )
            command_parser.add_argument(
                "--startup-timeout-seconds",
                type=int,
                default=DEFAULT_STARTUP_TIMEOUT_SECONDS,
                metavar="45..120",
                help=(
                    "Bounded API/Web readiness allowance for this run; defaults "
                    "to 45 seconds. Slow isolated development controllers may "
                    "explicitly select up to 120 seconds."
                ),
            )
    args = parser.parse_args()
    try:
        state = validate_state_path(args.state_dir)
        if args.command == "setup":
            return setup(args)
        if args.command == "configure":
            return configure(args, state)
        if args.command == "start":
            return start(
                state,
                native_desktop=args.native_desktop,
                worker_config=args.worker_config,
                workspace_files=args.workspace_file,
                revenue_workspaces=args.revenue_workspaces,
                upwork_profile=args.upwork_profile,
                provider_proxy=args.provider_proxy,
                provider_ca_certificate=args.provider_ca_certificate,
                startup_timeout_seconds=args.startup_timeout_seconds,
            )
        return {"doctor": doctor, "status": status, "stop": stop}[args.command](state)
    except (LauncherError, OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"Thozha: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
