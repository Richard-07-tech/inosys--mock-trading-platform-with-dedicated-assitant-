"""ElevenLabs TTS adapter (`eleven_flash_v2_5`) + hybrid per-language router with Sarvam fallback."""

from __future__ import annotations

import asyncio
from typing import AsyncIterator

import httpx

from app.providers.base import TTSProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)

ELEVENLABS_BASE_URL = "https://api.elevenlabs.io/v1"
DEFAULT_ELEVENLABS_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"  # Sarah (natural conversational voice)


class ElevenLabsProviderError(RuntimeError):
    """Raised when ElevenLabs TTS API returns an error."""


class ElevenLabsTTSProvider(TTSProvider):
    """ElevenLabs low-latency natural voice TTS (`eleven_flash_v2_5`) with native streaming."""

    def __init__(
        self,
        api_key: str,
        *,
        voice_id: str = DEFAULT_ELEVENLABS_VOICE_ID,
        model_id: str = "eleven_flash_v2_5",
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("ELEVENLABS_API_KEY is not set.")
        self._api_key = api_key
        self._voice_id = voice_id
        self._model_id = model_id
        self._timeout = timeout
        self._transport = transport

    @property
    def name(self) -> str:
        return "elevenlabs"

    @property
    def mime_type(self) -> str:
        return "audio/mpeg"

    def _headers(self) -> dict[str, str]:
        return {
            "xi-api-key": self._api_key,
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
        }

    def _payload(self, cleaned: str) -> dict:
        return {
            "text": cleaned[:2500],
            "model_id": self._model_id,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
            },
        }

    async def synthesize(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> bytes:
        cleaned = (text or "").strip()
        if not cleaned:
            return b""
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            resp = await client.post(
                f"{ELEVENLABS_BASE_URL}/text-to-speech/{self._voice_id}",
                params={"output_format": "mp3_44100_128"},
                headers=self._headers(),
                json=self._payload(cleaned),
            )
        if resp.status_code != 200:
            raise ElevenLabsProviderError(f"ElevenLabs TTS failed (HTTP {resp.status_code})")
        return resp.content

    async def stream(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> AsyncIterator[bytes]:
        """Stream MP3 chunks natively from ElevenLabs `/stream` as they arrive."""
        cleaned = (text or "").strip()
        if not cleaned:
            return
        url = f"{ELEVENLABS_BASE_URL}/text-to-speech/{self._voice_id}/stream"
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                async with client.stream(
                    "POST",
                    url,
                    params={"output_format": "mp3_44100_128"},
                    headers=self._headers(),
                    json=self._payload(cleaned),
                ) as resp:
                    if resp.status_code != 200:
                        await resp.aread()
                        logger.warning(
                            "ElevenLabs TTS stream failed (model=%s, lang=%s, status=%d)",
                            self._model_id,
                            language_code,
                            resp.status_code,
                        )
                        raise ElevenLabsProviderError(
                            f"ElevenLabs TTS stream failed (HTTP {resp.status_code})"
                        )
                    async for chunk in resp.aiter_bytes():
                        if chunk:
                            yield chunk
        except asyncio.CancelledError:
            logger.debug("ElevenLabs TTS stream cancelled (barge-in, lang=%s)", language_code)
            raise
        except ElevenLabsProviderError:
            raise
        except httpx.HTTPError as exc:
            logger.warning(
                "ElevenLabs TTS stream HTTP error (model=%s, lang=%s): %s",
                self._model_id,
                language_code,
                exc,
            )
            raise ElevenLabsProviderError(f"ElevenLabs TTS stream error: {exc}") from exc


class HybridTTSProvider(TTSProvider):
    """Routes EN/HI to ElevenLabs for natural voicing, and South Indian languages / fallback to Sarvam."""

    def __init__(
        self,
        *,
        primary: TTSProvider,
        fallback: TTSProvider,
        primary_languages: set[str] | None = None,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._primary_langs = primary_languages or {"en-IN", "hi-IN"}
        self._last_mime = primary.mime_type

    @property
    def name(self) -> str:
        return f"{self._primary.name}+{self._fallback.name}"

    @property
    def mime_type(self) -> str:
        return self._last_mime

    async def synthesize(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> bytes:
        if language_code in self._primary_langs:
            try:
                audio = await self._primary.synthesize(text, language_code=language_code)
                self._last_mime = self._primary.mime_type
                return audio
            except Exception as exc:
                logger.warning(
                    "Primary TTS (%s) failed (%s); falling back to %s",
                    self._primary.name,
                    type(exc).__name__,
                    self._fallback.name,
                )
        audio = await self._fallback.synthesize(text, language_code=language_code)
        self._last_mime = self._fallback.mime_type
        return audio

    async def stream(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> AsyncIterator[bytes]:
        if language_code in self._primary_langs:
            yielded_any = False
            try:
                self._last_mime = self._primary.mime_type
                async for chunk in self._primary.stream(text, language_code=language_code):
                    if chunk:
                        yielded_any = True
                        yield chunk
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Primary TTS stream (%s) failed (%s); yielded_any=%s, falling back to %s",
                    self._primary.name,
                    type(exc).__name__,
                    yielded_any,
                    self._fallback.name,
                )
                if yielded_any:
                    return
        self._last_mime = self._fallback.mime_type
        async for chunk in self._fallback.stream(text, language_code=language_code):
            if chunk:
                yield chunk
