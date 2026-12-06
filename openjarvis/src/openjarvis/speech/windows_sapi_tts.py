"""Local Windows Speech API text-to-speech adapter.

SpeechSynthesizer writes a WAV file inside the owner's private OpenJarvis
directory. Text is passed to a fixed PowerShell program over stdin, never in
the process command line. No audio device is opened by this backend.
"""

from __future__ import annotations

import base64
import io
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

from openjarvis.core.config import get_data_dir
from openjarvis.core.registry import TTSRegistry
from openjarvis.security.private_files import ensure_private_directory
from openjarvis.speech.tts import TTSBackend, TTSResult
from openjarvis.speech.voice_io import require_audio_enabled

_MAX_AUDIO_BYTES = 24 * 1024 * 1024
_MAX_TEXT_CHARS = 5000
_TIMEOUT_SECONDS = 90.0
_POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$encoded = [Console]::In.ReadToEnd()
$text = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $synth.Rate = [Math]::Max(-10, [Math]::Min(10, [int]$env:THOZHA_SAPI_RATE))
    $voice = $env:THOZHA_SAPI_VOICE
    if ($voice) { $synth.SelectVoice($voice) }
    $synth.SetOutputToWaveFile($env:THOZHA_SAPI_OUTPUT)
    $synth.Speak($text)
}
finally {
    $synth.Dispose()
}
""".strip()


def _powershell_executable() -> str | None:
    if os.name != "nt":
        return None
    candidate = shutil.which("powershell.exe")
    if candidate:
        return candidate
    root = os.environ.get("SYSTEMROOT", r"C:\Windows")
    fallback = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(fallback) if fallback.is_file() else None


@TTSRegistry.register("windows_sapi")
class WindowsSapiTTSBackend(TTSBackend):
    """Use the installed Windows system speech voice and return validated PCM WAV."""

    backend_id = "windows_sapi"

    def __init__(self, *, timeout: float = _TIMEOUT_SECONDS) -> None:
        if not math.isfinite(timeout) or not 0 < timeout <= 180:
            raise ValueError("Windows SAPI timeout must be between 0 and 180 seconds")
        self._timeout = timeout

    def health(self) -> bool:
        return _powershell_executable() is not None

    def available_voices(self) -> list[str]:
        # Avoid starting a PowerShell process merely to enumerate system voices.
        # The native provider selects the Windows default unless a voice name is
        # explicitly configured and validated by SpeechSynthesizer.
        return []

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
            raise ValueError("Windows SAPI supports WAV output")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > _MAX_TEXT_CHARS
            or "\x00" in text
        ):
            raise ValueError("Speech text must contain between 1 and 5000 characters")
        if not math.isfinite(speed) or not 0.5 <= speed <= 2.0:
            raise ValueError("Speech speed must be between 0.5 and 2.0")
        if cancelled is not None and cancelled.is_set():
            raise RuntimeError("Windows SAPI synthesis cancelled")
        executable = _powershell_executable()
        if executable is None:
            raise RuntimeError("Windows PowerShell is unavailable")

        private_root = Path(get_data_dir()) / "speech-tmp"
        ensure_private_directory(private_root, parents=True)
        with tempfile.TemporaryDirectory(prefix="sapi-", dir=private_root) as folder:
            output = Path(folder) / "speech.wav"
            env = {
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
                "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
                "PATH": os.environ.get("PATH", ""),
                "USERPROFILE": os.environ.get("USERPROFILE", ""),
                "APPDATA": os.environ.get("APPDATA", ""),
                "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
                "TEMP": folder,
                "TMP": folder,
                "THOZHA_SAPI_OUTPUT": str(output),
                "THOZHA_SAPI_RATE": str(round((speed - 1.0) * 10)),
                "THOZHA_SAPI_VOICE": voice_id if len(voice_id) <= 128 else "",
            }
            startupinfo = None
            creationflags = 0
            if os.name == "nt":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            encoded_text = base64.b64encode(text.strip().encode("utf-8"))
            process = subprocess.Popen(
                [
                    executable,
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _POWERSHELL_SCRIPT,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                cwd=folder,
                env=env,
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
            deadline = time.monotonic() + self._timeout
            pending_input: bytes | None = encoded_text
            try:
                while True:
                    if cancelled is not None and cancelled.is_set():
                        raise RuntimeError("Windows SAPI synthesis cancelled")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError("Windows SAPI synthesis timed out")
                    try:
                        _stdout, stderr = process.communicate(
                            input=pending_input,
                            timeout=min(0.2, remaining),
                        )
                        break
                    except subprocess.TimeoutExpired:
                        pending_input = None
                if process.returncode != 0:
                    detail = (stderr or b"")[-2048:].decode("utf-8", errors="replace")
                    raise RuntimeError(
                        "Windows SAPI synthesis failed"
                        + (f": {detail.strip()}" if detail else "")
                    )
                if cancelled is not None and cancelled.is_set():
                    raise RuntimeError("Windows SAPI synthesis cancelled")
                if not output.is_file() or output.stat().st_size > _MAX_AUDIO_BYTES:
                    raise RuntimeError(
                        "Windows SAPI returned no WAV or exceeded the audio limit"
                    )
                audio = output.read_bytes()
                with wave.open(io.BytesIO(audio), "rb") as wav:
                    sample_rate = wav.getframerate()
                    channels = wav.getnchannels()
                    sample_width = wav.getsampwidth()
                    frames = wav.getnframes()
                    duration = frames / sample_rate if sample_rate else 0.0
                    pcm = wav.readframes(frames)
                if (
                    not 8000 <= sample_rate <= 96000
                    or channels not in {1, 2}
                    or sample_width != 2
                    or not frames
                    or len(pcm) != frames * channels * sample_width
                    or not 0 < duration <= 600
                    or not any(pcm)
                ):
                    raise RuntimeError(
                        "Windows SAPI returned invalid or silent WAV audio"
                    )
            except BaseException:
                if process.poll() is None:
                    process.kill()
                try:
                    process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                raise

        return TTSResult(
            audio=audio,
            format="wav",
            duration_seconds=duration,
            voice_id=voice_id or "Windows default voice",
            sample_rate=sample_rate,
            metadata={"backend": self.backend_id, "channels": channels},
        )
