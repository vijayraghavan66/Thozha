from __future__ import annotations

import base64
import io
import wave
from pathlib import Path

import pytest

from openjarvis.speech import windows_sapi_tts as sapi


def _wav_bytes(samples: bytes = b"\x01\x00" * 22050) -> bytes:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(samples)
    return stream.getvalue()


def _private_test_directory(path, *, parents=False):
    Path(path).mkdir(parents=parents, exist_ok=True)


def test_health_is_false_without_windows_powershell(monkeypatch):
    monkeypatch.setattr(sapi, "_powershell_executable", lambda: None)
    assert sapi.WindowsSapiTTSBackend().health() is False


def test_synthesis_passes_text_on_stdin_and_returns_validated_private_wav(
    monkeypatch, tmp_path
):
    expected = "Hello Vijay, Thozha is ready."
    audio = _wav_bytes()
    monkeypatch.setattr(sapi, "require_audio_enabled", lambda: None)
    monkeypatch.setattr(
        sapi, "_powershell_executable", lambda: r"C:\Windows\powershell.exe"
    )
    monkeypatch.setattr(sapi, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(sapi, "ensure_private_directory", _private_test_directory)

    class FakeProcess:
        returncode = None

        def __init__(self, _command, *, env, **_kwargs):
            self.output_path = Path(env["THOZHA_SAPI_OUTPUT"])

        def communicate(self, input=None, timeout=None):
            assert timeout is not None
            assert base64.b64decode(input).decode("utf-8") == expected
            self.output_path.write_bytes(audio)
            self.returncode = 0
            return b"", b""

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(sapi.subprocess, "Popen", FakeProcess)
    result = sapi.WindowsSapiTTSBackend().synthesize(expected)

    assert result.audio == audio
    assert result.format == "wav"
    assert result.voice_id == "Windows default voice"
    assert result.sample_rate == 22050
    assert result.duration_seconds == pytest.approx(1.0)
    assert result.metadata["backend"] == "windows_sapi"
    assert not list(tmp_path.rglob("speech.wav"))


def test_invalid_or_silent_wav_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(sapi, "require_audio_enabled", lambda: None)
    monkeypatch.setattr(
        sapi, "_powershell_executable", lambda: r"C:\Windows\powershell.exe"
    )
    monkeypatch.setattr(sapi, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(sapi, "ensure_private_directory", _private_test_directory)

    class SilentProcess:
        returncode = None

        def __init__(self, _command, *, env, **_kwargs):
            self.output_path = Path(env["THOZHA_SAPI_OUTPUT"])

        def communicate(self, input=None, timeout=None):
            self.output_path.write_bytes(_wav_bytes(b"\x00\x00" * 22050))
            self.returncode = 0
            return b"", b""

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(sapi.subprocess, "Popen", SilentProcess)
    with pytest.raises(RuntimeError, match="silent WAV"):
        sapi.WindowsSapiTTSBackend().synthesize("A silent test.")


def test_invalid_input_is_rejected_before_starting_powershell(monkeypatch):
    monkeypatch.setattr(sapi, "require_audio_enabled", lambda: None)
    monkeypatch.setattr(
        sapi.subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("PowerShell must not start"),
    )
    with pytest.raises(ValueError, match="between 1 and 5000"):
        sapi.WindowsSapiTTSBackend().synthesize("  ")
