"""
app/api/live_routes.py – WebSocket /ws/live
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, WebSocket

from app.config import SUPPORTED_LANGUAGES, get_settings
from app.llm.base import LLMProvider
from app.llm.factory import build_llm_provider
from app.providers.deepgram_provider import DeepgramProvider
from app.services.auth_service import COOKIE_NAME, decode_access_token
from app.services.live_service import run_live_session
from app.utils.logger import get_logger
from app.utils.security import ALLOWED_LIVE_ENCODINGS

logger = get_logger(__name__)

router = APIRouter(tags=["Live"])


def _get_provider() -> DeepgramProvider:
    s = get_settings()
    return DeepgramProvider(api_key=s.deepgram_api_key, default_model=s.stt_model)


def _get_llm_provider() -> LLMProvider | None:
    return build_llm_provider(get_settings())


@router.websocket("/ws/live")
async def live_ws(
    ws: WebSocket,
    language: str = "en",
    encoding: str = "linear16",
    sample_rate: int = Query(default=16000, ge=8000, le=48000),
    channels: int = Query(default=1, ge=1, le=2),
    smart_format: bool = True,
    interim_results: bool = True,
    endpointing: int | None = Query(default=None, ge=100, le=5000),
    utterance_end_ms: int | None = Query(default=None, ge=1000, le=5000),
    assistant: bool = True,
    provider: DeepgramProvider = Depends(_get_provider),
    llm_provider: LLMProvider | None = Depends(_get_llm_provider),
) -> None:
    """
    WebSocket endpoint for live microphone transcription + optional LLM assistant.

    Query params:
      - language: BCP-47 code (default 'en')
      - encoding: audio encoding (default 'linear16')
      - sample_rate: int Hz (default 16000)
      - channels: 1 or 2 (default 1)
      - smart_format: bool (default true)
      - interim_results: bool (default true)
      - endpointing: ms of silence to end utterance (default 1200)
      - utterance_end_ms: fallback silence gap (default 1500)
      - assistant: bool (default true) – stream LLM replies on final transcripts
    """
    user_id: int | None = None
    token = ws.cookies.get(COOKIE_NAME)
    if not token:
        auth_header = ws.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    if token:
        payload = decode_access_token(token)
        if payload and "sub" in payload:
            try:
                user_id = int(payload["sub"])
            except (TypeError, ValueError):
                user_id = None

    if user_id is None:
        await ws.close(code=1008, reason="Authentication required")
        return

    if (language != "auto" and language not in SUPPORTED_LANGUAGES) or encoding not in ALLOWED_LIVE_ENCODINGS:
        await ws.close(code=1008, reason="Unsupported stream parameters")
        return

    settings = get_settings()
    await run_live_session(
        ws,
        provider,
        llm_provider=llm_provider,
        user_id=user_id,
        assistant_enabled=assistant,
        language=language,
        encoding=encoding,
        sample_rate=sample_rate,
        channels=channels,
        smart_format=smart_format,
        interim_results=interim_results,
        endpointing=endpointing or settings.live_endpointing_ms,
        utterance_end_ms=utterance_end_ms or settings.live_utterance_end_ms,
    )
