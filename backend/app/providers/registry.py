"""Provider registry: selects STT, TTS, and LLM adapters from config/app.yaml + Settings."""

from __future__ import annotations

from app.config import AppBehaviorConfig, Settings
from app.providers.base import AudioSTTProvider, STTResult, TTSProvider
from app.providers.deepgram_provider import DeepgramProvider
from app.providers.elevenlabs_provider import ElevenLabsTTSProvider, HybridTTSProvider
from app.providers.sarvam_provider import SarvamSTTProvider, SarvamTTSProvider
from app.utils.logger import get_logger
from tts_module.config import TTSSettings
from tts_module.providers.deepgram_tts import DeepgramTTSProvider

logger = get_logger(__name__)


class FallbackSTTProvider(AudioSTTProvider):
    """Tries primary STT provider (Sarvam) and falls back to secondary (Deepgram) on error."""

    def __init__(self, *, primary: AudioSTTProvider, fallback: AudioSTTProvider) -> None:
        self._primary = primary
        self._fallback = fallback
        self.last_used_provider: str | None = None

    @property
    def name(self) -> str:
        return f"{self._primary.name}->{self._fallback.name}"

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/wav",
        language_code: str = "unknown",
    ) -> STTResult:
        try:
            res = await self._primary.transcribe(
                audio_bytes,
                mime_type=mime_type,
                language_code=language_code,
            )
            self.last_used_provider = self._primary.name
            logger.info("STT answered | provider=%s", self._primary.name)
            return res
        except Exception as exc:
            logger.warning(
                "STT failover triggered | failed=%s fallback=%s reason=%s",
                self._primary.name,
                self._fallback.name,
                type(exc).__name__,
            )
            res = await self._fallback.transcribe(
                audio_bytes,
                mime_type=mime_type,
                language_code=language_code,
            )
            self.last_used_provider = self._fallback.name
            logger.info("STT answered | provider=%s", self._fallback.name)
            return res


class DeepgramTTSAdapter(TTSProvider):
    """Wraps existing Deepgram TTS provider behind the vendor-agnostic TTSProvider ABC."""

    def __init__(self, settings: Settings) -> None:
        tts_settings = TTSSettings(
            deepgram_api_key=settings.deepgram_api_key,
            model=settings.tts_model,
            max_chars=settings.tts_max_chars,
            chunk_chars=settings.tts_chunk_chars,
            timeout_seconds=settings.tts_timeout_seconds,
        )
        self._provider = DeepgramTTSProvider(settings=tts_settings)

    @property
    def name(self) -> str:
        return "deepgram"

    @property
    def mime_type(self) -> str:
        return "audio/mpeg"

    async def synthesize(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ) -> bytes:
        return await self._provider.synthesize(text)

    async def stream(
        self,
        text: str,
        *,
        language_code: str = "en-IN",
    ):
        async for chunk in self._provider.stream(text):
            if chunk:
                yield chunk


class DeepgramSTTAdapter(AudioSTTProvider):
    """Wraps Deepgram batch transcription behind the vendor-agnostic STTProvider ABC."""

    def __init__(self, settings: Settings) -> None:
        self._provider = DeepgramProvider(
            api_key=settings.deepgram_api_key,
            default_model=settings.stt_model,
        )

    @property
    def name(self) -> str:
        return "deepgram"

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/wav",
        language_code: str = "unknown",
    ) -> STTResult:
        lang = "auto" if language_code in ("unknown", "") else language_code.split("-")[0]
        res = await self._provider.transcribe_bytes(
            audio_bytes,
            mimetype=mime_type,
            language=lang,
        )
        return STTResult(
            transcript=res.transcript,
            language_code=language_code or "en-IN",
        )


def build_stt_provider(settings: Settings, behavior: AppBehaviorConfig) -> AudioSTTProvider:
    deepgram = DeepgramSTTAdapter(settings)
    if (
        behavior.providers.stt == "sarvam"
        and settings.sarvam_api_key
        and not settings.sarvam_api_key.lower().startswith("your_")
    ):
        sarvam = SarvamSTTProvider(
            api_key=settings.sarvam_api_key,
            model=behavior.sarvam.stt_model,
        )
        return FallbackSTTProvider(primary=sarvam, fallback=deepgram)
    return deepgram


def build_tts_provider(settings: Settings, behavior: AppBehaviorConfig) -> TTSProvider:
    has_sarvam = bool(
        settings.sarvam_api_key and not settings.sarvam_api_key.lower().startswith("your_")
    )
    has_elevenlabs = bool(
        settings.elevenlabs_api_key
        and settings.elevenlabs_api_key.startswith("sk_")
    )

    fallback_tts: TTSProvider = (
        SarvamTTSProvider(
            api_key=settings.sarvam_api_key,
            model=behavior.sarvam.tts_model,
            speaker=behavior.sarvam.tts_speaker,
        )
        if has_sarvam
        else DeepgramTTSAdapter(settings)
    )

    if behavior.providers.tts == "elevenlabs" and has_elevenlabs:
        el_tts = ElevenLabsTTSProvider(
            api_key=settings.elevenlabs_api_key,
            voice_id=behavior.elevenlabs.voice_id,
            model_id=behavior.elevenlabs.model_id,
        )
        hybrid = HybridTTSProvider(
            primary=el_tts,
            fallback=fallback_tts,
            primary_languages=set(behavior.elevenlabs.languages),
        )
        logger.info(
            "TTS provider selected: %s (configured=%s, primary=elevenlabs, fallback=%s)",
            hybrid.name,
            behavior.providers.tts,
            fallback_tts.name,
        )
        return hybrid

    if behavior.providers.tts in ("sarvam", "elevenlabs") and has_sarvam:
        if behavior.providers.tts == "elevenlabs":
            logger.warning(
                "TTS provider fallback: selected sarvam (configured=elevenlabs, ELEVENLABS_API_KEY missing/invalid)"
            )
        else:
            logger.info("TTS provider selected: sarvam (configured=sarvam)")
        return fallback_tts

    if behavior.providers.tts != "deepgram":
        logger.warning(
            "TTS provider fallback: selected deepgram (configured=%s, primary provider API keys missing)",
            behavior.providers.tts,
        )
    else:
        logger.info("TTS provider selected: deepgram (configured=deepgram)")
    return fallback_tts
