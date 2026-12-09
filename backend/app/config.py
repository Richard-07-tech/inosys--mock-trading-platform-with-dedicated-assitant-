"""
app/config.py – Application settings loaded from .env via pydantic-settings.
"""

from __future__ import annotations

from functools import lru_cache
import ipaddress
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator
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
        env_file=(".env", "../.env"),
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

    # ── LLM (Groq primary + Sarvam / Cerebras / Ollama fallbacks) ────────────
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
    live_endpointing_ms: int = Field(default=300, ge=100, le=5000)
    live_utterance_end_ms: int = Field(default=1500, ge=1000, le=5000)
    live_use_streaming_pipeline: bool = Field(
        default=True,
        description="Route live widget turns through streaming answer + parallel fast classifier",
    )
    live_classifier_model: str = Field(
        default="",
        description="Optional model override on the existing Groq/Sarvam provider for the ~30-token classifier",
    )
    live_classifier_timeout_ms: int = Field(
        default=350,
        ge=100,
        le=2000,
        description="Hold window (ms) for the first TTS sentence while waiting for the parallel classifier",
    )
    live_filler_hold_ms: int = Field(
        default=800,
        ge=100,
        le=3000,
        description="Floor-holding extension (ms) when the caller utters a hesitation filler (um/uh/hmm/etc.)",
    )
    live_filler_max_hold_ms: int = Field(
        default=2500,
        ge=300,
        le=10000,
        description="Maximum total floor-holding extension (ms) across consecutive fillers before flushing",
    )
    live_tool_filler_delay_ms: int = Field(
        default=600,
        ge=100,
        le=5000,
        description="Emit one short spoken filler if a streaming tool call exceeds this delay (ms)",
    )

    # ── Database, Auth & Escalation ───────────────────────────────────────────
    app_env: str = Field(default="development")
    cookie_secure: bool = Field(default=True)
    trusted_proxies: str = Field(
        default="",
        description="Comma-separated proxy IPs or CIDRs allowed to supply X-Forwarded-For",
    )
    database_url: str = Field(default="sqlite+aiosqlite:///./stt_tickets.db")
    jwt_secret_key: str = Field(default="dev_only_insecure_fallback_set_JWT_SECRET_KEY_in_env")
    jwt_expire_minutes: int = Field(default=1440, ge=5, le=43200)
    jwt_access_expire_minutes: int = Field(default=15, ge=1, le=1440)
    jwt_refresh_expire_days: int = Field(default=7, ge=1, le=90)
    ticket_rate_limit_rpm: int = Field(default=10, ge=1, le=1000)
    ticket_default_team: Literal[
        "Technical/Platform",
        "Trading Support",
        "Business/Sales",
        "Compliance/Legal",
    ] = Field(default="Trading Support")
    tech_seed_username: str = Field(default="")
    tech_seed_password: str = Field(default="")
    tech_webhook_url: str = Field(default="")

    # ── External Query Forwarding API (optional, disabled by default) ─────────
    external_query_api_enabled: bool = Field(default=False)
    external_query_api_url: str = Field(default="")
    external_query_api_auth_mode: Literal["bearer", "api_key", "none"] = Field(default="bearer")
    external_query_api_key: str = Field(default="", description="External API key/token – never logged")
    external_query_api_header: str = Field(default="X-API-Key")
    external_query_api_signing_secret: str = Field(default="", description="Optional HMAC-SHA256 signing secret")
    external_query_api_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    external_query_api_max_retries: int = Field(default=3, ge=0, le=5)

    # ── Upload ────────────────────────────────────────────────────────────────
    max_upload_mb: int = Field(default=25, ge=1, le=250)

    # ── Market Data (Public Exchange + FX) ────────────────────────────────────
    market_data_enabled: bool = Field(default=True)
    market_data_fallback_mode: Literal["auto", "simulated"] = Field(default="auto")
    binance_rest_url: str = Field(default="https://data-api.binance.vision")
    binance_ws_url: str = Field(default="wss://data-stream.binance.vision:443")
    coingecko_price_url: str = Field(
        default="https://api.coingecko.com/api/v3/simple/price?ids=tether&vs_currencies=inr"
    )
    frankfurter_url: str = Field(default="https://api.frankfurter.dev/v1/latest?base=USD&symbols=INR")
    market_stale_seconds: int = Field(default=15, ge=3, le=120)
    market_klines_cache_ttl_seconds: int = Field(default=15, ge=2, le=300)
    market_fx_cache_ttl_seconds: int = Field(default=120, ge=15, le=3600)
    market_rate_limit_rpm: int = Field(default=120, ge=10, le=1000)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    # ── Sarvam AI, ElevenLabs & Optional Distributed Stores ────────────────────
    sarvam_api_key: str = Field(default="", description="Sarvam AI API key – never logged")
    elevenlabs_api_key: str = Field(default="", description="ElevenLabs API key (sk_...) – never logged")
    elevenlabs_agent_id: str = Field(default="", description="ElevenLabs Conversational AI Agent ID")
    elevenlabs_agent_api_key: str = Field(
        default="", description="ElevenLabs Agent API key (falls back to ELEVENLABS_API_KEY) – never logged"
    )
    redis_url: str = Field(default="")
    qdrant_url: str = Field(default="")
    app_config_path: str = Field(default="config/app.yaml")

    # ── Server & CORS ─────────────────────────────────────────────────────────
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(default="INFO")
    cors_allowed_origins: str = Field(
        default="",
        description="Comma-separated allowed CORS origins (defaults to app's own origin)",
    )

    @property
    def trusted_proxy_networks(self) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        raw = (self.trusted_proxies or "").strip()
        if not raw:
            return ()
        nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for entry in raw.split(","):
            item = entry.strip()
            if not item:
                continue
            try:
                nets.append(ipaddress.ip_network(item, strict=False))
            except ValueError:
                continue
        return tuple(nets)

    @property
    def allowed_cors_origins(self) -> list[str]:
        raw = (self.cors_allowed_origins or "").strip()
        if raw:
            origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
            if origins:
                return origins
        defaults = [f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"]
        if self.host and self.host not in ("0.0.0.0", "::", "127.0.0.1", "localhost"):
            defaults.append(f"http://{self.host}:{self.port}")
        return defaults

    @field_validator("deepgram_api_key")
    @classmethod
    def key_must_not_be_placeholder(cls, v: str) -> str:
        if v.lower().startswith("your_") or not v.strip():
            raise ValueError("DEEPGRAM_API_KEY is not set. Copy .env.example → .env and fill in your key.")
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings (reads .env once)."""
    return Settings()  # type: ignore[call-arg]


class ProvidersBehavior(BaseModel):
    stt: Literal["sarvam", "deepgram"] = "sarvam"
    tts: Literal["elevenlabs", "sarvam", "deepgram"] = "elevenlabs"
    llm: Literal["groq", "sarvam"] = "groq"
    embeddings: Literal["e5", "local", "qdrant"] = "e5"


class ElevenLabsBehavior(BaseModel):
    model_id: str = "eleven_flash_v2_5"
    voice_id: str = "EXAVITQu4vr4xnSDxMaL"
    languages: list[str] = Field(default_factory=lambda: ["en-IN", "hi-IN"])


class SarvamBehavior(BaseModel):
    stt_model: str = "saaras:v3"
    tts_model: str = "bulbul:v3"
    tts_speaker: str = "shubh"
    llm_model: str = "sarvam-105b"
    default_language: str = "en-IN"


class VoiceBehavior(BaseModel):
    sentence_chunking: bool = True
    max_sentence_chars: int = 280
    supported_languages: list[str] = Field(
        default_factory=lambda: ["en-IN", "hi-IN", "ta-IN", "te-IN", "kn-IN", "ml-IN"]
    )


class RagBehavior(BaseModel):
    e5_model: str = "intfloat/multilingual-e5-small"
    top_k: int = 4
    min_score: float = 0.12
    chunk_chars: int = 700
    policy_priority_boost: float = 1.35
    corpus_paths: list[str] = Field(default_factory=lambda: ["docs/assistant"])


class SessionBehavior(BaseModel):
    ttl_seconds: int = 3600
    max_history_turns: int = 10


class EscalationBehavior(BaseModel):
    rules: list[str] = Field(
        default_factory=lambda: [
            "account_specific",
            "technical_issue",
            "business_request",
            "compliance_case",
            "unsupported_app",
        ]
    )


class AppBehaviorConfig(BaseModel):
    providers: ProvidersBehavior = Field(default_factory=ProvidersBehavior)
    sarvam: SarvamBehavior = Field(default_factory=SarvamBehavior)
    elevenlabs: ElevenLabsBehavior = Field(default_factory=ElevenLabsBehavior)
    voice: VoiceBehavior = Field(default_factory=VoiceBehavior)
    rag: RagBehavior = Field(default_factory=RagBehavior)
    session: SessionBehavior = Field(default_factory=SessionBehavior)
    escalation: EscalationBehavior = Field(default_factory=EscalationBehavior)


@lru_cache(maxsize=1)
def get_app_behavior(path: str | None = None) -> AppBehaviorConfig:
    """Load non-secret runtime behavior from config/app.yaml."""
    cfg_path = Path(path or get_settings().app_config_path)
    if not cfg_path.is_absolute():
        cfg_path = Path(__file__).resolve().parent.parent / cfg_path
    if not cfg_path.exists():
        return AppBehaviorConfig()
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    return AppBehaviorConfig.model_validate(raw)
