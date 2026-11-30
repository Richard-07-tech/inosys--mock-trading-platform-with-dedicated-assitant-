"""Deepgram Aura-2 REST text-to-speech provider."""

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


class DeepgramTTSProvider(TTSProvider):
    """Synthesize speech using Deepgram's REST endpoint."""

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

    async def synthesize(self, text: str) -> bytes:
        headers = {
            "Authorization": f"Token {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "audio/wav",
        }
        params = {
            "model": self._model,
            "mip_opt_out": "true",
            "encoding": "linear16",
            "container": "wav",
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    self.endpoint,
                    params=params,
                    headers=headers,
                    json={"text": text},
                )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Deepgram TTS request timed out.") from exc
        except httpx.RequestError as exc:
            raise ProviderNetworkError("Deepgram TTS request failed.") from exc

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
        if not response.headers.get("content-type", "").lower().startswith("audio/"):
            raise ProviderNetworkError("Deepgram TTS returned an invalid audio response.")
        if not response.content:
            raise ProviderNetworkError("Deepgram TTS returned an empty audio response.")

        return response.content

    async def stream(self, text: str):
        """The REST endpoint returns a complete response; streaming is unsupported."""
        raise NotImplementedError("Deepgram REST TTS does not stream this response.")
