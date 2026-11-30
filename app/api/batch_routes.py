"""
app/api/batch_routes.py – POST /transcribe, GET /export/{job_id}
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import SUPPORTED_LANGUAGES, get_settings
from app.db.database import get_db
from app.db.models import User
from app.llm.base import LLMAuthError, LLMProvider, LLMProviderError
from app.llm.factory import build_llm_provider
from app.providers.deepgram_provider import DeepgramProvider
from app.services.assistant_service import ConversationSession
from app.services.auth_service import enforce_csrf, get_optional_user
from app.services.batch_service import get_cached_result, run_batch_transcription
from app.utils.formatters import to_json, to_srt, to_txt
from app.utils.logger import get_logger
from app.utils.security import enforce_rate_limit, redact_pii, validate_llm_input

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


class ChatRequest(BaseModel):
    text: str = Field(..., min_length=1, description="Final transcript text to send to LLM")


# ── POST /transcribe ──────────────────────────────────────────────────────────

@router.post(
    "/transcribe",
    summary="Transcribe an audio/video file",
    response_description="Full transcript with word timestamps, confidence, and language",
    dependencies=[Depends(enforce_rate_limit)],
)
async def transcribe(
    file: Annotated[UploadFile, File(description="Audio/video file (mp3/wav/m4a/mp4/webm)")],
    language: Annotated[str, Form()] = "en",
    smart_format: Annotated[bool, Form()] = True,
    punctuate: Annotated[bool, Form()] = True,
    diarize: Annotated[bool, Form()] = False,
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

@router.get(
    "/export/{job_id}",
    summary="Export a completed transcription as txt, srt, or json",
    dependencies=[Depends(enforce_rate_limit)],
)
async def export(
    job_id: str,
    fmt: str = "json",
) -> Response:
    result = get_cached_result(job_id)

    fmt = fmt.lower()
    if fmt == "txt":
        return PlainTextResponse(to_txt(result), media_type="text/plain")
    elif fmt == "srt":
        return Response(
            to_srt(result),
            media_type="text/srt",
            headers={"Content-Disposition": f'attachment; filename="{job_id}.srt"'},
        )
    elif fmt == "json":
        return Response(
            to_json(result),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{job_id}.json"'},
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown format '{fmt}'. Use: txt, srt, json",
        )


# ── POST /chat & POST /chat/stream ────────────────────────────────────────────

@router.post(
    "/chat",
    summary="Send a final transcript to the LLM assistant (escalation-aware)",
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def chat_with_llm(
    body: ChatRequest,
    llm: LLMProvider = Depends(_get_llm),
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    try:
        validated = validate_llm_input(body.text, settings.max_llm_input_chars)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    safe_text = redact_pii(validated)
    session = ConversationSession(
        llm,
        max_turns=settings.llm_max_history_turns,
        max_input_chars=settings.max_llm_input_chars,
        max_tokens=settings.llm_max_tokens,
    )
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

    return {
        "reply": res.spoken_response,
        "provider": res.provider_used or llm.name,
        "escalated": res.escalated,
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
    llm: LLMProvider = Depends(_get_llm),
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    settings = get_settings()
    try:
        validated = validate_llm_input(body.text, settings.max_llm_input_chars)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    safe_text = redact_pii(validated)
    session = ConversationSession(
        llm,
        max_turns=settings.llm_max_history_turns,
        max_input_chars=settings.max_llm_input_chars,
        max_tokens=settings.llm_max_tokens,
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
        except LLMProviderError as exc:
            yield f"data: [ERROR] {exc}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ── GET /languages ────────────────────────────────────────────────────────────

@router.get("/languages", summary="List supported languages")
async def list_languages() -> dict[str, Any]:
    return {"languages": SUPPORTED_LANGUAGES}


# ── GET /health ───────────────────────────────────────────────────────────────

@router.get("/health", summary="Health check")
async def health() -> dict[str, str]:
    return {"status": "ok"}
