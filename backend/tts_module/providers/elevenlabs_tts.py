"""ElevenLabs Flash v2.5 (`eleven_flash_v2_5`) provider for tts_module."""

from __future__ import annotations

import httpx

from tts_module.providers.base import (
    AuthenticationError,
    ConfigurationError,
    ProviderNetworkError,
    ProviderTimeoutError,
    RateLimitError,
    TTSProvider,
)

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
    ) -> None:
        if not api_key or not api_key.strip():
            raise ConfigurationError("ELEVENLABS_API_KEY is not configured.")
        self._api_key = api_key.strip()
        self.voice_id = voice_id or DEFAULT_VOICE_ID
        self.model_id = model_id or DEFAULT_MODEL_ID
        self._timeout = timeout_seconds
        self._external_client = client

    async def synthesize(self, text: str) -> bytes:
        payload = {
            "text": text,
            "model_id": self.model_id,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
                "style": 0.0,
                "use_speaker_boost": True,
            },
        }
        headers = {
            "xi-api-key": self._api_key,
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
        }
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
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    resp = await client.post(
                        url,
                        params={"output_format": "mp3_44100_128"},
                        json=payload,
                        headers=headers,
                    )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("Speech synthesis timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderNetworkError("Speech synthesis service is unavailable.") from exc

        if resp.status_code in (401, 403):
            raise AuthenticationError("Speech provider rejected credentials.")
        if resp.status_code == 429:
            raise RateLimitError("Speech provider rate limit exceeded.")
        if resp.status_code >= 400 or not resp.content:
            raise ProviderNetworkError("Speech synthesis failed.")
        return resp.content
