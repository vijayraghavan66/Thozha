"""Owner-session authenticated speech routes for the Thozha Web Workspace."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

MAX_WEB_TTS_TEXT_CHARS = 5_000
MAX_WEB_TTS_AUDIO_BYTES = 32 * 1024 * 1024


class WebSpeechSynthesize(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)

    model_config = ConfigDict(extra="forbid")


def create_web_speech_router(require_web_session: Callable[..., Any]) -> APIRouter:
    """Expose bounded transcription through the browser's Web-session boundary."""
    if require_web_session is None:
        raise ValueError("require_web_session dependency is required")

    router = APIRouter(prefix="/v1/web/speech", tags=["web-speech"])

    @router.post("/transcribe")
    async def web_transcribe_speech(
        request: Request,
        response: Response,
        _principal=Depends(require_web_session),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        from openjarvis.server.api_routes import transcribe_speech

        return await transcribe_speech(request)

    @router.post("/synthesize")
    async def web_synthesize_speech(
        body: WebSpeechSynthesize,
        request: Request,
        _principal=Depends(require_web_session),
    ) -> Response:
        """Return bounded configured-host WAV only after an owner Web-session POST."""
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Speech text must not be blank")
        if len(text) > MAX_WEB_TTS_TEXT_CHARS:
            raise HTTPException(status_code=413, detail="Speech text exceeds the 5000 character limit")

        from openjarvis.server.api_routes import SpeechSynthesizeRequest, synthesize_speech

        audio_response = await synthesize_speech(
            request,
            SpeechSynthesizeRequest(text=text),
        )
        audio = getattr(audio_response, "body", None)
        media_type = getattr(audio_response, "media_type", None)
        if not isinstance(audio, bytes) or media_type != "audio/wav":
            raise HTTPException(status_code=502, detail="Speech synthesis returned an invalid audio response")
        if len(audio) > MAX_WEB_TTS_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Generated speech exceeds the 32 MiB limit")
        audio_response.headers["Cache-Control"] = "no-store"
        audio_response.headers["X-Content-Type-Options"] = "nosniff"
        return audio_response

    return router


__all__ = ["create_web_speech_router"]
