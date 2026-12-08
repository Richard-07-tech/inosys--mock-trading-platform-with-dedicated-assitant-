"""Sarvam AI vendor adapters for STT, TTS, and Chat Completions."""

from __future__ import annotations

import base64
from typing import Any

import httpx

from app.llm.openai_compat import OpenAICompatibleLLMProvider
from app.providers.base import AudioSTTProvider, STTResult, TTSProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)

SARVAM_BASE_URL = "https://api.sarvam.ai"


class SarvamProviderError(RuntimeError):
    """Raised when Sarvam REST API returns an error."""


class SarvamSTTProvider(AudioSTTProvider):
    """Sarvam AI Speech-to-Text (`saaras:v3` / `saaras:v4`) adapter."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "saaras:v3",
        timeout: float = 20.0,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("SARVAM_API_KEY is not set.")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout

    @property
    def name(self) -> str:
        return "sarvam"

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/wav",
        language_code: str = "unknown",
    ) -> STTResult:
        headers = {"api-subscription-key": self._api_key}
        ext = "wav" if "wav" in mime_type else "webm"
        files = {"file": (f"audio.{ext}", audio_bytes, mime_type)}
        data: dict[str, Any] = {"model": self._model}
        if language_code and language_code != "auto":
            data["language_code"] = language_code

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{SARVAM_BASE_URL}/speech-to-text",
                headers=headers,
                data=data,
                files=files,
            )
        if resp.status_code != 200:
            raise SarvamProviderError(f"Sarvam STT failed (HTTP {resp.status_code})")
        body = resp.json()
        return STTResult(
            transcript=(body.get("transcript") or "").strip(),
            language_code=body.get("language_code") or "en-IN",
        )


class SarvamTTSProvider(TTSProvider):
    """Sarvam AI Text-to-Speech (`bulbul:v2` / `bulbul:v3`) adapter."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "bulbul:v3",
        speaker: str = "shubh",
        timeout: float = 20.0,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("SARVAM_API_KEY is not set.")
        self._api_key = api_key
        self._model = model
        self._speaker = speaker
        self._timeout = timeout

    @property
    def name(self) -> str:
        return "sarvam"

    async def synthesize(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> bytes:
        cleaned = (text or "").strip()
        if not cleaned:
            return b""
        headers = {
            "api-subscription-key": self._api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "text": cleaned[:2500],
            "target_language_code": language_code or "en-IN",
            "speaker": self._speaker,
            "model": self._model,
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{SARVAM_BASE_URL}/text-to-speech",
                headers=headers,
                json=payload,
            )
        if resp.status_code != 200:
            raise SarvamProviderError(f"Sarvam TTS failed (HTTP {resp.status_code})")
        audios = resp.json().get("audios") or []
        if not audios:
            raise SarvamProviderError("Sarvam TTS returned empty audio list")
        return base64.b64decode(audios[0])


class SarvamLLMProvider(OpenAICompatibleLLMProvider):
    """Sarvam AI Chat Completions adapter (`https://api.sarvam.ai/v1`)."""

    def __init__(
        self,
        api_key: str,
        *,
        default_model: str = "sarvam-105b",
        timeout: float = 15.0,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("SARVAM_API_KEY is not set.")
        super().__init__(
            provider_name="sarvam",
            api_key=api_key,
            base_url=f"{SARVAM_BASE_URL}/v1",
            default_model=default_model,
            timeout=timeout,
        )
        # Sarvam accepts api-subscription-key header in addition to Bearer
        self._client.default_headers["api-subscription-key"] = api_key
