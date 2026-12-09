"""Overlapping VoiceTurnPipeline: sentence-chunked TTS while LLM is still streaming."""

from __future__ import annotations

import asyncio
import base64
import re
from typing import Any, AsyncIterator

from app.dialog.engine import DialogEngine, detect_reply_needs_escalation
from app.providers.base import AudioSTTProvider, TTSProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)
_SENTENCE_END_RE = re.compile(r"([.!?।])\s+")


class SentenceChunker:
    """Buffers streaming LLM deltas and emits complete sentences for low-latency TTS."""

    def __init__(self, *, max_chars: int = 280) -> None:
        self._buf = ""
        self._max_chars = max_chars

    def feed(self, delta: str) -> list[str]:
        self._buf += delta
        out: list[str] = []
        while True:
            m = _SENTENCE_END_RE.search(self._buf)
            if m:
                end = m.end(1)
                sent = self._buf[:end].strip()
                self._buf = self._buf[end:].lstrip()
                if sent:
                    out.append(sent)
                continue
            if len(self._buf) >= self._max_chars:
                cut = self._buf.rfind(" ", 0, self._max_chars)
                if cut <= 0:
                    cut = self._max_chars
                sent = self._buf[:cut].strip()
                self._buf = self._buf[cut:].lstrip()
                if sent:
                    out.append(sent)
                continue
            break
        return out

    def flush(self) -> str:
        rem = self._buf.strip()
        self._buf = ""
        return rem


class VoiceTurnPipeline:
    """Runs STT -> DialogEngine -> overlapping sentence-chunked TTS."""

    def __init__(
        self,
        *,
        stt: AudioSTTProvider,
        tts: TTSProvider,
        engine: DialogEngine,
        sentence_chunking: bool = True,
        max_sentence_chars: int = 280,
    ) -> None:
        self._stt = stt
        self._tts = tts
        self._engine = engine
        self._sentence_chunking = sentence_chunking
        self._max_sentence_chars = max_sentence_chars

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/wav",
        language_code: str = "unknown",
    ) -> tuple[str, str]:
        res = await self._stt.transcribe(
            audio_bytes,
            mime_type=mime_type,
            language_code=language_code,
        )
        return res.transcript, res.language_code

    async def run_text_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        user_id: int | None = None,
        language_code: str = "en-IN",
        include_tts: bool = True,
        db: Any = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream `llm_delta` events immediately and synthesize TTS per sentence concurrently."""
        # Phase 2 escalation check (create_ticket + handoff_to_human)
        esc = await self._engine.check_and_escalate(
            session_id=session_id,
            user_text=user_text,
            user_id=user_id,
            language_code=language_code,
            db=db,
        )
        if esc is not None:
            yield {
                "type": "ticket_created",
                "ticket_id": esc["ticket_id"],
                "team": esc["team"],
                "reason": esc["reason"],
            }
            spoken = (
                f"I have escalated this to our {esc['team']} team"
                + (f" under ticket number {esc['ticket_id']}." if esc["ticket_id"] else ".")
                + " They will review your case and respond in My Queries."
            )
            yield {"type": "llm_delta", "delta": spoken}
            if include_tts:
                try:
                    audio = await self._tts.synthesize(spoken, language_code=language_code)
                    if audio:
                        yield {
                            "type": "tts_audio",
                            "sentence": spoken,
                            "audio_b64": base64.b64encode(audio).decode("ascii"),
                            "mime_type": self._tts.mime_type,
                            "provider": self._tts.name,
                        }
                except Exception as exc:
                    logger.warning(
                        "Escalation TTS synthesis failed (session=%s, lang=%s, provider=%s): %s",
                        session_id,
                        language_code,
                        self._tts.name,
                        exc,
                    )
            yield {"type": "done"}
            return

        chunker = SentenceChunker(max_chars=self._max_sentence_chars)
        event_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        tts_queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def _tts_worker() -> None:
            while True:
                sent = await tts_queue.get()
                if sent is None:
                    break
                if not include_tts:
                    continue
                try:
                    stream_fn = getattr(self._tts, "stream", None)
                    if callable(stream_fn):
                        async for chunk in stream_fn(sent, language_code=language_code):
                            if chunk:
                                await event_queue.put(
                                    {
                                        "type": "tts_audio",
                                        "sentence": sent,
                                        "audio_b64": base64.b64encode(chunk).decode("ascii"),
                                        "mime_type": self._tts.mime_type,
                                        "provider": self._tts.name,
                                    }
                                )
                    else:
                        audio = await self._tts.synthesize(sent, language_code=language_code)
                        if audio:
                            await event_queue.put(
                                {
                                    "type": "tts_audio",
                                    "sentence": sent,
                                    "audio_b64": base64.b64encode(audio).decode("ascii"),
                                    "mime_type": self._tts.mime_type,
                                    "provider": self._tts.name,
                                }
                            )
                except asyncio.CancelledError:
                    logger.debug("Sentence TTS worker cancelled (barge-in, session=%s)", session_id)
                    raise
                except Exception as exc:
                    # Non-fatal so text captions continue streaming, but logged loudly for visibility
                    logger.warning(
                        "Sentence TTS synthesis failed (session=%s, lang=%s, provider=%s): %s",
                        session_id,
                        language_code,
                        self._tts.name,
                        exc,
                    )

        async def _llm_worker() -> None:
            emitted_parts: list[str] = []
            try:
                async for delta in self._engine.stream_turn(
                    session_id=session_id,
                    user_text=user_text,
                    user_id=user_id,
                    language_code=language_code,
                    db=db,
                ):
                    emitted_parts.append(delta)
                    await event_queue.put({"type": "llm_delta", "delta": delta})
                    if self._sentence_chunking:
                        for sent in chunker.feed(delta):
                            await tts_queue.put(sent)
                rem = chunker.flush()
                if rem:
                    await tts_queue.put(rem)

                full_reply = "".join(emitted_parts).strip()
                if not full_reply:
                    await event_queue.put(
                        {
                            "type": "error",
                            "message": "Inocys could not generate a response right now. Please try again.",
                        }
                    )
                    return

                # Surface any ticket created via LLM tool call, or auto-escalate if LLM deferred to human support
                tool_ticket = self._engine.get_last_ticket(session_id)
                if tool_ticket and tool_ticket.get("ticket_id"):
                    await event_queue.put(
                        {
                            "type": "ticket_created",
                            "ticket_id": tool_ticket["ticket_id"],
                            "team": tool_ticket.get("team", "Trading Support"),
                            "reason": tool_ticket.get("reason", "Escalated by assistant"),
                        }
                    )
                elif detect_reply_needs_escalation(full_reply):
                    post_esc = await self._engine.create_escalation_ticket(
                        session_id=session_id,
                        user_text=user_text,
                        reason="Assistant escalated query to human support team",
                        user_id=user_id,
                        language_code=language_code,
                        db=db,
                    )
                    await event_queue.put(
                        {
                            "type": "ticket_created",
                            "ticket_id": post_esc["ticket_id"],
                            "team": post_esc["team"],
                            "reason": post_esc["reason"],
                        }
                    )
                    if post_esc["ticket_id"]:
                        note = (
                            f" Ticket #{post_esc['ticket_id']} has been logged with our "
                            f"{post_esc['team']} team — check My Queries for updates."
                        )
                        await event_queue.put({"type": "llm_delta", "delta": note})
                        if self._sentence_chunking:
                            await tts_queue.put(note.strip())

                sources = self._engine.get_last_sources(session_id)
                if sources:
                    await event_queue.put({"type": "sources", "sources": sources})
            finally:
                await tts_queue.put(None)

        tts_task = asyncio.create_task(_tts_worker())
        llm_task = asyncio.create_task(_llm_worker())

        async def _coordinator() -> None:
            try:
                await asyncio.gather(llm_task, tts_task)
            finally:
                await event_queue.put(None)

        coord_task = asyncio.create_task(_coordinator())
        try:
            while True:
                ev = await event_queue.get()
                if ev is None:
                    break
                yield ev
            yield {"type": "done"}
        finally:
            for t in (llm_task, tts_task, coord_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(llm_task, tts_task, coord_task, return_exceptions=True)
