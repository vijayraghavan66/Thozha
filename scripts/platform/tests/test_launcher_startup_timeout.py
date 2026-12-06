"""Bounded startup readiness and cleanup; no services or model are launched."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "thozha.py"
SPEC = importlib.util.spec_from_file_location("thozha_startup_timeout", SCRIPT)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


@pytest.mark.parametrize(
    "value", [None, True, False, 44, 121, 0, -1, "120", 45.0, float("inf")]
)
def test_invalid_startup_allowance_refuses_before_state_or_process_work(
    tmp_path, monkeypatch, value
):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Invalid startup bounds must not touch runtime state")

    monkeypatch.setattr(launcher, "load_config", forbidden)
    monkeypatch.setattr(launcher, "protect_directory", forbidden)
    with pytest.raises(launcher.LauncherError, match="integer from 45 to 120"):
        launcher.start(tmp_path / "absent", startup_timeout_seconds=value)
    assert not (tmp_path / "absent").exists()


@pytest.fixture
def lifecycle(tmp_path, monkeypatch):
    state = tmp_path / "state"
    codex = tmp_path / "codex"
    codex.mkdir()
    (codex / "auth.json").write_text("inert existence fixture; not a credential")
    web = tmp_path / "web"
    (web / "dist").mkdir(parents=True)
    (web / "dist/index.html").write_text("inert fixture")
    (web / "node_modules/vite/bin").mkdir(parents=True)
    (web / "node_modules/vite/bin/vite.js").write_text("never executed")
    clock = SimpleNamespace(now=0.0, ready_at=None)
    launches, stopped, records = [], [], []
    actual_write = launcher.write_json

    def capture_write(path, value):
        if path.name == "run.json":
            records.append(json.loads(json.dumps(value)))
        actual_write(path, value)

    def launch(command, **kwargs):
        handle = SimpleNamespace(pid=4000 + len(launches), poll=lambda: None)
        launches.append((handle, command, kwargs))
        return handle

    def sleep(seconds):
        clock.now += seconds
        if clock.ready_at is not None and clock.now >= clock.ready_at + 1:
            actual_write(state / "stop.json", {"run_id": records[-1]["run_id"]})

    monkeypatch.setattr(
        launcher,
        "load_config",
        lambda _state: {
            "codex_home": str(codex),
            "api_port": 18000,
            "web_port": 15174,
        },
    )
    monkeypatch.setattr(launcher, "WEB", web)
    monkeypatch.setattr(launcher, "python_path", lambda: Path(launcher.sys.executable))
    monkeypatch.setattr(
        launcher,
        "importlib",
        SimpleNamespace(util=SimpleNamespace(find_spec=lambda _name: object())),
    )
    monkeypatch.setattr(
        launcher, "shutil", SimpleNamespace(which=lambda _name: "inert-node")
    )
    monkeypatch.setattr(launcher, "port_available", lambda _port: True)
    monkeypatch.setattr(launcher, "runtime_environment", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        launcher,
        "process_identity",
        lambda pid: {
            "pid": pid,
            "created": 1,
            "exe": "inert",
            "argv": [],
        },
    )
    monkeypatch.setattr(
        launcher,
        "subprocess",
        SimpleNamespace(Popen=launch, DEVNULL=launcher.subprocess.DEVNULL),
    )
    monkeypatch.setattr(launcher, "write_json", capture_write)
    monkeypatch.setattr(
        launcher,
        "healthy",
        lambda *_args: clock.ready_at is not None and clock.now >= clock.ready_at,
    )
    monkeypatch.setattr(
        launcher, "stop_children", lambda children, **_kwargs: stopped.extend(children)
    )
    monkeypatch.setattr(
        launcher, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep)
    )
    return SimpleNamespace(
        state=state, clock=clock, launches=launches, stopped=stopped, records=records
    )


def assert_owned_cleanup(runtime):
    assert len(runtime.launches) == 2
    assert runtime.stopped == [item[0] for item in runtime.launches]
    assert not (runtime.state / "run.json").exists()
    assert not (runtime.state / "run.lock").exists()
    assert not (runtime.state / "stop.json").exists()


def test_default_still_stops_both_children_before_late_readiness(lifecycle):
    lifecycle.clock.ready_at = 60
    with pytest.raises(launcher.LauncherError, match="health checks timed out"):
        launcher.start(lifecycle.state)
    assert 45 <= lifecycle.clock.now < 46
    assert lifecycle.records[-1]["startup_timeout_seconds"] == 45
    assert_owned_cleanup(lifecycle)


def test_explicit_development_allowance_reaches_health_and_stops_normally(lifecycle):
    lifecycle.clock.ready_at = 60
    assert launcher.start(lifecycle.state, startup_timeout_seconds=120) == 0
    assert 61 <= lifecycle.clock.now < 62
    assert lifecycle.records[-1]["startup_timeout_seconds"] == 120
    assert_owned_cleanup(lifecycle)


def test_longer_allowance_still_stops_both_children_when_never_healthy(lifecycle):
    with pytest.raises(launcher.LauncherError, match="health checks timed out"):
        launcher.start(lifecycle.state, startup_timeout_seconds=120)
    assert 120 <= lifecycle.clock.now < 121
    assert_owned_cleanup(lifecycle)


def test_legacy_run_status_retains_default_without_rewriting_record(
    tmp_path, monkeypatch, capsys
):
    launcher.protect_directory(tmp_path / "state")
    record_path = tmp_path / "state/run.json"
    launcher.write_json(
        record_path,
        {
            "checkout": str(launcher.ROOT),
            "manager": {},
            "api_port": 18000,
            "web_port": 15174,
        },
    )
    original = record_path.read_bytes()
    monkeypatch.setattr(launcher, "matching_process", lambda _record: object())
    monkeypatch.setattr(launcher, "healthy", lambda *_args: True)
    assert launcher.status(tmp_path / "state") == 0
    assert json.loads(capsys.readouterr().out)["startup_timeout_seconds"] == 45
    assert record_path.read_bytes() == original


@pytest.mark.parametrize(
    "arguments,expected", [([], 45), (["--startup-timeout-seconds", "120"], 120)]
)
def test_cli_forwards_an_explicit_bounded_allowance(
    tmp_path, monkeypatch, arguments, expected
):
    received = []
    monkeypatch.setattr(
        launcher, "start", lambda *args, **kwargs: received.append(kwargs) or 0
    )
    monkeypatch.setattr(
        launcher.sys,
        "argv",
        [str(SCRIPT), "--state-dir", str(tmp_path / "state"), "start", *arguments],
    )
    assert launcher.main() == 0
    assert received[0]["startup_timeout_seconds"] == expected
