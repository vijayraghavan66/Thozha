"""Piper adapter tests use placeholder files and never launch a model."""

from __future__ import annotations

import json
import threading
import wave

import pytest


def _provision(tmp_path):
    from openjarvis.speech.piper_tts import PiperTTSBackend

    executable = tmp_path / "piper"
    executable.write_bytes(b"placeholder executable")
    executable.chmod(0o700)
    model_dir = tmp_path / "models"
    model_dir.mkdir(mode=0o700)
    (model_dir / "en_US-test.onnx").write_bytes(b"placeholder weights")
    (model_dir / "en_US-test.onnx.json").write_text(
        json.dumps({"language": {"code": "en_US"}}), encoding="utf-8"
    )
    return PiperTTSBackend(
        executable=str(executable), model_dir=str(model_dir), default_voice="en_US-test"
    )


def test_piper_discovers_provisioned_local_voice(tmp_path):
    backend = _provision(tmp_path)
    assert backend.health()
    assert backend.available_voices() == ["en_US-test"]


def test_piper_synthesis_validates_mocked_wav_without_launching_process(
    tmp_path, monkeypatch
):
    backend = _provision(tmp_path)

    def fake_run(model, config, output, input_file, speed, cancelled):
        with wave.open(str(output), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(22050)
            wav.writeframes(bytes(2205 * 2))

    monkeypatch.setattr(backend, "_run", fake_run)
    result = backend.synthesize("hello")
    assert result.format == "wav"
    assert result.voice_id == "en_US-test"
    assert result.sample_rate == 22050
    assert result.duration_seconds == pytest.approx(0.1)


def test_piper_honors_cancellation_before_synthesis(tmp_path, monkeypatch):
    backend = _provision(tmp_path)
    called = False

    def forbidden_run(*args):
        nonlocal called
        called = True

    monkeypatch.setattr(backend, "_run", forbidden_run)
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(RuntimeError, match="cancelled"):
        backend.synthesize("hello", cancelled=cancelled)
    assert not called
