"""
app/config.py – Application settings loaded from .env via pydantic-settings.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Languages confirmed supported by Deepgram Nova-3 (as of 2024-11)
SUPPORTED_LANGUAGES: dict[str, str] = {
    "en": "English (US)",
    "en-IN": "English (India)",
    "hi": "Hindi",
    "ta": "Tamil",
    "bn": "Bengali",
    "gu": "Gujarati",
    "kn": "Kannada",
    "mr": "Marathi",
    "pa": "Punjabi",
    "te": "Telugu",
    "ur": "Urdu",
    "multi": "Multilingual / Hinglish (code-switch)",
}

ALLOWED_MIME_TYPES: set[str] = {
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/mp4",
    "audio/m4a",
    "audio/x-m4a",
    "video/mp4",
    "video/webm",
    "audio/webm",
    "audio/ogg",
}

ALLOWED_EXTENSIONS: set[str] = {".mp3", ".wav", ".m4a", ".mp4", ".webm", ".ogg"}


class Settings(BaseSettings):
    """All runtime configuration; values come from .env or environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Deepgram ──────────────────────────────────────────────────────────────
    deepgram_api_key: str = Field(..., description="Deepgram API key – never logged")
    stt_model: str = Field(default="nova-3", description="Deepgram model name")
    tts_model: str = Field(default="aura-2-thalia-en", description="Deepgram Aura TTS model")
    tts_max_chars: int = Field(default=5000, ge=1, le=32000)
    tts_chunk_chars: int = Field(default=1200, ge=1, le=5000)
    tts_timeout_seconds: float = Field(default=30.0, ge=1.0, le=120.0)
    tts_rate_limit_rpm: int = Field(default=10, ge=1, le=1000)

    # ── LLM (Groq primary + Cerebras / Ollama fallbacks) ─────────────────────
    groq_api_key: str = Field(default="", description="Groq API key – never logged")
    groq_model: str = Field(default="llama-3.3-70b-versatile")

    cerebras_api_key: str = Field(default="", description="Cerebras API key – never logged")
    cerebras_model: str = Field(default="llama3.1-8b")

    ollama_enabled: bool = Field(default=False)
    ollama_base_url: str = Field(default="http://localhost:11434/v1")
    ollama_model: str = Field(default="llama3.2")

    llm_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    llm_max_tokens: int = Field(default=512, ge=16, le=4096)
    llm_max_history_turns: int = Field(default=10, ge=1, le=50)
    max_llm_input_chars: int = Field(default=4000, ge=100, le=32000)

    # ── Security & Privacy ────────────────────────────────────────────────────
    store_transcripts: bool = Field(
        default=False,
        description="Store batch transcripts in memory for export only when enabled",
    )
    rate_limit_rpm: int = Field(default=60, ge=1, le=10000)

    # ── Database, Auth & Escalation ───────────────────────────────────────────
    app_env: str = Field(default="development")
    cookie_secure: bool = Field(default=False)
    database_url: str = Field(default="sqlite+aiosqlite:///./stt_tickets.db")
    jwt_secret_key: str = Field(
        default="dev_only_insecure_fallback_set_JWT_SECRET_KEY_in_env"
    )
    jwt_expire_minutes: int = Field(default=1440, ge=5, le=43200)
    ticket_rate_limit_rpm: int = Field(default=10, ge=1, le=1000)
    tech_seed_username: str = Field(default="")
    tech_seed_password: str = Field(default="")
    tech_webhook_url: str = Field(default="")

    # ── Upload ────────────────────────────────────────────────────────────────
    max_upload_mb: int = Field(default=250, ge=1, le=1000)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    # ── Server ────────────────────────────────────────────────────────────────
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(default="INFO")

    @field_validator("deepgram_api_key")
    @classmethod
    def key_must_not_be_placeholder(cls, v: str) -> str:
        if v.lower().startswith("your_") or not v.strip():
            raise ValueError(
                "DEEPGRAM_API_KEY is not set. Copy .env.example → .env and fill in your key."
            )
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings (reads .env once)."""
    return Settings()  # type: ignore[call-arg]
