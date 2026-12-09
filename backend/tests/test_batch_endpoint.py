"""
tests/test_batch_endpoint.py – Integration tests for POST /api/transcribe.

Mocks the Deepgram SDK so no real API calls are made.
"""

from __future__ import annotations

import os
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

# Set env vars BEFORE importing app modules
os.environ.setdefault("DEEPGRAM_API_KEY", "test_key_12345")
os.environ.setdefault("STT_MODEL", "nova-3")


@pytest.fixture(autouse=True)
def mock_settings(monkeypatch):
    """Patch get_settings to return a predictable test config."""
    from app.config import Settings

    settings = MagicMock(spec=Settings)
    settings.deepgram_api_key = "test_key_12345"
    settings.stt_model = "nova-3"
    settings.max_upload_mb = 25
    settings.max_upload_bytes = 25 * 1024 * 1024
    settings.store_transcripts = True
    settings.rate_limit_rpm = 1000
    settings.max_llm_input_chars = 4000
    settings.llm_max_history_turns = 10
    settings.llm_max_tokens = 512
    settings.groq_api_key = ""
    settings.cerebras_api_key = ""
    settings.ollama_enabled = False
    settings.log_level = "DEBUG"
    settings.host = "0.0.0.0"
    settings.port = 8000
    settings.database_url = "sqlite+aiosqlite:///:memory:"
    settings.jwt_secret_key = "test_jwt_secret_key_at_least_32_chars_long"
    settings.jwt_expire_minutes = 1440
    settings.ticket_rate_limit_rpm = 1000
    settings.tech_seed_username = ""
    settings.tech_seed_password = ""
    settings.tech_webhook_url = ""

    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.batch_routes.get_settings", lambda: settings)
    monkeypatch.setattr("app.services.batch_service.get_settings", lambda: settings)
    monkeypatch.setattr("main.init_db", AsyncMock())
    monkeypatch.setattr("main.seed_tech_from_env", AsyncMock())
    return settings


MOCK_RESULT = {
    "transcript": "Hello world this is a test.",
    "words": [
        {"word": "Hello", "start": 0.0, "end": 0.4, "confidence": 0.99, "speaker": None, "punctuated_word": "Hello"},
        {"word": "world", "start": 0.5, "end": 0.9, "confidence": 0.98, "speaker": None, "punctuated_word": "world"},
    ],
    "confidence": 0.99,
    "language": "en",
    "duration": 3.5,
    "paragraphs": None,
    "utterances": None,
    "raw": {},
}


@pytest.fixture
def client():
    """Authenticated test client for batch endpoint tests."""
    from app.db.models import User
    from app.services.auth_service import get_current_user

    with patch("app.api.batch_routes._get_provider") as mock_provider_factory:
        mock_provider = MagicMock()
        mock_provider.transcribe_file = AsyncMock(return_value=MOCK_RESULT)
        mock_provider_factory.return_value = mock_provider

        from main import app

        app.dependency_overrides[get_current_user] = lambda: User(
            id=1, username="batch_test_user", password_hash="x", role="user"
        )
        try:
            with TestClient(app, raise_server_exceptions=True) as c:
                yield c
        finally:
            app.dependency_overrides.pop(get_current_user, None)


# ── health check ──────────────────────────────────────────────────────────────


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


# ── languages list ────────────────────────────────────────────────────────────


def test_languages(client):
    r = client.get("/api/languages")
    assert r.status_code == 200
    data = r.json()
    assert "en" in data["languages"]
    assert "hi" in data["languages"]
    assert "ta" in data["languages"]


def test_transcribe_requires_auth():
    from main import app

    with TestClient(app, raise_server_exceptions=True) as c:
        r = c.post(
            "/api/transcribe",
            files={"file": ("test.mp3", BytesIO(b"\x00" * 128), "audio/mpeg")},
            data={"language": "en"},
        )
    assert r.status_code == 401


# ── successful transcription ──────────────────────────────────────────────────


def test_transcribe_success(client):
    fake_audio = b"\x00" * 1024  # 1 KB of silence

    # Patch where it's used (the route module imports it)
    with patch("app.api.batch_routes.run_batch_transcription", new_callable=AsyncMock) as mock_run:
        mock_run.return_value = {**MOCK_RESULT, "job_id": "abc-123", "filename": "test.mp3", "created_at": 0}

        r = client.post(
            "/api/transcribe",
            files={"file": ("test.mp3", BytesIO(fake_audio), "audio/mpeg")},
            data={"language": "en", "smart_format": "true", "punctuate": "true", "diarize": "false"},
        )

    assert r.status_code == 200
    body = r.json()
    assert body["transcript"] == "Hello world this is a test."
    assert body["job_id"] == "abc-123"
    assert len(body["words"]) == 2


# ── invalid language ──────────────────────────────────────────────────────────


def test_transcribe_invalid_language(client):
    fake_audio = b"\x00" * 512
    r = client.post(
        "/api/transcribe",
        files={"file": ("test.mp3", BytesIO(fake_audio), "audio/mpeg")},
        data={"language": "klingon"},
    )
    assert r.status_code == 422
    assert "Unsupported language" in r.json()["detail"]


# ── unsupported extension ─────────────────────────────────────────────────────


def test_transcribe_bad_extension(client):
    r = client.post(
        "/api/transcribe",
        files={"file": ("document.pdf", BytesIO(b"PDF bytes"), "application/pdf")},
        data={"language": "en"},
    )
    assert r.status_code == 415


# ── missing file ──────────────────────────────────────────────────────────────


def test_transcribe_no_file(client):
    r = client.post("/api/transcribe", data={"language": "en"})
    assert r.status_code == 422  # FastAPI validation error


# ── export endpoint ───────────────────────────────────────────────────────────


def test_export_not_found(client):
    r = client.get("/api/export/nonexistent-job?fmt=txt")
    assert r.status_code == 404


def test_export_bad_format(client):
    # First create a cached result by patching _results directly
    from app.services import batch_service

    batch_service._results["test-job"] = {**MOCK_RESULT, "job_id": "test-job"}

    r = client.get("/api/export/test-job?fmt=docx")
    assert r.status_code == 400
    assert "Unknown format" in r.json()["detail"]


def test_export_txt(client):
    from app.services import batch_service

    batch_service._results["txt-job"] = {**MOCK_RESULT, "job_id": "txt-job"}

    r = client.get("/api/export/txt-job?fmt=txt")
    assert r.status_code == 200
    assert "Hello world" in r.text


def test_export_srt(client):
    from app.services import batch_service

    batch_service._results["srt-job"] = {**MOCK_RESULT, "job_id": "srt-job"}

    r = client.get("/api/export/srt-job?fmt=srt")
    assert r.status_code == 200
    assert " --> " in r.text


def test_export_json(client):
    from app.services import batch_service

    batch_service._results["json-job"] = {**MOCK_RESULT, "job_id": "json-job"}

    r = client.get("/api/export/json-job?fmt=json")
    assert r.status_code == 200
    import json

    parsed = json.loads(r.content)
    assert parsed["transcript"] == "Hello world this is a test."


def test_batch_results_cache_bounds_size_and_expires_ttl(monkeypatch):
    import time
    from app.services import batch_service

    batch_service._results.clear()
    now = time.time()
    batch_service.cache_result("expired", {"created_at": now - 7200}, ttl_seconds=60, max_size=2)
    batch_service.cache_result("job1", {"created_at": now}, ttl_seconds=60, max_size=2)
    batch_service.cache_result("job2", {"created_at": now}, ttl_seconds=60, max_size=2)
    batch_service.cache_result("job3", {"created_at": now}, ttl_seconds=60, max_size=2)

    assert "expired" not in batch_service._results
    assert "job1" not in batch_service._results  # Evicted oldest to respect max_size=2
    assert list(batch_service._results.keys()) == ["job2", "job3"]
    batch_service._results.clear()
