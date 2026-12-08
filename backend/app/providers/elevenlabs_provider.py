"""ElevenLabs TTS adapter (`eleven_flash_v2_5`) + hybrid per-language router with Sarvam fallback."""

from __future__ import annotations

import httpx

from app.providers.base import TTSProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)

ELEVENLABS_BASE_URL = "https://api.elevenlabs.io/v1"
DEFAULT_ELEVENLABS_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"  # Sarah (natural conversational voice)


class ElevenLabsProviderError(RuntimeError):
    """Raised when ElevenLabs TTS API returns an error."""


class ElevenLabsTTSProvider(TTSProvider):
    """ElevenLabs low-latency natural voice TTS (`eleven_flash_v2_5`)."""

    def __init__(
        self,
        api_key: str,
        *,
        voice_id: str = DEFAULT_ELEVENLABS_VOICE_ID,
        model_id: str = "eleven_flash_v2_5",
        timeout: float = 20.0,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("ELEVENLABS_API_KEY is not set.")
        self._api_key = api_key
        self._voice_id = voice_id
        self._model_id = model_id
        self._timeout = timeout

    @property
    def name(self) -> str:
        return "elevenlabs"

    @property
    def mime_type(self) -> str:
        return "audio/mpeg"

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
            "xi-api-key": self._api_key,
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
        }
        payload = {
            "text": cleaned[:2500],
            "model_id": self._model_id,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
            },
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{ELEVENLABS_BASE_URL}/text-to-speech/{self._voice_id}",
                headers=headers,
                json=payload,
            )
        if resp.status_code != 200:
            raise ElevenLabsProviderError(f"ElevenLabs TTS failed (HTTP {resp.status_code})")
        return resp.content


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
