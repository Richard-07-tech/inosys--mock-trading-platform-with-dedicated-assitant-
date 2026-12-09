"""
app/api/batch_routes.py – POST /transcribe, GET /export/{job_id}
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import SUPPORTED_LANGUAGES, get_app_behavior, get_settings
from app.core.sessions import SessionState
from app.db.database import get_db
from app.db.models import User
from app.llm.base import LLMAuthError, LLMProvider, LLMProviderError
from app.llm.factory import build_llm_provider
from app.providers.deepgram_provider import DeepgramProvider
from app.services.assistant_service import ConversationSession
from app.services.auth_service import enforce_csrf, get_current_user, get_optional_user
from app.services.batch_service import get_cached_result, run_batch_transcription
from app.utils.formatters import to_csv, to_json, to_srt, to_txt
from app.utils.logger import get_logger
from app.utils.security import (
    ALLOWED_INDICATORS,
    ALLOWED_TERMINAL_PAIRS,
    ALLOWED_TIMEFRAMES,
    enforce_rate_limit,
    redact_pii,
    sanitize_header_value,
    validate_llm_input,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["Batch"])


def _get_provider() -> DeepgramProvider:
    s = get_settings()
    return DeepgramProvider(api_key=s.deepgram_api_key, default_model=s.stt_model)


def _get_llm() -> LLMProvider:
    llm = build_llm_provider(get_settings())
    if llm is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No LLM provider configured. Set GROQ_API_KEY in .env.",
        )
    return llm


class TerminalContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair: str = Field(..., min_length=3, max_length=20)
    timeframe: str = Field(..., min_length=2, max_length=4)
    indicators: list[str] = Field(default_factory=list, max_length=6)
    data_mode: Literal["live", "simulated"] = "live"
    last_price: float | None = Field(default=None, ge=0.0, le=1e12)
    change_pct: float | None = Field(default=None, ge=-100.0, le=10000.0)

    @field_validator("pair")
    @classmethod
    def validate_pair(cls, v: str) -> str:
        if v not in ALLOWED_TERMINAL_PAIRS:
            raise ValueError("Unsupported trading pair.")
        return v

    @field_validator("timeframe")
    @classmethod
    def validate_timeframe(cls, v: str) -> str:
        if v not in ALLOWED_TIMEFRAMES:
            raise ValueError("Unsupported timeframe.")
        return v

    @field_validator("indicators")
    @classmethod
    def validate_indicators(cls, v: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in v:
            upper = item.strip().upper()
            if upper not in ALLOWED_INDICATORS:
                raise ValueError("Unsupported indicator.")
            if upper not in cleaned:
                cleaned.append(upper)
        return cleaned


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=4000, description="Final transcript text to send to LLM")
    terminal_context: TerminalContext | None = None
    session_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]{8,64}$",
        description="Optional client session ID for isolated single-session memory",
    )


def _compose_chat_input(validated_text: str, ctx: TerminalContext | None) -> str:
    if ctx is None:
        return validated_text
    inds = ", ".join(ctx.indicators) if ctx.indicators else "None"
    parts = [
        f"Pair: {ctx.pair}",
        f"Timeframe: {ctx.timeframe}",
        f"Indicators: {inds}",
        f"Feed: {ctx.data_mode}",
    ]
    if ctx.last_price is not None:
        parts.append(f"Last Price: {ctx.last_price}")
    if ctx.change_pct is not None:
        parts.append(f"24h Change: {ctx.change_pct:+.2f}%")
    return f"{validated_text} ({', '.join(parts)})"


# ── POST /transcribe ──────────────────────────────────────────────────────────


@router.post(
    "/transcribe",
    summary="Transcribe an audio/video file",
    response_description="Full transcript with word timestamps, confidence, and language",
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def transcribe(
    file: Annotated[UploadFile, File(description="Audio/video file (mp3/wav/m4a/mp4/webm)")],
    language: Annotated[str, Form()] = "en",
    smart_format: Annotated[bool, Form()] = True,
    punctuate: Annotated[bool, Form()] = True,
    diarize: Annotated[bool, Form()] = False,
    user: User = Depends(get_current_user),
    provider: DeepgramProvider = Depends(_get_provider),
) -> JSONResponse:
    if language != "auto" and language not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported language '{language}'. Supported: {list(SUPPORTED_LANGUAGES.keys())}",
        )

    effective_lang = "en" if language == "auto" else language

    result = await run_batch_transcription(
        file,
        provider,
        language=effective_lang,
        smart_format=smart_format,
        punctuate=punctuate,
        diarize=diarize,
    )

    # Remove raw provider response from default output (available via /export)
    response_data = {k: v for k, v in result.items() if k != "raw"}
    return JSONResponse(content=response_data)


# ── GET /export/{job_id} ──────────────────────────────────────────────────────

_SAFE_JOB_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


@router.get(
    "/export/{job_id}",
    summary="Export a completed transcription as txt, srt, csv, or json",
    dependencies=[Depends(enforce_rate_limit)],
)
async def export(
    job_id: str,
    fmt: str = "json",
) -> Response:
    if not _SAFE_JOB_ID_RE.match(job_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid job_id format.",
        )
    result = get_cached_result(job_id)

    fmt = fmt.lower().strip()
    safe_name = sanitize_header_value(job_id)
    if fmt == "txt":
        return PlainTextResponse(to_txt(result), media_type="text/plain; charset=utf-8")
    elif fmt == "srt":
        return Response(
            to_srt(result),
            media_type="text/srt; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.srt"'},
        )
    elif fmt == "csv":
        return Response(
            to_csv(result),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.csv"'},
        )
    elif fmt == "json":
        return Response(
            to_json(result),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.json"'},
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unknown format. Use: txt, srt, csv, json",
        )


# ── POST /chat & POST /chat/stream ────────────────────────────────────────────


@router.post(
    "/chat",
    summary="Send a final transcript to the LLM assistant (escalation-aware)",
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def chat_with_llm(
    body: ChatRequest,
    request: Request,
    llm: LLMProvider = Depends(_get_llm),
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    try:
        validated = validate_llm_input(body.text, settings.max_llm_input_chars)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    safe_text = redact_pii(_compose_chat_input(validated, body.terminal_context))
    session = ConversationSession(
        llm,
        max_turns=settings.llm_max_history_turns,
        max_input_chars=settings.max_llm_input_chars,
        max_tokens=settings.llm_max_tokens,
        retriever=getattr(request.app.state, "retriever", None),
    )

    session_store = getattr(request.app.state, "session_store", None)
    scoped_key = f"u{user.id}:{body.session_id}" if (user and body.session_id) else None
    stored_state: SessionState | None = None
    if session_store is not None and scoped_key:
        stored_state = await session_store.get(scoped_key)
        if stored_state:
            if stored_state.history:
                session.load_history(stored_state.history)
            if stored_state.disclaimer_shown:
                session.set_disclaimer_shown(True)

    try:
        res = await session.evaluate_reply(
            safe_text,
            db=db,
            user_id=user.id if user else None,
        )
    except LLMAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    except LLMProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    if session_store is not None and scoped_key and res.spoken_response:
        state = stored_state or SessionState(session_id=scoped_key)
        state.history = session.history
        state.disclaimer_shown = session.disclaimer_shown
        await session_store.save(state, ttl_seconds=get_app_behavior().session.ttl_seconds)

    return {
        "reply": res.spoken_response,
        "provider": res.provider_used or llm.name,
        "escalated": res.escalated,
        "contains_advice": res.contains_advice,
        "ticket_id": res.ticket_id,
        "team": res.team,
    }


@router.post(
    "/chat/stream",
    summary="Stream an LLM assistant reply for a final transcript (SSE)",
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def stream_chat_with_llm(
    body: ChatRequest,
    request: Request,
    llm: LLMProvider = Depends(_get_llm),
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    settings = get_settings()
    try:
        validated = validate_llm_input(body.text, settings.max_llm_input_chars)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    safe_text = redact_pii(_compose_chat_input(validated, body.terminal_context))
    session = ConversationSession(
        llm,
        max_turns=settings.llm_max_history_turns,
        max_input_chars=settings.max_llm_input_chars,
        max_tokens=settings.llm_max_tokens,
        retriever=getattr(request.app.state, "retriever", None),
    )

    async def event_stream():
        try:
            res = await session.evaluate_reply(
                safe_text,
                db=db,
                user_id=user.id if user else None,
            )
            words = res.spoken_response.split(" ")
            for i, word in enumerate(words):
                tok = word if i == 0 else " " + word
                yield f"data: {tok}\n\n"
            yield "data: [DONE]\n\n"
        except LLMProviderError:
            yield "data: [ERROR] Assistant request failed.\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ── GET /languages ────────────────────────────────────────────────────────────


@router.get("/languages", summary="List supported languages")
async def list_languages() -> dict[str, Any]:
    return {"languages": SUPPORTED_LANGUAGES}


# ── GET /health ───────────────────────────────────────────────────────────────


@router.get("/health", summary="Health check")
async def health() -> dict[str, str]:
    return {"status": "ok"}
