"""Vendor-agnostic provider interfaces (ABCs) for STT, TTS, and Embeddings."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import AsyncIterator


@dataclass
class STTResult:
    transcript: str
    language_code: str = "en-IN"
    confidence: float = 1.0


class STTProvider(ABC):
    """Legacy Deepgram STTProvider marker base."""


class AudioSTTProvider(ABC):
    """Vendor-agnostic speech-to-text provider interface for v1 voice pipeline."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/wav",
        language_code: str = "unknown",
    ) -> STTResult: ...


class TTSProvider(ABC):
    """Text-to-speech provider interface."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    def mime_type(self) -> str:
        return "audio/wav"

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> bytes: ...

    async def stream(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> AsyncIterator[bytes]:
        """Stream audio chunks; defaults to single-chunk fallback over synthesize()."""
        audio = await self.synthesize(text, language_code=language_code)
        if audio:
            yield audio


class EmbeddingProvider(ABC):
    """Text embedding provider interface for RAG."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def embed(self, texts: list[str]) -> list[list[float]]: ...
