"""Environment-backed settings for the standalone TTS module."""

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv

from tts_module.providers.base import ConfigurationError


MODULE_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class TTSSettings:
    deepgram_api_key: str
    model: str = "aura-2-thalia-en"
    max_chars: int = 5000
    chunk_chars: int = 1200
    timeout_seconds: float = 30.0
    api_token: str | None = None

    @classmethod
    def from_env(cls, *, load_module_dotenv: bool = True) -> "TTSSettings":
        if load_module_dotenv:
            load_dotenv(MODULE_DIR / ".env")

        api_key = os.getenv("DEEPGRAM_API_KEY", "").strip()
        if not api_key:
            raise ConfigurationError(
                "DEEPGRAM_API_KEY is missing. Set it in the backend environment "
                "or in tts_module/.env before starting TTS."
            )

        try:
            max_chars = int(os.getenv("TTS_MAX_CHARS", "5000"))
            chunk_chars = int(os.getenv("TTS_CHUNK_CHARS", "1200"))
            timeout_seconds = float(os.getenv("TTS_TIMEOUT_SECONDS", "30"))
        except ValueError as exc:
            raise ConfigurationError(
                "TTS_MAX_CHARS, TTS_CHUNK_CHARS, and TTS_TIMEOUT_SECONDS "
                "must contain valid numbers."
            ) from exc

        if max_chars < 1 or chunk_chars < 1 or timeout_seconds <= 0:
            raise ConfigurationError(
                "TTS_MAX_CHARS and TTS_CHUNK_CHARS must be positive, and "
                "TTS_TIMEOUT_SECONDS must be greater than zero."
            )

        return cls(
            deepgram_api_key=api_key,
            model=os.getenv("TTS_MODEL", "aura-2-thalia-en").strip()
            or "aura-2-thalia-en",
            max_chars=max_chars,
            chunk_chars=chunk_chars,
            timeout_seconds=timeout_seconds,
            api_token=os.getenv("TTS_API_TOKEN", "").strip() or None,
        )
