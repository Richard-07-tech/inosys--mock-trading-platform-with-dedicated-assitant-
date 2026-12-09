"""v1 Transport routes: /v1/voice/ws, /v1/respond, and /v1/architecture/health."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import get_db, get_session_factory
from app.db.models import MessageFeedback, User
from app.dialog.prompts import (
    SUPPORTED_VOICE_LANGUAGES,
    detect_language_switch_request,
    normalize_language_code,
)
from app.services.auth_service import COOKIE_NAME, decode_access_token, enforce_csrf, get_current_user
from app.services.live_service import is_meaningful_transcript
from app.services.voice_pipeline import VoiceTurnPipeline
from app.utils.logger import get_logger
from app.utils.security import rate_limiter

logger = get_logger(__name__)
router = APIRouter(prefix="/v1", tags=["Architecture v1"])
_MAX_AUDIO_BYTES = 5 * 1024 * 1024  # 5 MB per audio utterance


class RespondRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(..., min_length=1, max_length=128)
    text: str = Field(..., min_length=1, max_length=4000)
    language_code: str = Field(default="en-IN", max_length=16)


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(..., min_length=1, max_length=128)
    rating: Literal["up", "down"]
    message_index: int = Field(..., ge=0, le=10000)
    comment: str | None = Field(default=None, max_length=500)


@router.post("/feedback", dependencies=[Depends(enforce_csrf)])
async def submit_feedback(
    body: FeedbackRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if not rate_limiter.allow(f"v1_feedback:{current_user.id}", 30):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded.",
        )
    row = MessageFeedback(
        user_id=current_user.id,
        session_id=body.session_id.strip(),
        message_index=body.message_index,
        rating=body.rating,
        comment=(body.comment or "").strip() or None,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"id": row.id, "rating": row.rating, "status": "saved"}


@router.get("/architecture/health")
async def architecture_health(request: Request) -> dict:
    meta = getattr(request.app.state, "arch_meta", None)
    if not meta:
        return {"status": "not_initialized"}
    return {"status": "ok", **meta}


@router.post("/respond")
async def respond_v1(
    body: RespondRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if not rate_limiter.allow(f"v1_respond:{current_user.id}", 60):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded.",
        )
    engine = getattr(request.app.state, "dialog_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="Dialog engine unavailable.")

    sid = f"u{current_user.id}:{body.session_id}"
    esc = await engine.check_and_escalate(
        session_id=sid,
        user_text=body.text,
        user_id=current_user.id,
        language_code=body.language_code,
        db=db,
    )
    if esc is not None:
        reply = f"I have escalated this to our {esc['team']} team" + (
            f" under ticket #{esc['ticket_id']}." if esc["ticket_id"] else "."
        )
        return {
            "session_id": body.session_id,
            "reply": reply,
            "language_code": body.language_code,
            "escalated": True,
            "ticket_id": esc["ticket_id"],
            "team": esc["team"],
        }

    chunks: list[str] = []
    async for delta in engine.stream_turn(
        session_id=sid,
        user_text=body.text,
        user_id=current_user.id,
        language_code=body.language_code,
        db=db,
    ):
        chunks.append(delta)
    reply_text = "".join(chunks).strip()
    tool_ticket = engine.get_last_ticket(sid)
    if tool_ticket and tool_ticket.get("ticket_id"):
        return {
            "session_id": body.session_id,
            "reply": reply_text,
            "language_code": body.language_code,
            "escalated": True,
            "ticket_id": tool_ticket["ticket_id"],
            "team": tool_ticket.get("team", "Trading Support"),
        }
    from app.dialog.engine import detect_reply_needs_escalation

    if detect_reply_needs_escalation(reply_text):
        post_esc = await engine.create_escalation_ticket(
            session_id=sid,
            user_text=body.text,
            reason="Assistant escalated query to human support team",
            user_id=current_user.id,
            language_code=body.language_code,
            db=db,
        )
        return {
            "session_id": body.session_id,
            "reply": reply_text,
            "language_code": body.language_code,
            "escalated": True,
            "ticket_id": post_esc["ticket_id"],
            "team": post_esc["team"],
        }
    return {
        "session_id": body.session_id,
        "reply": reply_text,
        "language_code": body.language_code,
        "escalated": False,
        "ticket_id": None,
        "team": "",
    }


_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@router.websocket("/voice/ws")
async def voice_ws_v1(
    ws: WebSocket,
    session_id: str = Query(default=""),
) -> None:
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

    pipeline: VoiceTurnPipeline | None = getattr(ws.app.state, "voice_pipeline", None)
    if pipeline is None:
        await ws.close(code=1013, reason="Voice pipeline unavailable")
        return

    await ws.accept()
    audio_buf = bytearray()
    active_lang = "en-IN"
    raw_sid = session_id.strip()
    scoped_sid = raw_sid if _SESSION_ID_RE.match(raw_sid) else uuid.uuid4().hex
    full_session_id = f"u{user_id}:{scoped_sid}"
    session_store = getattr(ws.app.state, "session_store", None)

    settings = get_settings()
    active_turn_task: asyncio.Task[None] | None = None
    send_lock = asyncio.Lock()

    async def _send_safe(payload: dict) -> None:
        async with send_lock:
            try:
                await ws.send_json(payload)
            except (WebSocketDisconnect, RuntimeError, OSError) as exc:
                logger.debug(
                    "Voice WS send skipped after disconnect (session=%s, type=%s): %s",
                    full_session_id,
                    payload.get("type"),
                    type(exc).__name__,
                )
            except Exception as exc:
                logger.warning(
                    "Voice WS send failed unexpectedly (session=%s, type=%s): %s",
                    full_session_id,
                    payload.get("type"),
                    type(exc).__name__,
                )

    async def _cancel_active_turn(*, notify: bool = False) -> None:
        nonlocal active_turn_task
        if active_turn_task and not active_turn_task.done():
            active_turn_task.cancel()
            try:
                await active_turn_task
            except asyncio.CancelledError:
                pass  # Expected: active turn cancelled on barge-in or disconnect
            except Exception as exc:
                logger.warning(
                    "Voice WS active turn failed during cancel cleanup (session=%s): %s",
                    full_session_id,
                    type(exc).__name__,
                )
            active_turn_task = None
            if notify:
                await _send_safe({"type": "cancelled"})

    def _start_turn(text: str, lang: str, include_tts: bool) -> None:
        nonlocal active_turn_task

        async def _runner() -> None:
            try:
                async with get_session_factory()() as db:
                    async for ev in pipeline.run_text_turn(
                        session_id=full_session_id,
                        user_text=text,
                        user_id=user_id,
                        language_code=lang,
                        include_tts=include_tts,
                        db=db,
                    ):
                        await _send_safe(ev)
            except asyncio.CancelledError:
                logger.info("v1 voice turn cancelled (barge-in)")
                raise
            except Exception as exc:
                logger.warning("v1 voice turn failed: %s", type(exc).__name__)
                await _send_safe(
                    {
                        "type": "error",
                        "message": "Sorry, I had trouble generating a response. Please try again.",
                    }
                )

        active_turn_task = asyncio.create_task(_runner())

    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                chunk = msg["bytes"]
                if len(audio_buf) + len(chunk) > _MAX_AUDIO_BYTES:
                    audio_buf.clear()
                    await _send_safe(
                        {
                            "type": "error",
                            "message": "Audio clip too long (max 5MB).",
                        }
                    )
                    continue
                audio_buf.extend(chunk)
                continue
            raw_text = msg.get("text")
            if raw_text is None:
                continue
            try:
                data = json.loads(raw_text)
            except Exception:
                await _send_safe({"type": "error", "message": "Invalid JSON message."})
                continue
            if not isinstance(data, dict):
                continue
            action = data.get("action")
            if action == "ping":
                await _send_safe({"type": "pong"})
                continue
            if action == "cancel":
                await _cancel_active_turn(notify=True)
                continue
            if action == "reset":
                await _cancel_active_turn(notify=False)
                if session_store is not None:
                    await session_store.delete(full_session_id)
                await _send_safe({"type": "session_reset", "session_id": scoped_sid})
                continue
            if action == "confirm_language":
                proposed = normalize_language_code(str(data.get("language_code") or active_lang))
                active_lang = await pipeline._engine.set_language(
                    session_id=full_session_id,
                    language_code=proposed,
                )
                await _send_safe(
                    {
                        "type": "language_changed",
                        "language_code": active_lang,
                        "language_name": SUPPORTED_VOICE_LANGUAGES[active_lang],
                    }
                )
                continue
            if action == "turn":
                if not rate_limiter.allow(f"v1_ws:{user_id}", 60):
                    await _send_safe(
                        {
                            "type": "error",
                            "message": "Too many requests. Please wait a moment and try again.",
                        }
                    )
                    continue
                user_text = str(data.get("text") or "").strip()
                if not user_text:
                    continue
                if len(user_text) > settings.max_llm_input_chars:
                    await _send_safe(
                        {
                            "type": "error",
                            "message": f"Message is too long (max {settings.max_llm_input_chars} characters).",
                        }
                    )
                    continue
                await _cancel_active_turn(notify=False)
                proposed = detect_language_switch_request(user_text, active_lang)
                if proposed:
                    await _send_safe(
                        {
                            "type": "language_switch_prompt",
                            "current": active_lang,
                            "proposed": proposed,
                            "proposed_name": SUPPORTED_VOICE_LANGUAGES[proposed],
                        }
                    )
                _start_turn(user_text, active_lang, bool(data.get("tts", True)))
            elif action == "flush_audio":
                if not audio_buf:
                    continue
                if not rate_limiter.allow(f"v1_ws:{user_id}", 60):
                    audio_buf.clear()
                    await _send_safe(
                        {
                            "type": "error",
                            "message": "Too many requests. Please wait a moment and try again.",
                        }
                    )
                    continue
                await _cancel_active_turn(notify=False)
                mime = str(data.get("mime_type") or "audio/wav")
                raw_audio = bytes(audio_buf)
                audio_buf.clear()
                try:
                    transcript, detected_lang = await pipeline.transcribe_audio(
                        raw_audio,
                        mime_type=mime,
                        language_code=str(data.get("language_code") or "unknown"),
                    )
                except Exception as exc:
                    logger.warning("v1 voice STT failed: %s", type(exc).__name__)
                    await _send_safe(
                        {
                            "type": "error",
                            "message": "Sorry, speech recognition failed. Please try again or type your message.",
                        }
                    )
                    continue
                if not is_meaningful_transcript(transcript):
                    await _send_safe(
                        {
                            "type": "error",
                            "message": "Sorry, I didn't catch that, could you repeat?",
                        }
                    )
                    continue
                if len(transcript) > settings.max_llm_input_chars:
                    transcript = transcript[: settings.max_llm_input_chars]
                norm_detected = normalize_language_code(detected_lang)
                if norm_detected != active_lang and detected_lang in SUPPORTED_VOICE_LANGUAGES:
                    await _send_safe(
                        {
                            "type": "language_switch_prompt",
                            "current": active_lang,
                            "proposed": norm_detected,
                            "proposed_name": SUPPORTED_VOICE_LANGUAGES[norm_detected],
                        }
                    )
                await _send_safe(
                    {
                        "type": "transcript",
                        "transcript": transcript,
                        "language_code": active_lang,
                    }
                )
                _start_turn(transcript, active_lang, bool(data.get("tts", True)))
    except WebSocketDisconnect:
        pass  # Expected: client closed voice WebSocket cleanly
    except Exception as exc:
        logger.warning("v1 voice WebSocket unexpected error: %s", type(exc).__name__)
    finally:
        await _cancel_active_turn(notify=False)
