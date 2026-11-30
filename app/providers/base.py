"""
app/providers/base.py – Abstract STTProvider interface.

Swapping providers means implementing this ABC and updating config.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, AsyncIterator


class STTProvider(ABC):
    """Abstract base class for speech-to-text providers."""

    # ── Batch ─────────────────────────────────────────────────────────────────

    @abstractmethod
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
        """
        Transcribe a complete audio/video file.

        Returns a normalised dict:
            {
                "transcript": str,
                "words": list[WordInfo],       # word-level timestamps
                "confidence": float,
                "language": str,
                "duration": float,             # seconds
                "paragraphs": list | None,
                "utterances": list | None,     # speaker-diarised turns
                "raw": dict,                   # provider raw response
            }
        """
        ...

    # ── Live ──────────────────────────────────────────────────────────────────

    @abstractmethod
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
        """
        Stream live audio and yield transcript events.

        Each yielded dict has:
            {
                "type": "interim" | "final" | "utterance_end" | "metadata" | "error",
                "transcript": str,
                "confidence": float | None,
                "words": list | None,
                "is_final": bool,
                "speech_final": bool,
            }
        """
        ...
