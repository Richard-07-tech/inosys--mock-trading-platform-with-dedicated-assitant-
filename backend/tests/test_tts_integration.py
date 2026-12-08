from __future__ import annotations

from io import BytesIO
import logging
from typing import AsyncIterator
import wave

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.db.database import Base, get_db
from app.db.models import User
from app.services.auth_service import create_access_token, hash_password
from app.utils.security import rate_limiter
from tts_module.config import TTSSettings
from tts_module.providers.base import TTSProvider
from tts_module.providers.deepgram_tts import DeepgramTTSProvider


def _wav_bytes() -> bytes:
    output = BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(24000)
        writer.writeframes(b"\x00\x00" * 24)
    return output.getvalue()


class MockAudioProvider(TTSProvider):
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.audio = _wav_bytes()

    async def synthesize(self, text: str) -> bytes:
        self.texts.append(text)
        return self.audio


@pytest_asyncio.fixture
async def tts_app_client():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as connection:
        import app.db.models  # noqa: F401

        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    from app.api.tts_routes import reset_tts_rate_limiter
    from main import create_app

    rate_limiter.reset()
    reset_tts_rate_limiter()
    application = create_app()
    application.dependency_overrides[get_db] = override_get_db
    provider = MockAudioProvider()
    application.state.tts_service.provider = provider

    async with AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://test",
    ) as client:
        yield client, application, provider, session_factory

    application.dependency_overrides.clear()
    await engine.dispose()


async def _login(client: AsyncClient, username: str = "tts-user") -> None:
    registration = await client.post(
        "/api/auth/register",
        json={"username": username, "password": "testpass123"},
    )
    assert registration.status_code == 200
    login = await client.post(
        "/api/auth/login",
        json={"username": username, "password": "testpass123"},
    )
    assert login.status_code == 200


def _csrf(client: AsyncClient, token: str | None = None) -> dict[str, str]:
    csrf_token = token if token is not None else client.cookies.get("csrf_token", "")
    return {"X-CSRF-Token": csrf_token}


@pytest.mark.asyncio
async def test_tts_requires_authenticated_user(tts_app_client) -> None:
    client, _, _, _ = tts_app_client
    response = await client.post("/api/tts", json={"text": "Assistant reply."})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_tts_rejects_missing_and_invalid_csrf(tts_app_client) -> None:
    client, _, _, _ = tts_app_client
    await _login(client)

    missing = await client.post("/api/tts", json={"text": "Assistant reply."})
    invalid = await client.post(
        "/api/tts",
        json={"text": "Assistant reply."},
        headers=_csrf(client, "invalid-csrf-token"),
    )
    assert missing.status_code == 403
    assert invalid.status_code == 403


@pytest.mark.asyncio
async def test_tts_requires_csrf_even_for_bearer_auth(tts_app_client) -> None:
    client, _, _, session_factory = tts_app_client
    async with session_factory() as session:
        user = User(
            username="bearer-tts-user",
            password_hash=hash_password("testpass123"),
            role="user",
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        token = create_access_token(user.id, user.username, user.role)

    response = await client.post(
        "/api/tts",
        json={"text": "Assistant reply."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_tts_success_requires_csrf_and_returns_uncached_wav(tts_app_client) -> None:
    client, _, provider, _ = tts_app_client
    await _login(client)

    response = await client.post(
        "/api/tts",
        json={"text": "Assistant reply only."},
        headers=_csrf(client),
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.headers["cache-control"] == "no-store"
    assert response.content == provider.audio
    assert provider.texts == ["Assistant reply only."]
    assert (await client.get("/api/tts/health")).json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_tts_applies_stricter_per_user_rate_limit(
    tts_app_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.tts_routes import reset_tts_rate_limiter
    from app.config import get_settings

    client, _, _, _ = tts_app_client
    await _login(client)
    monkeypatch.setattr(get_settings(), "tts_rate_limit_rpm", 1)

    first = await client.post(
        "/api/tts",
        json={"text": "One."},
        headers=_csrf(client),
    )
    second = await client.post(
        "/api/tts",
        json={"text": "Two."},
        headers=_csrf(client),
    )
    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json() == {
        "detail": "Speech rate limit exceeded. Please wait before trying again."
    }
    reset_tts_rate_limiter()


@pytest.mark.asyncio
async def test_tts_rejects_oversized_input_before_provider_call(tts_app_client) -> None:
    client, _, provider, _ = tts_app_client
    await _login(client)
    max_chars = len(provider.texts) + 5000

    response = await client.post(
        "/api/tts",
        json={"text": "x" * (max_chars + 1)},
        headers=_csrf(client),
    )
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid text input."}
    assert provider.texts == []


@pytest.mark.asyncio
async def test_deepgram_failure_is_generic_and_never_logs_text_or_key(
    tts_app_client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, application, _, _ = tts_app_client
    await _login(client)
    private_text = "private assistant reply: customer@example.invalid"
    api_key = "backend-only-test-key"

    async def reject_credentials(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="provider body must not escape")

    application.state.tts_service.provider = DeepgramTTSProvider(
        TTSSettings(deepgram_api_key=api_key),
        transport=httpx.MockTransport(reject_credentials),
    )
    caplog.set_level(logging.DEBUG)

    response = await client.post(
        "/api/tts",
        json={"text": private_text},
        headers=_csrf(client),
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Speech provider unavailable."}
    assert private_text not in response.text
    assert api_key not in response.text
    assert "provider body must not escape" not in response.text
    assert private_text not in caplog.text
    assert api_key not in caplog.text
    assert "provider body must not escape" not in caplog.text


@pytest.mark.asyncio
async def test_successful_audio_and_text_are_not_logged(
    tts_app_client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, _, provider, _ = tts_app_client
    await _login(client)
    private_text = "private assistant text not for logs"
    audio_marker = b"audio-marker-never-log"
    provider.audio = audio_marker
    caplog.set_level(logging.DEBUG)

    response = await client.post(
        "/api/tts",
        json={"text": private_text},
        headers=_csrf(client),
    )

    assert response.status_code == 200
    assert response.content == audio_marker
    assert private_text not in caplog.text
    assert audio_marker.decode() not in caplog.text


@pytest.mark.asyncio
async def test_elevenlabs_tts_module_uses_flash_v2_5() -> None:
    import json
    from tts_module.providers.elevenlabs_tts import ElevenLabsTTSModuleProvider

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, content=b"ID3mp3bytes")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = ElevenLabsTTSModuleProvider(
            api_key="sk_test_key_12345",
            client=client,
        )
        audio = await provider.synthesize("Hello from Inocys")

    assert audio == b"ID3mp3bytes"
    assert provider.model_id == "eleven_flash_v2_5"
    assert captured["body"]["model_id"] == "eleven_flash_v2_5"


@pytest.mark.asyncio
async def test_elevenlabs_stream_time_to_first_audio_chunk_and_barge_in(caplog) -> None:
    """Measure TTFAC for ElevenLabs native /stream and verify barge-in cancellation & error logging."""
    import asyncio
    import time

    from app.providers.elevenlabs_provider import ElevenLabsProviderError, ElevenLabsTTSProvider
    from tts_module.providers.base import ProviderNetworkError
    from tts_module.providers.elevenlabs_tts import ElevenLabsTTSModuleProvider

    class _ChunkedAudioStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"ID3_CHUNK_1"
            await asyncio.sleep(0.12)
            yield b"ID3_CHUNK_2"

    captured_urls: list[str] = []

    def stream_handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return httpx.Response(200, stream=_ChunkedAudioStream())

    # 1. Measure TTFAC on tts_module ElevenLabsTTSModuleProvider.stream()
    mod_provider = ElevenLabsTTSModuleProvider(
        api_key="sk_test_key_12345",
        transport=httpx.MockTransport(stream_handler),
    )
    t0 = time.perf_counter()
    first_chunk_elapsed = None
    chunks: list[bytes] = []
    async for ch in mod_provider.stream("Hello streaming world."):
        if first_chunk_elapsed is None:
            first_chunk_elapsed = time.perf_counter() - t0
        chunks.append(ch)
    total_elapsed = time.perf_counter() - t0

    assert chunks == [b"ID3_CHUNK_1", b"ID3_CHUNK_2"]
    assert "/stream" in captured_urls[0]
    assert first_chunk_elapsed is not None
    # First audio chunk MUST arrive well before the full sentence finishes
    assert first_chunk_elapsed < total_elapsed * 0.6

    # 2. Measure TTFAC on app.providers ElevenLabsTTSProvider.stream() + barge-in cancel
    app_provider = ElevenLabsTTSProvider(
        api_key="sk_test_key_12345",
        transport=httpx.MockTransport(stream_handler),
    )
    t1 = time.perf_counter()
    got: list[bytes] = []

    async def _consume_and_cancel() -> None:
        async for ch in app_provider.stream("Cancel me after first chunk."):
            got.append(ch)
            if len(got) == 1:
                raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await _consume_and_cancel()
    cancel_elapsed = time.perf_counter() - t1
    assert got == [b"ID3_CHUNK_1"]
    assert cancel_elapsed < 0.09  # Cancelled cleanly before chunk 2's 120ms sleep

    # 3. Streaming errors are logged and raised (never swallowed)
    def err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, content=b"Service unavailable")

    caplog.set_level(logging.WARNING)
    err_mod = ElevenLabsTTSModuleProvider(
        api_key="sk_test_key_12345",
        transport=httpx.MockTransport(err_handler),
    )
    with pytest.raises(ProviderNetworkError):
        async for _ in err_mod.stream("Fail loudly"):
            pass
    assert "ElevenLabs stream failed" in caplog.text

    err_app = ElevenLabsTTSProvider(
        api_key="sk_test_key_12345",
        transport=httpx.MockTransport(err_handler),
    )
    with pytest.raises(ElevenLabsProviderError):
        async for _ in err_app.stream("Fail loudly"):
            pass


@pytest.mark.asyncio
async def test_warm_e5_model_fails_loudly_when_unavailable(monkeypatch) -> None:
    import app.providers.e5_embedding as e5_mod

    def _boom(_name: str) -> float:
        raise OSError("model weights missing")

    monkeypatch.setattr(e5_mod, "preload_e5_model", _boom)
    with pytest.raises(RuntimeError, match="failed to load at startup"):
        await e5_mod.warm_e5_model("intfloat/multilingual-e5-small")


def test_settings_fails_loudly_when_deepgram_api_key_missing(monkeypatch) -> None:
    """Confirm fail-fast Settings validation is intact even with conftest test defaults."""
    from pydantic import ValidationError
    from app.config import Settings

    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    with pytest.raises(ValidationError, match="deepgram_api_key"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_build_tts_provider_all_key_combinations() -> None:
    """Cover every branch of build_tts_provider() without network calls."""
    from app.config import AppBehaviorConfig, Settings
    from app.providers.elevenlabs_provider import ElevenLabsTTSProvider, HybridTTSProvider
    from app.providers.registry import DeepgramTTSAdapter, build_tts_provider
    from app.providers.sarvam_provider import SarvamTTSProvider

    behavior = AppBehaviorConfig()  # default providers.tts == "elevenlabs"

    def _make_settings(*, el_key: str = "", sarvam_key: str = "") -> Settings:
        return Settings(
            _env_file=None,
            deepgram_api_key="test_deepgram_key_only",
            elevenlabs_api_key=el_key,
            sarvam_api_key=sarvam_key,
        )

    # 1. Both ElevenLabs and Sarvam keys -> Hybrid(ElevenLabs + Sarvam)
    both = build_tts_provider(
        _make_settings(el_key="sk_test_el_only", sarvam_key="sarvam_test_only"),
        behavior,
    )
    assert isinstance(both, HybridTTSProvider)
    assert isinstance(both._primary, ElevenLabsTTSProvider)
    assert isinstance(both._fallback, SarvamTTSProvider)
    assert both.name == "elevenlabs+sarvam"

    # 2. ElevenLabs key only -> Hybrid(ElevenLabs + Deepgram)
    el_only = build_tts_provider(_make_settings(el_key="sk_test_el_only"), behavior)
    assert isinstance(el_only, HybridTTSProvider)
    assert isinstance(el_only._primary, ElevenLabsTTSProvider)
    assert isinstance(el_only._fallback, DeepgramTTSAdapter)
    assert el_only.name == "elevenlabs+deepgram"

    # 3. Sarvam key only -> SarvamTTSProvider
    sarvam_only = build_tts_provider(_make_settings(sarvam_key="sarvam_test_only"), behavior)
    assert isinstance(sarvam_only, SarvamTTSProvider)
    assert sarvam_only.name == "sarvam"

    # 4. Neither ElevenLabs nor Sarvam -> DeepgramTTSAdapter fallback (must not raise)
    neither = build_tts_provider(_make_settings(), behavior)
    assert isinstance(neither, DeepgramTTSAdapter)
    assert neither.name == "deepgram"
    assert neither.mime_type == "audio/mpeg"


