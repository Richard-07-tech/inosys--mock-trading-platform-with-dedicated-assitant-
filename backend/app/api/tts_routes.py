"""App-specific authentication and rate-limit wiring for TTS."""

import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, status

import app.config
from app.config import Settings
from app.db.models import User
from app.services.auth_service import (
    CSRF_COOKIE_NAME,
    COOKIE_NAME,
    enforce_csrf,
    get_current_user,
)
from app.utils.security import (
    SlidingWindowRateLimiter,
    enforce_rate_limit,
)
from tts_module.config import TTSSettings
from tts_module.providers.deepgram_tts import DeepgramTTSProvider
from tts_module.providers.elevenlabs_tts import ElevenLabsTTSModuleProvider
from tts_module.router import create_tts_router
from tts_module.service import TTSService


_tts_user_rate_limiter = SlidingWindowRateLimiter(window_seconds=60)


async def require_tts_user(
    user: User = Depends(get_current_user),
) -> User:
    if user.role not in {"user", "tech"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="TTS is not available for this account.",
        )
    return user


async def enforce_tts_rate_limit(
    request: Request,
    user: User = Depends(require_tts_user),
) -> None:
    await enforce_rate_limit(request)
    settings = app.config.get_settings()
    if not _tts_user_rate_limiter.allow(
        f"tts-user:{user.id}",
        getattr(settings, "tts_rate_limit_rpm", 10),
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Speech rate limit exceeded. Please wait before trying again.",
        )


async def enforce_tts_csrf(request: Request) -> None:
    csrf_token = request.cookies.get(CSRF_COOKIE_NAME)
    header_token = request.headers.get("x-csrf-token")
    if (
        not csrf_token
        or not header_token
        or not secrets.compare_digest(csrf_token, header_token)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token.",
        )
    await enforce_csrf(
        request,
        access_token=request.cookies.get(COOKIE_NAME),
        csrf_token=csrf_token,
        x_csrf_token=header_token,
    )


def build_tts_router(settings: Settings) -> tuple[APIRouter, TTSService]:
    behavior = app.config.get_app_behavior()
    tts_settings = TTSSettings(
        deepgram_api_key=settings.deepgram_api_key,
        model=getattr(settings, "tts_model", "aura-2-thalia-en"),
        max_chars=getattr(settings, "tts_max_chars", 5000),
        chunk_chars=getattr(settings, "tts_chunk_chars", 1200),
        timeout_seconds=getattr(settings, "tts_timeout_seconds", 30.0),
    )
    el_key = (getattr(settings, "elevenlabs_api_key", "") or "").strip()
    if behavior.providers.tts == "elevenlabs" and el_key.startswith("sk_"):
        provider = ElevenLabsTTSModuleProvider(
            api_key=el_key,
            voice_id=behavior.elevenlabs.voice_id,
            model_id=behavior.elevenlabs.model_id,
            timeout_seconds=tts_settings.timeout_seconds,
        )
    else:
        provider = DeepgramTTSProvider(tts_settings)

    service = TTSService(
        provider,
        max_chars=tts_settings.max_chars,
        chunk_chars=tts_settings.chunk_chars,
        timeout_seconds=tts_settings.timeout_seconds,
    )
    router = create_tts_router(
        service,
        auth_dependency=require_tts_user,
        rate_limit_dependency=enforce_tts_rate_limit,
        csrf_dependency=enforce_tts_csrf,
    )
    return router, service


def reset_tts_rate_limiter() -> None:
    """Reset TTS-specific counters for isolated tests."""
    _tts_user_rate_limiter.reset()
