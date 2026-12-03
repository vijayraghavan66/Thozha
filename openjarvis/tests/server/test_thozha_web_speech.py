"""Silent tests for the owner-authenticated Web TTS route."""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.auth_middleware import AuthMiddleware
from openjarvis.server.thozha_web_auth import (
    LoginRateLimiter,
    WebAuthConfig,
    WebAuthContext,
    WebSessionStore,
    hash_password,
    install_web_auth,
)
from openjarvis.server.thozha_web_speech import create_web_speech_router
from openjarvis.speech.tts import TTSResult

ORIGIN = "https://thozha.test"
OWNER = "owner-local"
HOST_API_KEY = "host-api-key-not-for-the-browser"


class FakeTTSBackend:
    backend_id = "kokoro"

    def __init__(self, audio: bytes = b"fixture-wav") -> None:
        self.audio = audio
        self.calls: list[tuple[str, dict[str, object]]] = []

    def synthesize(self, text: str, **kwargs) -> TTSResult:
        self.calls.append((text, kwargs))
        return TTSResult(audio=self.audio, format="wav", sample_rate=24000)


def _app(tmp_path: Path, backend) -> tuple[FastAPI, WebSessionStore]:
    config = WebAuthConfig(
        owner_id=OWNER,
        password_hash=hash_password(
            "a sufficiently long local passphrase", salt=b"s" * 16, iterations=100_000
        ),
        origin=ORIGIN,
        session_ttl_seconds=120,
        login_attempts=10,
        login_window_seconds=60,
        database_path=tmp_path / "web_sessions.db",
    )
    store = WebSessionStore(config.database_path)
    auth_context = WebAuthContext(
        config,
        store,
        LoginRateLimiter(max_attempts=10, window_seconds=60),
        time.time,
    )
    app = FastAPI()
    app.state.thozha_web_auth = auth_context
    app.state.tts_backend = backend
    app.state.tts_resolved = True
    install_web_auth(app, config=config, store=store)
    from openjarvis.server.thozha_web_auth import require_web_session

    app.include_router(create_web_speech_router(require_web_session))
    app.add_middleware(AuthMiddleware, api_key=HOST_API_KEY)
    return app, store


def _login(client) -> str:
    response = client.post(
        "/v1/web/session/login",
        headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
        json={"username": OWNER, "password": "a sufficiently long local passphrase"},
    )
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _headers(csrf: str, *, origin: str = ORIGIN) -> dict[str, str]:
    return {
        "Origin": origin,
        "Sec-Fetch-Site": "same-origin",
        "X-Thozha-CSRF": csrf,
    }


def test_synthesis_requires_web_session_origin_and_csrf_without_host_api_key(tmp_path):
    backend = FakeTTSBackend()
    app, store = _app(tmp_path, backend)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            path = "/v1/web/speech/synthesize"
            assert client.post(path, json={"text": "Hello"}).status_code == 401
            assert backend.calls == []
            csrf = _login(client)
            response = client.post(
                path,
                headers=_headers(csrf) | {"Content-Type": "application/json; charset=utf-8"},
                json={"text": "Hello from a completed response."},
            )
            assert response.status_code == 200
            assert response.content == b"fixture-wav"
            assert response.headers["content-type"] == "audio/wav"
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert backend.calls == [("Hello from a completed response.", {
                "voice_id": "",
                "speed": 1.0,
                "output_format": "wav",
            })]

            wrong_origin = client.post(
                path,
                headers=_headers(csrf, origin="https://attacker.test"),
                json={"text": "Do not synthesize this."},
            )
            bad_csrf = client.post(
                path,
                headers=_headers("wrong-token"),
                json={"text": "Do not synthesize this either."},
            )
            assert wrong_origin.status_code == 403
            assert bad_csrf.status_code == 403
            assert len(backend.calls) == 1
    finally:
        store.close()


def test_synthesis_rejects_oversized_text_and_audio(tmp_path, monkeypatch):
    from openjarvis.server import thozha_web_speech

    backend = FakeTTSBackend(audio=b"too-large")
    app, store = _app(tmp_path, backend)
    monkeypatch.setattr(thozha_web_speech, "MAX_WEB_TTS_AUDIO_BYTES", 4)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            csrf = _login(client)
            headers = _headers(csrf)
            path = "/v1/web/speech/synthesize"
            oversized_text = client.post(path, headers=headers, json={"text": "x" * 5001})
            assert oversized_text.status_code == 413
            assert backend.calls == []

            oversized_audio = client.post(path, headers=headers, json={"text": "Short text"})
            assert oversized_audio.status_code == 413
            assert oversized_audio.content != b"too-large"
            assert len(backend.calls) == 1
    finally:
        store.close()


def test_synthesis_rejects_declared_oversize_before_reading_body(tmp_path):
    backend = FakeTTSBackend()
    app, store = _app(tmp_path, backend)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            csrf = _login(client)
            response = client.post(
                "/v1/web/speech/synthesize",
                content=b'{"text":"Hello"}',
                headers={
                    **_headers(csrf),
                    "Content-Type": "application/json",
                    "Content-Length": str(32 * 1024 + 1),
                },
            )
            assert response.status_code == 413
            assert backend.calls == []
    finally:
        store.close()


def test_synthesis_rejects_chunked_oversize_body(tmp_path):
    backend = FakeTTSBackend()
    app, store = _app(tmp_path, backend)

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            login = await client.post(
                "/v1/web/session/login",
                headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
                json={"username": OWNER, "password": "a sufficiently long local passphrase"},
            )
            assert login.status_code == 200
            csrf = login.json()["csrf_token"]

            async def body_chunks():
                yield b'{"text":"'
                yield b"x" * (32 * 1024)
                yield b'"}'

            response = await client.post(
                "/v1/web/speech/synthesize",
                content=body_chunks(),
                headers=_headers(csrf) | {"Content-Type": "application/json"},
            )
            assert response.status_code == 413
            assert backend.calls == []

    try:
        asyncio.run(scenario())
    finally:
        store.close()


def test_cancelled_web_synthesis_signals_cooperative_backend(tmp_path):
    class CooperativeTTSBackend(FakeTTSBackend):
        def __init__(self) -> None:
            super().__init__()
            self.started = threading.Event()
            self.cancelled = threading.Event()

        def synthesize(self, text: str, *, cancelled=None, **kwargs) -> TTSResult:
            self.calls.append((text, kwargs))
            assert cancelled is not None
            self.started.set()
            if cancelled.wait(timeout=5):
                self.cancelled.set()
                raise RuntimeError("fixture cancelled")
            return TTSResult(audio=b"fixture-wav", format="wav", sample_rate=24000)

    backend = CooperativeTTSBackend()
    app, store = _app(tmp_path, backend)

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            login = await client.post(
                "/v1/web/session/login",
                headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
                json={"username": OWNER, "password": "a sufficiently long local passphrase"},
            )
            assert login.status_code == 200
            request = asyncio.create_task(
                client.post(
                    "/v1/web/speech/synthesize",
                    headers=_headers(login.json()["csrf_token"]),
                    json={"text": "A response the user stops."},
                )
            )
            assert await asyncio.to_thread(backend.started.wait, 3)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert await asyncio.to_thread(backend.cancelled.wait, 3)

    try:
        asyncio.run(scenario())
    finally:
        store.close()
