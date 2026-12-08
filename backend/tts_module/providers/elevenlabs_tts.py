"""ElevenLabs Flash v2.5 (`eleven_flash_v2_5`) provider for tts_module."""

from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator

import httpx

from tts_module.providers.base import (
    AuthenticationError,
    ConfigurationError,
    ProviderNetworkError,
    ProviderTimeoutError,
    RateLimitError,
    TTSProvider,
)

logger = logging.getLogger(__name__)

ELEVENLABS_BASE_URL = "https://api.elevenlabs.io/v1"
DEFAULT_MODEL_ID = "eleven_flash_v2_5"
DEFAULT_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"  # Sarah (natural conversational voice)


class ElevenLabsTTSModuleProvider(TTSProvider):
    """Low-latency natural voice TTS backed by ElevenLabs Flash v2.5 (`eleven_flash_v2_5`)."""

    def __init__(
        self,
        *,
        api_key: str,
        voice_id: str = DEFAULT_VOICE_ID,
        model_id: str = DEFAULT_MODEL_ID,
        timeout_seconds: float = 20.0,
        client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ConfigurationError("ELEVENLABS_API_KEY is not configured.")
        self._api_key = api_key.strip()
        self.voice_id = voice_id or DEFAULT_VOICE_ID
        self.model_id = model_id or DEFAULT_MODEL_ID
        self._timeout = timeout_seconds
        self._external_client = client
        self._transport = transport

    def _build_payload(self, text: str) -> dict:
        return {
            "text": text,
            "model_id": self.model_id,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
                "style": 0.0,
                "use_speaker_boost": True,
            },
        }

    def _build_headers(self) -> dict[str, str]:
        return {
            "xi-api-key": self._api_key,
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _raise_for_status(status_code: int) -> None:
        if status_code in (401, 403):
            raise AuthenticationError("Speech provider rejected credentials.")
        if status_code == 429:
            raise RateLimitError("Speech provider rate limit exceeded.")
        if status_code >= 400:
            raise ProviderNetworkError(f"Speech synthesis failed (HTTP {status_code}).")

    async def synthesize(self, text: str) -> bytes:
        payload = self._build_payload(text)
        headers = self._build_headers()
        url = f"{ELEVENLABS_BASE_URL}/text-to-speech/{self.voice_id}"

        try:
            if self._external_client is not None:
                resp = await self._external_client.post(
                    url,
                    params={"output_format": "mp3_44100_128"},
                    json=payload,
                    headers=headers,
                    timeout=self._timeout,
                )
            else:
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                    resp = await client.post(
                        url,
                        params={"output_format": "mp3_44100_128"},
                        json=payload,
                        headers=headers,
                    )
        except httpx.TimeoutException as exc:
            logger.warning("ElevenLabs synthesize timed out (model=%s): %s", self.model_id, exc)
            raise ProviderTimeoutError("Speech synthesis timed out.") from exc
        except httpx.HTTPError as exc:
            logger.warning("ElevenLabs synthesize HTTP error (model=%s): %s", self.model_id, exc)
            raise ProviderNetworkError("Speech synthesis service is unavailable.") from exc

        self._raise_for_status(resp.status_code)
        if not resp.content:
            raise ProviderNetworkError("Speech synthesis returned empty audio.")
        return resp.content

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        """Stream raw MP3 chunks via ElevenLabs' native `/stream` endpoint.

        Matches DeepgramTTSProvider.stream() so callers can emit the first audio bytes
        before the full sentence has finished synthesizing.
        """
        payload = self._build_payload(text)
        headers = self._build_headers()
        url = f"{ELEVENLABS_BASE_URL}/text-to-speech/{self.voice_id}/stream"
        params = {"output_format": "mp3_44100_128"}

        async def _iter_response(client: httpx.AsyncClient) -> AsyncIterator[bytes]:
            async with client.stream(
                "POST",
                url,
                params=params,
                json=payload,
                headers=headers,
                timeout=self._timeout,
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    logger.warning(
                        "ElevenLabs stream failed (model=%s, status=%d)",
                        self.model_id,
                        response.status_code,
                    )
                    self._raise_for_status(response.status_code)
                async for chunk in response.aiter_bytes():
                    if chunk:
                        yield chunk

        try:
            if self._external_client is not None:
                async for chunk in _iter_response(self._external_client):
                    yield chunk
            else:
                async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                    async for chunk in _iter_response(client):
                        yield chunk
        except asyncio.CancelledError:
            logger.debug("ElevenLabs TTS stream cancelled (barge-in)")
            raise
        except (AuthenticationError, RateLimitError, ProviderNetworkError, ProviderTimeoutError):
            raise
        except httpx.TimeoutException as exc:
            logger.warning("ElevenLabs TTS stream timed out (model=%s): %s", self.model_id, exc)
            raise ProviderTimeoutError("Speech stream timed out.") from exc
        except httpx.HTTPError as exc:
            logger.warning("ElevenLabs TTS stream HTTP error (model=%s): %s", self.model_id, exc)
            raise ProviderNetworkError("Speech streaming service is unavailable.") from exc
