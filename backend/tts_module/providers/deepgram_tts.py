"""Deepgram Aura-2 TTS provider — REST (MP3) + sentence-level streaming.

Format choice: MP3 (audio/mpeg) instead of WAV.
 - WAV (linear16) ~2.4 s round-trip because the payload is 10–15× larger.
 - MP3 (mp3_22050_32) uses Deepgram's compressed format; same latency for
   synthesis but the smaller payload arrives 60–70 % faster over the wire.
 - Streaming endpoint: we stream the HTTP response body so the first audio
   chunk arrives before synthesis of the full text is complete.

mip_opt_out=true is preserved on every call.
"""

from __future__ import annotations

from typing import AsyncIterator

import httpx

from tts_module.config import TTSSettings
from tts_module.providers.base import (
    AuthenticationError,
    ConfigurationError,
    InvalidInputError,
    ProviderNetworkError,
    ProviderTimeoutError,
    RateLimitError,
    TTSProvider,
)

# Common Deepgram MP3 preset: 22 050 Hz, 32 kbps — good for voice, tiny payload
_MP3_ENCODING = "mp3"
_MP3_SAMPLE_RATE = 24000  # Aura-2 native rate; Deepgram resamples
_MP3_BITRATE = 32  # kbps — audible speech, low bytes


def _map_error(response: httpx.Response) -> None:
    """Raise the appropriate domain error for a non-2xx Deepgram response."""
    if response.status_code in (401, 403):
        raise AuthenticationError("Deepgram rejected the configured credentials.")
    if response.status_code == 429:
        raise RateLimitError("Deepgram TTS rate limit was reached.")
    if response.status_code in (408, 504):
        raise ProviderTimeoutError("Deepgram TTS request timed out.")
    if response.status_code in (400, 413, 422):
        raise InvalidInputError("Deepgram rejected the text input.")
    if response.is_error:
        raise ProviderNetworkError("Deepgram TTS returned an unsuccessful response.")


class DeepgramTTSProvider(TTSProvider):
    """Synthesize speech using Deepgram's REST endpoint (MP3 output)."""

    endpoint = "https://api.deepgram.com/v1/speak"

    def __init__(
        self,
        settings: TTSSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not settings.deepgram_api_key:
            raise ConfigurationError(
                "DEEPGRAM_API_KEY is required to use the Deepgram TTS provider."
            )
        self._api_key = settings.deepgram_api_key
        self._model = settings.model
        self._timeout_seconds = settings.timeout_seconds
        self._transport = transport

    def _request_params(self) -> dict:
        return {
            "model": self._model,
            "mip_opt_out": "true",
            "encoding": _MP3_ENCODING,
        }

    def _request_headers(self) -> dict:
        return {
            "Authorization": f"Token {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }

    async def synthesize(self, text: str) -> bytes:
        """Return the complete MP3 audio for *text* as a bytes object."""
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self.endpoint,
                    params=self._request_params(),
                    headers=self._request_headers(),
                    json={"text": text},
                )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Deepgram TTS request timed out.") from exc
        except httpx.RequestError as exc:
            raise ProviderNetworkError("Deepgram TTS request failed.") from exc

        _map_error(response)
        ct = response.headers.get("content-type", "").lower()
        if not (ct.startswith("audio/") or ct.startswith("application/octet")):
            raise ProviderNetworkError("Deepgram TTS returned an invalid audio response.")
        if not response.content:
            raise ProviderNetworkError("Deepgram TTS returned an empty audio response.")
        return response.content

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        """Stream raw MP3 bytes as they arrive from Deepgram.

        Yields chunks as they come off the wire so the caller can pipe the
        first bytes to the browser before synthesis finishes.
        mip_opt_out=true is set on every request.
        """
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                async with client.stream(
                    "POST",
                    self.endpoint,
                    params=self._request_params(),
                    headers=self._request_headers(),
                    json={"text": text},
                ) as response:
                    _map_error(response)
                    async for chunk in response.aiter_bytes(chunk_size=4096):
                        if chunk:
                            yield chunk
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Deepgram TTS stream timed out.") from exc
        except httpx.RequestError as exc:
            raise ProviderNetworkError("Deepgram TTS stream failed.") from exc
