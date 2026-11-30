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
from typing import Any, AsyncIterator

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app.config import get_settings
from app.db.database import get_session_factory
from app.llm.base import LLMProvider, LLMProviderError
from app.providers.base import STTProvider
from app.services.assistant_service import ConversationSession
from app.utils.logger import get_logger
from app.utils.security import rate_limiter

logger = get_logger(__name__)

# How often (seconds) to send a keepalive ping to the browser
KEEPALIVE_INTERVAL = 10


async def _browser_audio_gen(ws: WebSocket) -> AsyncIterator[bytes]:
    """Yield raw audio bytes received from the browser WebSocket."""
    try:
        while True:
            try:
                data = await asyncio.wait_for(ws.receive_bytes(), timeout=30.0)
                yield data
            except asyncio.TimeoutError:
                logger.info("Browser audio timed out (30s silence), ending stream")
                return
    except WebSocketDisconnect:
        logger.info("Browser disconnected during live stream")
        return
    except Exception as exc:
        logger.warning("Audio generator error: %s", exc)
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
) -> None:
    """
    Main live session handler.

    1. Rate-limit & accept the WebSocket from the browser.
    2. Pipe audio → DeepgramProvider.stream_live() → events → browser.
    3. On FINAL transcript, stream LLM reply; on new speech (interim), cancel active LLM stream.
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

    async def cancel_active_llm() -> None:
        nonlocal active_llm_task
        if active_llm_task is not None and not active_llm_task.done():
            active_llm_task.cancel()
            try:
                await active_llm_task
            except asyncio.CancelledError:
                pass
            await send_json_safe({"type": "llm_cancelled"})
        active_llm_task = None

    async def stream_llm_response(transcript_text: str) -> None:
        if session is None:
            return
        await send_json_safe({"type": "llm_start"})
        try:
            async with get_session_factory()() as db:
                result = await session.evaluate_reply(
                    transcript_text, db=db, user_id=user_id
                )
            # Stream spoken response in small chunks for responsive UI rendering
            words = result.spoken_response.split(" ")
            for i, word in enumerate(words):
                delta = word if i == 0 else " " + word
                await send_json_safe({"type": "llm_delta", "delta": delta})
                await asyncio.sleep(0)

            await send_json_safe(
                {
                    "type": "llm_end",
                    "text": result.spoken_response,
                    "provider": result.provider_used or "llm",
                    "escalated": result.escalated,
                    "ticket_id": result.ticket_id,
                    "team": result.team,
                }
            )
        except asyncio.CancelledError:
            raise
        except (LLMProviderError, ValueError) as exc:
            logger.warning("LLM error in live session: %s", exc)
            await send_json_safe({"type": "llm_error", "message": str(exc)})
        except Exception as exc:
            logger.error("Unexpected LLM error: %s", exc, exc_info=True)
            await send_json_safe({"type": "llm_error", "message": "LLM request failed."})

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
        ):
            await send_json_safe(event)

            if session is None:
                continue

            ev_type = event.get("type")
            text = (event.get("transcript") or "").strip()

            # User started speaking again → cancel any in-flight LLM stream
            if ev_type == "interim" and text:
                await cancel_active_llm()

            # Only FINAL transcripts trigger the LLM
            elif ev_type == "final" and text:
                await cancel_active_llm()
                active_llm_task = asyncio.create_task(stream_llm_response(text))

    except WebSocketDisconnect:
        logger.info("WebSocket disconnected (live session)")
    except Exception as exc:
        logger.error("live session error: %s", exc, exc_info=True)
        await send_json_safe({"type": "error", "message": str(exc)})
    finally:
        await cancel_active_llm()
        keepalive_task.cancel()
        try:
            await keepalive_task
        except asyncio.CancelledError:
            pass

        if ws.client_state == WebSocketState.CONNECTED:
            await ws.close()
        logger.info("live session ended")
