"""Offline Revenue launcher contracts; no server, worker, provider or model starts."""

from __future__ import annotations

import importlib.util
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjarvis.security.private_files import (
    ensure_private_directory,
    write_private_bytes,
)

SCRIPT = Path(__file__).resolve().parents[1] / "thozha.py"
SPEC = importlib.util.spec_from_file_location("thozha_revenue_launcher", SCRIPT)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)
OWNER = "a" * 32
CUSTOMER = "b" * 32
TOKEN = "nonfunctional-upwork-test-token-123456"


@pytest.fixture
def profiles(tmp_path):
    from openjarvis.revenue.providers import (
        UPWORK_POLICY_VERSION,
        UPWORK_SEARCH_PERMISSION,
    )

    private, project = tmp_path / "profiles", tmp_path / "customer-fixture"
    ensure_private_directory(private)
    ensure_private_directory(project)
    ensure_private_directory(project / "tests")
    write_private_bytes(
        project / "api_logic.py",
        b"raise RuntimeError('This source must only be read by launcher tests')\n",
    )
    write_private_bytes(
        project / "tests/test_api_logic.py",
        b"raise RuntimeError('Never run customer tests during launcher validation')\n",
    )
    presets = {
        "test-customer": {
            "name": "Simulated customer workspace",
            "root": str(project),
            "paths": ["api_logic.py", "tests/test_api_logic.py"],
            "owner_device_id": OWNER,
            "customer_id": CUSTOMER,
            "record_mode": "test",
        }
    }
    workspace_file = private / "revenue.json"
    write_private_bytes(workspace_file, json.dumps(presets).encode())
    upwork = {
        "version": 1,
        "provider": "upwork_graphql",
        "enabled": True,
        "owner_actor": "device:" + OWNER,
        "approved_use": "owner_directed_job_search",
        "application_use_approved": True,
        "permissions": [UPWORK_SEARCH_PERMISSION],
        "policy_review_confirmed": True,
        "policy_version": UPWORK_POLICY_VERSION,
        "access_token": TOKEN,
        "access_token_expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    }
    provider_file = private / "upwork.json"
    write_private_bytes(provider_file, json.dumps(upwork).encode())
    return SimpleNamespace(
        directory=private,
        project=project,
        presets=presets,
        workspace_file=workspace_file,
        provider_file=provider_file,
        upwork=upwork,
    )


def config(tmp_path):
    return {
        "codex_home": str(tmp_path / "codex"),
        "owner_id": "fixture-owner",
        "password_hash": "fixture-not-a-login",
        "web_port": 15174,
        "api_port": 18000,
    }


def test_provider_proxy_is_explicit_loopback_only_and_never_inherited(
    tmp_path,
    monkeypatch,
):
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
        "SSL_CERT_FILE",
    ):
        monkeypatch.setenv(name, "unrelated-host-setting")
    ordinary = launcher.runtime_environment(tmp_path, config(tmp_path))
    assert (
        not {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE"}
        & ordinary.keys()
    )
    selected = launcher.runtime_environment(
        tmp_path,
        config(tmp_path),
        provider_proxy="http://127.0.0.1:3128/",
    )
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert selected[name] == "http://127.0.0.1:3128"
    assert selected["NO_PROXY"] == selected["no_proxy"] == "localhost,127.0.0.1,::1"
    assert "ALL_PROXY" not in selected and "SSL_CERT_FILE" not in selected
    assert "unrelated-host-setting" not in repr(selected)
    assert not {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"} & launcher.environment().keys()


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        "",
        "http://localhost:3128",
        "http://127.1:3128",
        "http://127.0.0.2:3128",
        "http://0.0.0.0:3128",
        "http://[::1]:3128",
        "http://192.0.2.1:3128",
        "https://127.0.0.1:3128",
        "http://secret@127.0.0.1:3128",
        "http://127.0.0.1:3128/path",
        "http://127.0.0.1:3128?secret=value",
        "http://127.0.0.1:3128#fragment",
        "http://127.0.0.1",
        "http://127.0.0.1:0",
        "http://127.0.0.1:80",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:03128",
        "http://127.0.0.1:3128\n",
        " http://127.0.0.1:3128",
    ],
)
def test_provider_proxy_rejects_ambiguous_remote_or_secret_bearing_routes(value):
    with pytest.raises(launcher.LauncherError) as failure:
        launcher.provider_proxy_environment(value)
    assert "secret" not in str(failure.value)


def test_revenue_options_require_explicit_opt_in_and_do_not_enable_execution(
    profiles, tmp_path, monkeypatch
):
    monkeypatch.setenv(
        "THOZHA_REVENUE_WORKSPACE_PRESETS_JSON", "unrelated ambient config"
    )
    monkeypatch.setenv("THOZHA_REVENUE_UPWORK_PROFILE", str(profiles.provider_file))
    ordinary = launcher.runtime_environment(tmp_path, config(tmp_path))
    assert (
        not {"THOZHA_REVENUE_WORKSPACE_PRESETS_JSON", "THOZHA_REVENUE_UPWORK_PROFILE"}
        & ordinary.keys()
    )
    selected = launcher.runtime_environment(
        tmp_path,
        config(tmp_path),
        revenue_workspaces=profiles.workspace_file,
        upwork_profile=profiles.provider_file,
    )
    assert (
        json.loads(selected["THOZHA_REVENUE_WORKSPACE_PRESETS_JSON"])
        == profiles.presets
    )
    assert selected["THOZHA_REVENUE_UPWORK_PROFILE"] == str(profiles.provider_file)
    assert TOKEN not in repr(selected)
    assert selected["THOZHA_BACKGROUND_ONLY"] == "1"
    assert "JARVIS_DEV_EXECUTION_MODE" not in selected
    assert "JARVIS_DEV_WORKER_CONFIG" not in selected
    assert (
        not {"THOZHA_REVENUE_WORKSPACE_PRESETS_JSON", "THOZHA_REVENUE_UPWORK_PROFILE"}
        & launcher.environment().keys()
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_device_id", "another-owner"),
        ("customer_id", "missing-customer"),
        ("record_mode", "demo"),
        ("root", "relative/workspace"),
        ("paths", ["../private.key"]),
        ("paths", [".env"]),
        ("paths", ["api_logic.py", "api_logic.py"]),
        ("paths", ["missing.py"]),
        ("paths", ["api_logic.py"]),
        ("extra", "not part of the schema"),
    ],
)
def test_preset_schema_and_source_selection_fail_closed(profiles, field, value):
    presets = json.loads(json.dumps(profiles.presets))
    presets["test-customer"][field] = value
    file = profiles.directory / "invalid-revenue.json"
    write_private_bytes(file, json.dumps(presets).encode())
    with pytest.raises(launcher.LauncherError):
        launcher.revenue_workspace_environment(file)


def test_duplicate_json_fields_and_oversized_sources_are_rejected(profiles):
    duplicate = profiles.directory / "duplicate.json"
    item = json.dumps(profiles.presets["test-customer"])
    write_private_bytes(
        duplicate,
        ('{"test-customer":' + item + ',"test-customer":' + item + "}").encode(),
    )
    with pytest.raises(launcher.LauncherError):
        launcher.revenue_workspace_environment(duplicate)
    (profiles.project / "api_logic.py").unlink()
    write_private_bytes(profiles.project / "api_logic.py", b"x" * 65537)
    with pytest.raises(launcher.LauncherError):
        launcher.revenue_workspace_environment(profiles.workspace_file)


def test_profile_symlink_and_workspace_source_alias_are_rejected(profiles):
    alias = profiles.directory / "alias.json"
    try:
        alias.symlink_to(profiles.provider_file)
    except OSError:
        pytest.skip("This account cannot create symbolic links.")
    with pytest.raises(launcher.LauncherError):
        launcher.upwork_profile_environment(alias)
    source = profiles.project / "api_logic.py"
    source.unlink()
    source.symlink_to(profiles.project / "tests/test_api_logic.py")
    with pytest.raises(launcher.LauncherError):
        launcher.revenue_workspace_environment(profiles.workspace_file)


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX mode fixture; native ACL helpers have separate tests",
)
def test_public_profile_and_project_permissions_are_rejected(profiles):
    profiles.provider_file.chmod(0o644)
    with pytest.raises(launcher.LauncherError):
        launcher.upwork_profile_environment(profiles.provider_file)
    profiles.project.chmod(0o755)
    with pytest.raises(launcher.LauncherError):
        launcher.revenue_workspace_environment(profiles.workspace_file)


def test_disabled_or_expired_provider_profile_never_gets_passed_through(profiles):
    for index, change in enumerate(
        ({"enabled": False}, {"access_token_expires_at": "2000-01-01T00:00:00Z"})
    ):
        file = profiles.directory / f"invalid-upwork-{index}.json"
        write_private_bytes(file, json.dumps(profiles.upwork | change).encode())
        with pytest.raises(launcher.LauncherError) as failure:
            launcher.upwork_profile_environment(file)
        assert TOKEN not in str(failure.value)


def test_shared_preset_parser_preserves_exact_owner_filtering(profiles, monkeypatch):
    from openjarvis.revenue.execution import parse_workspace_presets, presets_for_owner

    raw = json.dumps(profiles.presets)
    assert parse_workspace_presets(raw)["test-customer"]["id"] == "test-customer"
    monkeypatch.setenv("THOZHA_REVENUE_WORKSPACE_PRESETS_JSON", raw)
    assert set(presets_for_owner("device:" + OWNER)) == {"test-customer"}
    assert presets_for_owner("device:" + "c" * 32) == {}


def test_cli_forwards_only_explicit_option_paths(tmp_path, profiles, monkeypatch):
    called = []
    state = tmp_path / "state"
    monkeypatch.setattr(
        launcher, "start", lambda *args, **kwargs: called.append((args, kwargs)) or 0
    )
    monkeypatch.setattr(
        launcher.sys,
        "argv",
        [
            str(SCRIPT),
            "--state-dir",
            str(state),
            "start",
            "--revenue-workspaces",
            str(profiles.workspace_file),
            "--upwork-profile",
            str(profiles.provider_file),
            "--provider-proxy",
            "http://127.0.0.1:3128",
            "--provider-ca-certificate",
            str(profiles.directory / "public-ca.pem"),
        ],
    )
    assert launcher.main() == 0
    assert called[0][1]["revenue_workspaces"] == str(profiles.workspace_file)
    assert called[0][1]["upwork_profile"] == str(profiles.provider_file)
    assert called[0][1]["worker_config"] is None
    assert called[0][1]["workspace_files"] == []
    assert called[0][1]["provider_proxy"] == "http://127.0.0.1:3128"
    assert called[0][1]["provider_ca_certificate"] == str(
        profiles.directory / "public-ca.pem"
    )


def test_start_passes_revenue_only_to_api_and_records_only_flags(
    profiles, tmp_path, monkeypatch, capsys
):
    # All process/health methods are inert fixtures. Nothing is launched or contacted.
    settings = config(tmp_path)
    codex = Path(settings["codex_home"])
    codex.mkdir()
    (codex / "auth.json").write_text("inert existence fixture; not a credential")
    web = tmp_path / "web"
    (web / "dist").mkdir(parents=True)
    (web / "dist/index.html").write_text("inert fixture")
    (web / "node_modules/vite/bin").mkdir(parents=True)
    (web / "node_modules/vite/bin/vite.js").write_text("inert fixture; never executed")
    state = tmp_path / "state"
    launches, records = [], []
    actual_write = launcher.write_json

    def capture_write(path, value):
        if path.name == "run.json":
            records.append(json.loads(json.dumps(value)))
        actual_write(path, value)

    def launch(command, **kwargs):
        launches.append((command, kwargs))
        if len(launches) == 2:
            actual_write(state / "stop.json", {"run_id": records[-1]["run_id"]})
        return SimpleNamespace(pid=4000 + len(launches), poll=lambda: None)

    monkeypatch.setattr(launcher, "load_config", lambda _state: settings)
    monkeypatch.setattr(launcher, "WEB", web)
    monkeypatch.setattr(launcher, "python_path", lambda: Path(launcher.sys.executable))
    monkeypatch.setattr(launcher.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(launcher, "port_available", lambda _port: True)
    monkeypatch.setattr(launcher.shutil, "which", lambda _name: "inert-node")
    monkeypatch.setattr(
        launcher,
        "process_identity",
        lambda pid: {"pid": pid, "created": 1, "exe": "inert", "argv": []},
    )
    monkeypatch.setattr(launcher.subprocess, "Popen", launch)
    monkeypatch.setattr(launcher, "write_json", capture_write)
    monkeypatch.setattr(launcher, "healthy", lambda *_args: True)
    monkeypatch.setattr(launcher, "stop_children", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.time, "sleep", lambda _delay: None)
    snapshot = state / "provider-ca" / ("a" * 64 + ".pem")
    monkeypatch.setattr(
        launcher,
        "provider_ca_environment",
        lambda _state, _path: {
            "CODEX_CA_CERTIFICATE": str(snapshot),
            "SSL_CERT_FILE": str(snapshot),
        },
    )
    assert (
        launcher.start(
            state,
            revenue_workspaces=profiles.workspace_file,
            upwork_profile=profiles.provider_file,
            provider_proxy="http://127.0.0.1:3128",
            provider_ca_certificate=profiles.directory / "public-ca.pem",
        )
        == 0
    )
    api, web_process = launches
    assert api[1]["env"]["THOZHA_REVENUE_UPWORK_PROFILE"] == str(profiles.provider_file)
    assert "THOZHA_REVENUE_WORKSPACE_PRESETS_JSON" in api[1]["env"]
    assert api[1]["env"]["HTTPS_PROXY"] == "http://127.0.0.1:3128"
    assert (
        api[1]["env"]["CODEX_CA_CERTIFICATE"]
        == api[1]["env"]["SSL_CERT_FILE"]
        == str(snapshot)
    )
    assert not {"CODEX_CA_CERTIFICATE", "SSL_CERT_FILE"} & web_process[1]["env"].keys()
    assert not {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"} & web_process[1]["env"].keys()
    assert (
        not {"THOZHA_REVENUE_UPWORK_PROFILE", "THOZHA_REVENUE_WORKSPACE_PRESETS_JSON"}
        & web_process[1]["env"].keys()
    )
    assert TOKEN not in repr(launches)
    assert TOKEN not in repr(records)
    assert records[-1]["revenue_workspaces_loaded"] is True
    assert records[-1]["upwork_profile_loaded"] is True
    assert records[-1]["worker_profile_loaded"] is False
    assert records[-1]["provider_proxy_loaded"] is True
    assert records[-1]["provider_ca_loaded"] is True
    assert records[-1]["provider_ca_sha256"] == "a" * 64
    assert "http://127.0.0.1:3128" not in repr(records)
    assert "THOZHA_REVENUE_WORKSPACE_PRESETS_JSON" not in repr(records)
    assert str(profiles.provider_file) not in repr(records)
    assert TOKEN not in capsys.readouterr().out
