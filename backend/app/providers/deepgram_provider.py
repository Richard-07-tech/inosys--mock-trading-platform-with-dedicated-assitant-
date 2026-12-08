"""
app/providers/deepgram_provider.py – Deepgram implementation of STTProvider.

Uses deepgram-sdk v3.x async API.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, AsyncIterator

from deepgram import (
    DeepgramClient,
    DeepgramClientOptions,
    LiveOptions,
    LiveTranscriptionEvents,
    PrerecordedOptions,
)
from deepgram.errors import DeepgramApiKeyError as DeepgramApiError

from app.providers.base import STTProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)


def _word_to_dict(w: Any) -> dict[str, Any]:
    """Normalise a Deepgram Word object to a plain dict."""
    return {
        "word": getattr(w, "word", ""),
        "start": getattr(w, "start", 0.0),
        "end": getattr(w, "end", 0.0),
        "confidence": getattr(w, "confidence", 0.0),
        "speaker": getattr(w, "speaker", None),
        "punctuated_word": getattr(w, "punctuated_word", getattr(w, "word", "")),
    }


def _utterance_to_dict(u: Any) -> dict[str, Any]:
    return {
        "speaker": getattr(u, "speaker", None),
        "start": getattr(u, "start", 0.0),
        "end": getattr(u, "end", 0.0),
        "transcript": getattr(u, "transcript", ""),
        "confidence": getattr(u, "confidence", 0.0),
    }


class DeepgramProvider(STTProvider):
    """Deepgram STT provider (batch + live)."""

    def __init__(self, api_key: str, default_model: str = "nova-3") -> None:
        self._api_key = api_key
        self.default_model = default_model
        options = DeepgramClientOptions(verbose=logging.WARNING)
        self._client = DeepgramClient(api_key=api_key, config=options)
        logger.info("DeepgramProvider initialised (model=%s)", default_model)

    # ─────────────────────────────────────────────── Batch ────────────────────

    async def transcribe_file(
        self,
        audio_bytes: bytes,
        mimetype: str,
        *,
        language: str = "en",
        model: str | None = None,
        smart_format: bool = True,
        punctuate: bool = True,
        diarize: bool = False,
        utterances: bool = False,
    ) -> dict[str, Any]:
        model = model or self.default_model
        logger.info(
            "batch transcribe | model=%s lang=%s size=%d bytes diarize=%s",
            model,
            language,
            len(audio_bytes),
            diarize,
        )

        opts = PrerecordedOptions(
            model=model,
            language=language,
            smart_format=smart_format,
            punctuate=punctuate,
            diarize=diarize,
            utterances=utterances or diarize,
            paragraphs=True,
            detect_language=language == "auto",
        )

        try:
            payload = {"buffer": audio_bytes, "mimetype": mimetype}
            response = await self._client.listen.asyncrest.v("1").transcribe_file(
                payload, opts, addons={"mip_opt_out": "true"}
            )
        except DeepgramApiError as exc:
            logger.error("Deepgram API error: %s", exc)
            raise
        except Exception as exc:
            logger.error("Unexpected error calling Deepgram: %s", exc)
            raise

        return self._parse_prerecorded(response)

    def _parse_prerecorded(self, response: Any) -> dict[str, Any]:
        """Extract normalised result from a PrerecordedResponse."""
        try:
            result = response.results
            channel = result.channels[0]
            alternative = channel.alternatives[0]

            transcript: str = alternative.transcript or ""
            confidence: float = getattr(alternative, "confidence", 0.0)
            words = [_word_to_dict(w) for w in (alternative.words or [])]
            paragraphs_data = getattr(alternative, "paragraphs", None)
            paragraphs = None
            if paragraphs_data:
                paragraphs = [
                    {
                        "sentences": [
                            {"text": s.text, "start": s.start, "end": s.end}
                            for s in (p.sentences or [])
                        ]
                    }
                    for p in (paragraphs_data.paragraphs or [])
                ]

            metadata = response.metadata
            duration: float = getattr(metadata, "duration", 0.0)
            detected_lang: str = (
                getattr(channel, "detected_language", None)
                or getattr(metadata, "detected_language", "")
                or ""
            )

            utterances_list = None
            if hasattr(result, "utterances") and result.utterances:
                utterances_list = [_utterance_to_dict(u) for u in result.utterances]

            return {
                "transcript": transcript,
                "words": words,
                "confidence": confidence,
                "language": detected_lang,
                "duration": duration,
                "paragraphs": paragraphs,
                "utterances": utterances_list,
                "raw": response.to_dict() if hasattr(response, "to_dict") else {},
            }

        except (AttributeError, IndexError, KeyError) as exc:
            logger.error("Failed to parse Deepgram response: %s", exc)
            raise ValueError(f"Could not parse Deepgram response: {exc}") from exc

    # ─────────────────────────────────────────────── Live ─────────────────────

    async def stream_live(
        self,
        audio_chunks: AsyncIterator[bytes],
        *,
        language: str = "en",
        model: str | None = None,
        encoding: str = "linear16",
        sample_rate: int = 16000,
        channels: int = 1,
        smart_format: bool = True,
        interim_results: bool = True,
        endpointing: int = 300,
        utterance_end_ms: int = 1000,
    ) -> AsyncIterator[dict[str, Any]]:
        model = model or self.default_model
        logger.info(
            "live stream | model=%s lang=%s enc=%s sr=%d",
            model, language, encoding, sample_rate,
        )

        opts = LiveOptions(
            model=model,
            language=language,
            encoding=encoding,
            sample_rate=sample_rate,
            channels=channels,
            smart_format=smart_format,
            interim_results=interim_results,
            endpointing=endpointing,
            utterance_end_ms=str(utterance_end_ms),
            vad_events=True,
        )

        event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        dg_connection = self._client.listen.asyncwebsocket.v("1")

        # ── Event handlers ────────────────────────────────────────────────────

        async def on_open(self_inner: Any, open_evt: Any, **kwargs: Any) -> None:
            logger.debug("Deepgram live connection opened")
            await event_queue.put({"type": "open"})

        async def on_message(self_inner: Any, result: Any, **kwargs: Any) -> None:
            try:
                alt = result.channel.alternatives[0]
                transcript: str = alt.transcript or ""
                is_final: bool = result.is_final
                speech_final: bool = getattr(result, "speech_final", False)
                words = [_word_to_dict(w) for w in (alt.words or [])]

                await event_queue.put(
                    {
                        "type": "final" if is_final else "interim",
                        "transcript": transcript,
                        "confidence": getattr(alt, "confidence", 0.0),
                        "words": words,
                        "is_final": is_final,
                        "speech_final": speech_final,
                    }
                )
            except Exception as exc:
                logger.warning("on_message parse error: %s", exc)

        async def on_utterance_end(
            self_inner: Any, utterance_end: Any, **kwargs: Any
        ) -> None:
            await event_queue.put({"type": "utterance_end"})

        async def on_metadata(self_inner: Any, metadata: Any, **kwargs: Any) -> None:
            await event_queue.put(
                {
                    "type": "metadata",
                    "request_id": getattr(metadata, "request_id", ""),
                }
            )

        async def on_error(self_inner: Any, error: Any, **kwargs: Any) -> None:
            logger.error("Deepgram live error: %s", error)
            await event_queue.put({"type": "error", "message": str(error)})

        async def on_close(self_inner: Any, close_evt: Any, **kwargs: Any) -> None:
            logger.debug("Deepgram live connection closed")
            await event_queue.put({"type": "close"})

        # Register handlers
        dg_connection.on(LiveTranscriptionEvents.Open, on_open)
        dg_connection.on(LiveTranscriptionEvents.Transcript, on_message)
        dg_connection.on(LiveTranscriptionEvents.UtteranceEnd, on_utterance_end)
        dg_connection.on(LiveTranscriptionEvents.Metadata, on_metadata)
        dg_connection.on(LiveTranscriptionEvents.Error, on_error)
        dg_connection.on(LiveTranscriptionEvents.Close, on_close)

        # ── Connect ───────────────────────────────────────────────────────────
        success = await dg_connection.start(opts, addons={"mip_opt_out": "true"})
        if not success:
            raise RuntimeError("Failed to connect to Deepgram live WebSocket.")

        # ── Sender coroutine ──────────────────────────────────────────────────
        async def send_audio() -> None:
            try:
                async for chunk in audio_chunks:
                    await dg_connection.send(chunk)
            except Exception as exc:
                logger.warning("Audio sender error: %s", exc)
            finally:
                await dg_connection.finish()
                logger.debug("Sent finish signal to Deepgram")

        sender_task = asyncio.create_task(send_audio())

        # ── Yield events ──────────────────────────────────────────────────────
        try:
            while True:
                try:
                    event = await asyncio.wait_for(event_queue.get(), timeout=30.0)
                except asyncio.TimeoutError:
                    logger.warning("No Deepgram events for 30s – assuming done")
                    break

                if event["type"] == "close":
                    break
                yield event

                if event["type"] == "error":
                    break
        finally:
            sender_task.cancel()
            try:
                await sender_task
            except asyncio.CancelledError:
                pass  # Expected: sender task cancelled when live STT stream closes
