"""
app/services/live_service.py – WebSocket bridge: browser ↔ Deepgram live API ↔ LLM.

Browser sends raw PCM audio chunks (linear16, 16kHz, mono).
Backend forwards them to Deepgram, echoes transcript events back as JSON,
sends FINAL transcripts to the LLM, and cancels in-flight LLM streams if
the user starts speaking again.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, AsyncIterator

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app.config import get_settings
from app.db.database import get_session_factory
from app.llm.base import LLMProvider, LLMProviderError
from app.providers.base import STTProvider
from app.services.assistant_service import ConversationSession
from app.services.escalation_service import has_disclaimer_caveat
from app.services.live_streaming import (
    build_classifier_llm,
    get_localized_recovery_fallback,
    stream_live_turn_with_classifier,
)
from app.utils.logger import get_logger
from app.utils.security import SlidingWindowRateLimiter, rate_limiter

logger = get_logger(__name__)

# How often (seconds) to send a keepalive ping to the browser
KEEPALIVE_INTERVAL = 10
# Short post-speech_final debounce (ms) to merge rapid back-to-back Deepgram final
# fragments without repeating Deepgram's full endpointing silence window.
LIVE_FLUSH_DEBOUNCE_MS = 150
_MAX_WS_FRAME_BYTES = 64 * 1024
_MAX_WS_FRAMES_PER_SEC = 100
_FILLER_WORDS = frozenset(
    {
        # Pure non-lexical hesitation sounds (and elongated variants) only.
        # Real short replies (e.g. Hindi "accha"/"toh"/"arre"/"matlab",
        # Tamil "seri"/"apram"/"adhu") are treated as normal speech.
        "ah",
        "ahh",
        "ahhh",
        "er",
        "err",
        "erm",
        "ermm",
        "hm",
        "hmm",
        "hmmm",
        "mm",
        "mmm",
        "mmmm",
        "uh",
        "uhh",
        "uhhh",
        "um",
        "umm",
        "ummm",
    }
)


def is_filler_only_transcript(text: str) -> bool:
    """Return True when text consists solely of hesitation/floor-holding filler words."""
    words = re.findall(r"[a-z0-9\u0900-\u0d7f]+", (text or "").casefold())
    return bool(words) and all(word in _FILLER_WORDS for word in words)


def is_meaningful_transcript(text: str) -> bool:
    """Reject blank, filler-only, and single-character voice results (supports Latin & Indic scripts)."""
    words = re.findall(r"[a-z0-9\u0900-\u0d7f]+", (text or "").casefold())
    return any(len(word) > 1 and word not in _FILLER_WORDS for word in words)


async def _browser_audio_gen(ws: WebSocket) -> AsyncIterator[bytes]:
    """Yield raw audio bytes received from the browser WebSocket with frame & rate guards."""
    frame_limiter = SlidingWindowRateLimiter(window_seconds=1)
    try:
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive(), timeout=30.0)
            except asyncio.TimeoutError:
                logger.info("Browser audio timed out (30s silence), ending stream")
                return
            if msg.get("type") == "websocket.disconnect":
                logger.info("Browser disconnected during live stream")
                return
            if "text" in msg and msg["text"] is not None:
                # Reject unexpected or oversized text frames
                logger.warning("Rejected unexpected WebSocket text frame")
                await ws.close(code=1008, reason="Text frames not accepted")
                return
            data = msg.get("bytes")
            if data is None:
                continue
            if len(data) > _MAX_WS_FRAME_BYTES:
                logger.warning("Rejected oversized WebSocket audio frame (%d bytes)", len(data))
                await ws.close(code=1009, reason="Audio frame too large")
                return
            if not frame_limiter.allow("ws_frame", _MAX_WS_FRAMES_PER_SEC):
                logger.warning("WebSocket frame rate limit exceeded")
                await ws.close(code=1008, reason="Frame rate limit exceeded")
                return
            yield data
    except WebSocketDisconnect:
        logger.info("Browser disconnected during live stream")
        return
    except Exception as exc:
        logger.warning("Audio generator error: %s", type(exc).__name__)
        return


async def run_live_session(
    ws: WebSocket,
    provider: STTProvider,
    *,
    llm_provider: LLMProvider | None = None,
    user_id: int | None = None,
    assistant_enabled: bool = True,
    language: str = "en",
    encoding: str = "linear16",
    sample_rate: int = 16000,
    channels: int = 1,
    smart_format: bool = True,
    interim_results: bool = True,
    endpointing: int = 300,
    utterance_end_ms: int = 1500,
) -> None:
    """
    Main live session handler.

    1. Rate-limit & accept the WebSocket from the browser.
    2. Pipe audio → DeepgramProvider.stream_live() → events → browser.
    3. Accumulate final fragments until Deepgram marks the utterance complete.
    """
    settings = get_settings()
    client_ip = ws.client.host if ws.client else "unknown"
    if not rate_limiter.allow(client_ip, settings.rate_limit_rpm):
        await ws.close(code=1008, reason="Rate limit exceeded")
        return

    await ws.accept()
    logger.info(
        "live session started | lang=%s enc=%s sr=%d assistant=%s",
        language,
        encoding,
        sample_rate,
        bool(assistant_enabled and llm_provider),
    )

    async def send_json_safe(payload: dict[str, Any]) -> None:
        if ws.client_state == WebSocketState.CONNECTED:
            try:
                await ws.send_text(json.dumps(payload))
            except Exception as exc:
                logger.debug("send_json_safe failed: %s", exc)

    session = (
        ConversationSession(
            llm_provider,
            max_turns=settings.llm_max_history_turns,
            max_input_chars=settings.max_llm_input_chars,
            max_tokens=settings.llm_max_tokens,
        )
        if (assistant_enabled and llm_provider is not None)
        else None
    )
    active_llm_task: asyncio.Task[None] | None = None
    pending_flush_task: asyncio.Task[None] | None = None
    final_fragments: list[str] = []
    last_speech_final_at: float | None = None
    filler_hold_started_at: float | None = None
    filler_hold_ms = int(getattr(settings, "live_filler_hold_ms", 800))
    filler_max_hold_ms = int(getattr(settings, "live_filler_max_hold_ms", 2500))

    def append_final_fragment(text: str) -> None:
        if not text:
            return
        accumulated = " ".join(final_fragments).strip()
        if text == accumulated or accumulated.endswith(text):
            return
        if accumulated and text.startswith(accumulated):
            remainder = text[len(accumulated) :].strip()
            if remainder:
                final_fragments.append(remainder)
            return
        if not final_fragments or final_fragments[-1] != text:
            final_fragments.append(text)

    async def flush_utterance() -> str | None:
        if not final_fragments:
            await send_json_safe({"type": "utterance_end"})
            return None

        transcript = " ".join(final_fragments).strip()
        final_fragments.clear()
        if is_meaningful_transcript(transcript):
            await send_json_safe({"type": "final", "transcript": transcript, "speech_final": True})
            return transcript
        else:
            await send_json_safe({"type": "utterance_end"})
            return None

    async def cancel_active_llm() -> None:
        nonlocal active_llm_task
        if active_llm_task is not None and not active_llm_task.done():
            active_llm_task.cancel()
            try:
                await active_llm_task
            except asyncio.CancelledError:
                pass  # Expected: LLM task cancelled on barge-in or disconnect
            await send_json_safe({"type": "llm_cancelled"})
        active_llm_task = None

    async def dispatch_utterance() -> None:
        nonlocal active_llm_task, filler_hold_started_at
        filler_hold_started_at = None
        transcript = await flush_utterance()
        if transcript and session is not None:
            await cancel_active_llm()
            active_llm_task = asyncio.create_task(stream_llm_response(transcript))

    def schedule_utterance_flush(delay_ms: float | None = None) -> None:
        nonlocal pending_flush_task, last_speech_final_at
        if pending_flush_task is not None:
            pending_flush_task.cancel()
        last_speech_final_at = time.perf_counter()
        wait_ms = LIVE_FLUSH_DEBOUNCE_MS if delay_ms is None else max(0.0, float(delay_ms))

        async def flush_after_pause() -> None:
            try:
                if wait_ms > 0:
                    await asyncio.sleep(wait_ms / 1000.0)
                await dispatch_utterance()
            except asyncio.CancelledError:
                return

        pending_flush_task = asyncio.create_task(flush_after_pause())

    def extend_filler_floor_hold() -> None:
        """Hold the floor for a hesitation filler, capped at live_filler_max_hold_ms."""
        nonlocal filler_hold_started_at
        now = time.perf_counter()
        if filler_hold_started_at is None:
            filler_hold_started_at = now
        elapsed_ms = (now - filler_hold_started_at) * 1000.0
        remaining_cap_ms = max(0.0, filler_max_hold_ms - elapsed_ms)
        schedule_utterance_flush(delay_ms=min(float(filler_hold_ms), remaining_cap_ms))

    async def cancel_pending_flush() -> None:
        nonlocal pending_flush_task
        if pending_flush_task is not None:
            pending_flush_task.cancel()
            try:
                await pending_flush_task
            except asyncio.CancelledError:
                pass  # Expected: pending flush cancelled on new audio or disconnect
            pending_flush_task = None

    use_streaming = bool(
        getattr(settings, "live_use_streaming_pipeline", False)
        and llm_provider is not None
        and callable(getattr(llm_provider, "stream", None))
    )
    classifier_llm = (
        build_classifier_llm(
            llm_provider,
            model_override=getattr(settings, "live_classifier_model", ""),
        )
        if use_streaming and llm_provider is not None
        else None
    )
    classifier_timeout_ms = int(getattr(settings, "live_classifier_timeout_ms", 350))
    tool_filler_delay_ms = int(getattr(settings, "live_tool_filler_delay_ms", 600))
    classifier_stats: dict[str, int] = {"turns": 0, "timeouts": 0}

    async def stream_llm_response(transcript_text: str) -> None:
        if session is None:
            return
        t_llm_start = time.perf_counter()
        final_to_llm_ms = (t_llm_start - last_speech_final_at) * 1000 if last_speech_final_at is not None else 0.0
        await send_json_safe({"type": "llm_start"})
        try:
            if use_streaming and llm_provider is not None:
                final_text = ""
                final_contains_advice = False
                final_escalated = False
                disclaimer_sent = False
                async with get_session_factory()() as db:
                    async for ev in stream_live_turn_with_classifier(
                        llm=llm_provider,
                        classifier_llm=classifier_llm,
                        history_messages=session.history,
                        raw_user_text=transcript_text,
                        db=db,
                        user_id=user_id,
                        language_code=language,
                        max_input_chars=settings.max_llm_input_chars,
                        max_tokens=settings.llm_max_tokens,
                        classifier_timeout_ms=classifier_timeout_ms,
                        endpointing_ms=endpointing,
                        speech_final_to_llm_ms=final_to_llm_ms,
                        disclaimer_already_shown=session.disclaimer_shown,
                        timeout_counter=classifier_stats,
                        tool_filler_delay_ms=tool_filler_delay_ms,
                    ):
                        await send_json_safe(ev)
                        if ev.get("type") == "llm_delta" and has_disclaimer_caveat(str(ev.get("delta", ""))):
                            disclaimer_sent = True
                        elif ev.get("type") == "llm_end":
                            final_text = str(ev.get("text", ""))
                            final_contains_advice = bool(ev.get("contains_advice", False))
                            final_escalated = bool(ev.get("escalated", False))
                if (
                    not final_escalated
                    and final_contains_advice
                    and disclaimer_sent
                    and has_disclaimer_caveat(final_text)
                ):
                    session.set_disclaimer_shown(True)
                if final_text:
                    session.load_history(
                        [
                            *session.history,
                            {"role": "user", "content": transcript_text},
                            {"role": "assistant", "content": final_text},
                        ]
                    )
                return

            async with get_session_factory()() as db:
                result = await session.evaluate_reply(transcript_text, db=db, user_id=user_id)
            t_first_delta = time.perf_counter()
            logger.info(
                "live turn timing | endpointing_ms=%d speech_final_to_llm_ms=%.1f llm_to_first_delta_ms=%.1f",
                endpointing,
                final_to_llm_ms,
                (t_first_delta - t_llm_start) * 1000,
            )
            # Keep the existing escalation-aware response and incrementally
            # deliver its spoken text so the client can start sentence TTS.
            words = result.spoken_response.split(" ")
            for index, word in enumerate(words):
                delta = word if index == 0 else " " + word
                await send_json_safe({"type": "llm_delta", "delta": delta})
                await asyncio.sleep(0)

            await send_json_safe(
                {
                    "type": "llm_end",
                    "text": result.spoken_response,
                    "provider": result.provider_used or "llm",
                    "escalated": result.escalated,
                    "contains_advice": result.contains_advice,
                    "ticket_id": result.ticket_id,
                    "team": result.team,
                }
            )
        except asyncio.CancelledError:
            raise
        except (LLMProviderError, ValueError) as exc:
            logger.warning("LLM error in live session (%s); sending conversational recovery", type(exc).__name__)
            recovery = get_localized_recovery_fallback(language)
            await send_json_safe({"type": "llm_delta", "delta": recovery})
            await send_json_safe(
                {
                    "type": "llm_end",
                    "text": recovery,
                    "provider": "recovery",
                    "escalated": False,
                    "contains_advice": False,
                    "ticket_id": None,
                    "team": "",
                }
            )
        except Exception as exc:
            logger.error(
                "Unexpected LLM error (%s); sending conversational recovery", type(exc).__name__, exc_info=True
            )
            recovery = get_localized_recovery_fallback(language)
            await send_json_safe({"type": "llm_delta", "delta": recovery})
            await send_json_safe(
                {
                    "type": "llm_end",
                    "text": recovery,
                    "provider": "recovery",
                    "escalated": False,
                    "contains_advice": False,
                    "ticket_id": None,
                    "team": "",
                }
            )

    # Keepalive ping task
    async def keepalive() -> None:
        while True:
            await asyncio.sleep(KEEPALIVE_INTERVAL)
            await send_json_safe({"type": "ping"})

    keepalive_task = asyncio.create_task(keepalive())

    try:
        audio_gen = _browser_audio_gen(ws)

        async for event in provider.stream_live(
            audio_gen,
            language=language,
            encoding=encoding,
            sample_rate=sample_rate,
            channels=channels,
            smart_format=smart_format,
            interim_results=interim_results,
            endpointing=endpointing,
            utterance_end_ms=utterance_end_ms,
        ):
            ev_type = event.get("type")
            text = (event.get("transcript") or "").strip()

            speech_final = bool(event.get("speech_final", False))
            is_final = bool(event.get("is_final", ev_type == "final"))
            filler_only = is_filler_only_transcript(text)

            if ev_type == "interim":
                await send_json_safe(event)
                if filler_only:
                    extend_filler_floor_hold()
                    continue
                if text and pending_flush_task is not None:
                    await cancel_pending_flush()
                    filler_hold_started_at = None
                if session is not None and is_meaningful_transcript(text):
                    await cancel_active_llm()
                if speech_final:
                    append_final_fragment(text)
            elif ev_type == "final":
                if filler_only:
                    extend_filler_floor_hold()
                    continue
                if text and pending_flush_task is not None:
                    await cancel_pending_flush()
                    filler_hold_started_at = None
                if is_final or speech_final:
                    append_final_fragment(text)

            elif ev_type == "utterance_end":
                if final_fragments and pending_flush_task is None:
                    schedule_utterance_flush()
                elif not final_fragments:
                    await send_json_safe({"type": "utterance_end"})
                continue

            if speech_final:
                schedule_utterance_flush()
                continue

            if ev_type in {"interim", "final"}:
                continue
            else:
                await send_json_safe(event)

        await cancel_pending_flush()
        if final_fragments:
            await dispatch_utterance()
        if active_llm_task is not None and ws.client_state == WebSocketState.CONNECTED:
            await active_llm_task

    except WebSocketDisconnect:
        logger.info("WebSocket disconnected (live session)")
    except Exception as exc:
        logger.error("live session error: %s", type(exc).__name__, exc_info=True)
        await send_json_safe({"type": "error", "message": "Live transcription error."})
    finally:
        await cancel_pending_flush()
        await cancel_active_llm()
        keepalive_task.cancel()
        try:
            await keepalive_task
        except asyncio.CancelledError:
            pass  # Expected: keepalive task cancelled on session end

        if ws.client_state == WebSocketState.CONNECTED:
            await ws.close()
        logger.info("live session ended")
