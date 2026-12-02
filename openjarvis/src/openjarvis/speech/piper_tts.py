"""Optional adapter for an externally installed Piper CLI and local voices.

Upstream engine: https://github.com/OHF-Voice/piper1-gpl (GPL-3.0-or-later;
see upstream docs/LICENSING.md). Voice models are separately licensed and Piper
grants no rights over them. Review each MODEL_CARD and its full training chain
before provisioning .onnx/.onnx.json files. Thozha distributes neither.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult
from openjarvis.speech.voice_io import require_audio_enabled

_VOICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
_LANGUAGE = re.compile(r"[a-z]{2,3}(?:[-_][A-Za-z0-9]{2,8}){0,2}", re.I)
_MAX_AUDIO = 24 * 1024 * 1024


@dataclass(frozen=True)
class PiperVoice:
    voice_id: str
    language: str


def _trusted_file(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022


@TTSRegistry.register("piper")
class PiperTTSBackend(TTSBackend):
    """Produce WAV bytes without opening any audio device."""

    backend_id = "piper"

    def __init__(
        self,
        *,
        executable: str | None = None,
        model_dir: str | None = None,
        default_voice: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._executable = Path(
            executable or os.environ.get("THOZHA_PIPER_EXECUTABLE", "")
        )
        self._model_dir = Path(
            model_dir or os.environ.get("THOZHA_PIPER_MODEL_DIR", "")
        )
        self._default_voice = default_voice or os.environ.get("THOZHA_PIPER_VOICE", "")
        if not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise ValueError(
                "Piper timeout must be greater than 0 and at most 60 seconds"
            )
        self._timeout = timeout

    def _paths(self, voice_id: str) -> tuple[Path, Path]:
        if not _VOICE_ID.fullmatch(voice_id):
            raise ValueError("invalid Piper voice ID")
        root = self._model_dir
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise ValueError("Piper requires an absolute local model directory")
        if root.stat().st_mode & 0o022:
            raise ValueError(
                "Piper model directory must be protected against shared writes"
            )
        model = root / f"{voice_id}.onnx"
        config = root / f"{voice_id}.onnx.json"
        if not _trusted_file(model) or not _trusted_file(config):
            raise ValueError("Piper models and metadata must be regular files")
        return model, config

    def voices(self) -> list[PiperVoice]:
        if not self._model_dir.is_absolute():
            return []
        out = []
        try:
            candidates = sorted(islice(self._model_dir.iterdir(), 256))
        except OSError:
            return out
        for model in candidates:
            if model.suffix != ".onnx":
                continue
            try:
                _, config = self._paths(model.stem)
                with config.open("rb") as handle:
                    data = handle.read(128 * 1024 + 1)
                if len(data) > 128 * 1024:
                    continue
                language = json.loads(data).get("language", {}).get("code", "")
                if isinstance(language, str) and _LANGUAGE.fullmatch(language):
                    out.append(PiperVoice(model.stem, language.replace("_", "-")))
            except (OSError, ValueError, AttributeError):
                continue
        return out

    def available_voices(self) -> list[str]:
        return [voice.voice_id for voice in self.voices()]

    def health(self) -> bool:
        """Check local provisioning without launching Piper or loading weights."""
        try:
            return (
                self._executable.is_absolute()
                and _trusted_file(self._executable)
                and os.access(self._executable, os.X_OK)
                and bool(self.available_voices())
            )
        except OSError:
            return False

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "",
        speed: float = 1.0,
        output_format: str = "wav",
        cancelled: threading.Event | None = None,
    ) -> TTSResult:
        require_audio_enabled()
        if output_format != "wav":
            raise ValueError("Piper supports WAV output")
        if not text.strip() or len(text) > 5000 or "\x00" in text:
            raise ValueError("Piper text must contain between 1 and 5000 characters")
        if not math.isfinite(speed) or not 0.5 <= speed <= 2.0:
            raise ValueError("Piper speed must be between 0.5 and 2.0")
        if cancelled is not None and cancelled.is_set():
            raise RuntimeError("Piper synthesis cancelled")
        if not self.health():
            raise RuntimeError("Piper executable or local voices are unavailable")
        catalog = self.voices()
        selected = voice_id or self._default_voice
        if not selected:
            selected = next(
                (
                    voice.voice_id
                    for voice in catalog
                    if voice.language.split("-")[0].lower() == "en"
                ),
                "",
            )
        voice = next((voice for voice in catalog if voice.voice_id == selected), None)
        if voice is None:
            raise ValueError("Piper voice is not configured")
        model, config = self._paths(selected)
        with tempfile.TemporaryDirectory(prefix="thozha-piper-") as directory:
            output = Path(directory) / "voice.wav"
            with tempfile.TemporaryFile() as input_file:
                input_file.write(text.encode("utf-8"))
                input_file.seek(0)
                self._run(model, config, output, input_file, speed, cancelled)
            with output.open("rb") as handle:
                audio = handle.read(_MAX_AUDIO + 1)
        if len(audio) > _MAX_AUDIO:
            raise RuntimeError("Piper output exceeded its byte limit")
        try:
            with wave.open(io.BytesIO(audio)) as wav:
                rate = wav.getframerate()
                frames = wav.getnframes()
                if (
                    not 8000 <= rate <= 96000
                    or wav.getnchannels() != 1
                    or wav.getsampwidth() != 2
                    or not frames
                    or len(wav.readframes(frames)) != 2 * frames
                ):
                    raise ValueError("invalid PCM data")
        except (EOFError, wave.Error, ValueError) as exc:
            raise RuntimeError("Piper returned invalid WAV output") from exc
        return TTSResult(
            audio=audio, format="wav", duration_seconds=frames / rate,
            voice_id=selected, sample_rate=rate, metadata={"language": voice.language},
        )

    def _run(self, model, config, output, input_file, speed, cancelled) -> None:
        deadline = time.monotonic() + self._timeout
        with subprocess.Popen(
            [
                str(self._executable), "--model", str(model), "--config", str(config),
                "--output-file", str(output), "--length-scale", str(1 / speed),
            ],
            stdin=input_file, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=output.parent,
            env={"PATH": os.defpath, "PYTHONUTF8": "1"},
        ) as process:
            try:
                while True:
                    if cancelled is not None and cancelled.is_set():
                        raise RuntimeError("Piper synthesis cancelled")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError("Piper synthesis timed out")
                    if output.exists() and output.stat().st_size > _MAX_AUDIO:
                        raise RuntimeError("Piper output exceeded its byte limit")
                    try:
                        result = process.wait(timeout=min(0.1, remaining))
                    except subprocess.TimeoutExpired:
                        continue
                    if result or not output.is_file():
                        raise RuntimeError("Piper failed to produce WAV output")
                    if cancelled is not None and cancelled.is_set():
                        raise RuntimeError("Piper synthesis cancelled")
                    return
            finally:
                if process.poll() is None:
                    process.kill()
