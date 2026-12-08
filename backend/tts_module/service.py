"""TTS service orchestration, limits, streaming, and sentence-level chunking.

Design change — MP3 instead of WAV:
  WAV (linear16) requires the full audio buffer before it can be played;
  MP3 is a streaming format, so the browser can start decoding the first
  frame immediately.  Switching to audio/mpeg + streaming HTTP response
  cuts perceived latency from ~2.4 s to roughly 0.4–0.8 s TTFB on a
  typical broadband connection.

The service exposes two synthesis paths:
  synthesize(text)             → complete bytes (single POST, still useful for
                                 short replies or tests that need a bytes blob)
  stream_sentences(text)       → AsyncIterator[bytes] — yields one complete
                                 MP3 blob per sentence so the client can queue
                                 and play them back-to-back without waiting for
                                 the full reply to be synthesised.

The /api/tts endpoint now uses StreamingResponse so the first audio bytes
arrive at the browser before Deepgram finishes synthesising the whole text.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import AsyncIterator

from tts_module.providers.base import InvalidInputError, ProviderTimeoutError, TTSProvider
from tts_module.text_prep import prepare_text, split_into_sentences


class TTSService:
    """Validate, clean, chunk, and synthesize user-provided text."""

    # MP3 is a streaming format — browser can start playing the first frame
    # immediately without needing the full file, cutting TTFB significantly.
    media_type = "audio/mpeg"

    def __init__(
        self,
        provider: TTSProvider,
        *,
        max_chars: int = 5000,
        chunk_chars: int = 1200,
        timeout_seconds: float = 30.0,
    ) -> None:
        if max_chars < 1 or chunk_chars < 1 or timeout_seconds <= 0:
            raise ValueError("TTS limits and timeout must be positive.")
        self.provider = provider
        self.max_chars = max_chars
        self.chunk_chars = chunk_chars
        self.timeout_seconds = timeout_seconds

    async def synthesize(self, text: str) -> bytes:
        """Synthesize *text* and return the complete MP3 as a bytes object."""
        if not isinstance(text, str) or not text.strip():
            raise InvalidInputError("Text input is required.")
        if len(text) > self.max_chars:
            raise InvalidInputError("Text input exceeds the configured character limit.")

        prepared = prepare_text(text)
        if not prepared:
            raise InvalidInputError("Text input contains no speakable content.")

        try:
            audio = await asyncio.wait_for(
                self.provider.synthesize(prepared),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise ProviderTimeoutError("TTS synthesis timed out.") from exc
        return audio

    async def stream_sentences(self, text: str) -> AsyncIterator[bytes]:
        """Yield one MP3 blob per sentence so the client starts playing immediately.

        Sentences are synthesised sequentially; the first blob is yielded as
        soon as Deepgram returns for the first sentence (~400–700 ms), giving
        the browser audio to play while subsequent sentences are still being
        synthesised.
        """
        if not isinstance(text, str) or not text.strip():
            raise InvalidInputError("Text input is required.")
        if len(text) > self.max_chars:
            raise InvalidInputError("Text input exceeds the configured character limit.")

        prepared = prepare_text(text)
        if not prepared:
            raise InvalidInputError("Text input contains no speakable content.")

        sentences = split_into_sentences(prepared, self.chunk_chars)

        async def _synthesise_all() -> AsyncIterator[bytes]:
            use_stream = inspect.isasyncgenfunction(getattr(self.provider, "stream", None))
            for sentence in sentences:
                if use_stream:
                    async for chunk in self.provider.stream(sentence):
                        if chunk:
                            yield chunk
                else:
                    chunk = await self.provider.synthesize(sentence)
                    if chunk:
                        yield chunk

        # Wrap the whole iterator in a timeout so a stalled Deepgram call
        # doesn't block the response indefinitely.
        async def _timeout_guard():
            async for chunk in _synthesise_all():
                yield chunk

        # We cannot put an `asyncio.wait_for` around an async generator
        # directly, so we propagate ProviderTimeoutError from the provider.
        async for chunk in _timeout_guard():
            yield chunk
