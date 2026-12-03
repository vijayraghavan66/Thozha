"""Owner-session authenticated speech routes for the Thozha Web Workspace."""

from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Depends, Request, Response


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

    return router


__all__ = ["create_web_speech_router"]
