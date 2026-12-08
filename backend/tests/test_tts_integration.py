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
