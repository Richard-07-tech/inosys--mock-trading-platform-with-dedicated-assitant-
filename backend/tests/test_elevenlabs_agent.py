"""Unit tests for ElevenLabs Live Voice Agent config, signed URL, call-event bridge, and removed Vapi routes."""

from __future__ import annotations

import time

import httpx
from fastapi.testclient import TestClient

from app.config import get_settings
from main import create_app


def test_elevenlabs_agent_config_signed_url_and_call_event(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "elevenlabs_agent_id", "agent_test_123")
    monkeypatch.setattr(settings, "elevenlabs_agent_api_key", "sk_test_secret_never_exposed")

    app = create_app()
    with TestClient(app) as client:
        # 1. Public config never exposes API key
        cfg = client.get("/v1/elevenlabs-agent/config")
        assert cfg.status_code == 200
        assert cfg.json() == {"enabled": True, "agent_id": "agent_test_123"}
        assert "sk_test_secret_never_exposed" not in cfg.text

        # Legacy Vapi routes are completely removed
        assert client.get("/v1/vapi/config").status_code == 404
        assert client.post("/v1/vapi/webhook", json={}).status_code == 404

        # 2. Signed URL endpoint requires authentication & CSRF
        unauth = client.post("/v1/elevenlabs-agent/signed-url")
        assert unauth.status_code in (401, 403)

        uname = f"el_caller_{int(time.time() * 1000)}"
        reg = client.post("/api/auth/register", json={"username": uname, "password": "Password123!"})
        assert reg.status_code in (200, 201)
        csrf = client.cookies.get("csrf_token", "")

        # Mock upstream ElevenLabs signed-url HTTP call
        class _MockResp:
            status_code = 200

            def json(self):
                return {"signed_url": "wss://api.elevenlabs.io/v1/convai/conversation?signature=mock"}

        async def _fake_get(self, url, **kwargs):
            assert kwargs["params"]["agent_id"] == "agent_test_123"
            assert kwargs["headers"]["xi-api-key"] == "sk_test_secret_never_exposed"
            return _MockResp()

        monkeypatch.setattr(httpx.AsyncClient, "get", _fake_get)
        signed = client.post("/v1/elevenlabs-agent/signed-url", headers={"X-CSRF-Token": csrf})
        assert signed.status_code == 200
        sdata = signed.json()
        assert sdata["signed_url"].startswith("wss://api.elevenlabs.io/")
        assert sdata["agent_id"] == "agent_test_123"

        # 3. Direct client_tool_call ticket creation creates a real ticket owned by THIS user
        t_resp = client.post(
            "/v1/elevenlabs-agent/create-ticket",
            headers={"X-CSRF-Token": csrf},
            json={
                "query_text": "Caller cannot withdraw BTC, email user@example.com",
                "reason": "Stuck withdrawal on live call",
                "team": "Trading Support",
            },
        )
        assert t_resp.status_code == 200
        tdata = t_resp.json()
        assert isinstance(tdata["ticket_id"], int) and tdata["ticket_id"] > 0
        assert tdata["team"] == "Trading Support"
        assert f"#{tdata['ticket_id']}" in tdata["tool_result"]

        mine = client.get("/api/tickets/mine").json()["tickets"]
        matched = [t for t in mine if t["id"] == tdata["ticket_id"]]
        assert len(matched) == 1
        assert "user@example.com" not in matched[0]["query_text"]

        # 4. User-transcript bridge redacts PII and escalates intent to a real ticket
        ev = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"X-CSRF-Token": csrf},
            json={
                "role": "user",
                "text": "My withdrawal is stuck for 2 days, my email is test@example.com",
                "language_code": "en-IN",
            },
        )
        assert ev.status_code == 200
        edata = ev.json()
        assert edata["escalated"] is True
        assert isinstance(edata["ticket_id"], int) and edata["ticket_id"] > 0
        assert edata["team"] == "Trading Support"
        assert "test@example.com" not in edata["sanitized_text"]

        # 5. Assistant fallback detector catches "I have transferred your query" phrasing
        fb = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"X-CSRF-Token": csrf},
            json={
                "role": "assistant",
                "text": "I have transferred your query to our support team. They'll pick it up from here.",
                "last_user_text": "My bank verification keeps failing",
                "language_code": "en-IN",
            },
        )
        assert fb.status_code == 200
        fb_data = fb.json()
        assert fb_data["escalated"] is True
        assert isinstance(fb_data["ticket_id"], int) and fb_data["ticket_id"] > 0


def test_call_event_auth_csrf_user_binding_and_rate_limit():
    """Verify /v1/elevenlabs-agent/call-event enforces auth, CSRF, user_id binding, and rate limiting."""
    app = create_app()
    with TestClient(app) as client:
        payload = {"role": "user", "text": "What are the spot trading fees?", "language_code": "en-IN"}

        # 1. Unauthenticated request is rejected (401)
        unauth = client.post("/v1/elevenlabs-agent/call-event", json=payload)
        assert unauth.status_code == 401

        # 2. Invalid Bearer token is rejected (401)
        bad_bearer = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"Authorization": "Bearer not-a-valid-jwt-token"},
            json=payload,
        )
        assert bad_bearer.status_code == 401

        # Register a real user and obtain cookie + CSRF + Bearer token
        uname = f"el_sec_{int(time.time() * 1000)}"
        reg = client.post("/api/auth/register", json={"username": uname, "password": "Password123!"})
        assert reg.status_code in (200, 201)
        csrf = client.cookies.get("csrf_token", "")
        assert csrf
        token_resp = client.post(
            "/api/auth/token",
            json={"username": uname, "password": "Password123!"},
        )
        assert token_resp.status_code == 200
        access_token = token_resp.json()["access_token"]

        # 3. Cookie-authenticated request with missing or wrong CSRF token is rejected (403)
        no_csrf = client.post("/v1/elevenlabs-agent/call-event", json=payload)
        assert no_csrf.status_code == 403
        bad_csrf = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"X-CSRF-Token": "wrong-csrf-token"},
            json=payload,
        )
        assert bad_csrf.status_code == 403

        # 4. Caller cannot inject user_id in request body (extra="forbid" -> 422)
        spoofed = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"X-CSRF-Token": csrf},
            json={**payload, "user_id": 99999},
        )
        assert spoofed.status_code == 422

        # 5. Valid cookie + CSRF request succeeds (200)
        ok_cookie = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"X-CSRF-Token": csrf},
            json=payload,
        )
        assert ok_cookie.status_code == 200

        # Valid Bearer request succeeds without CSRF header (200)
        ok_bearer = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"Authorization": f"Bearer {access_token}"},
            json=payload,
        )
        assert ok_bearer.status_code == 200

        # 6. Rate limit (120/min per user on v1_el_event:{user_id}) triggers 429
        # 2 valid requests already consumed above; send 118 more to hit 120, then 121st must return 429.
        for _ in range(118):
            r = client.post(
                "/v1/elevenlabs-agent/call-event",
                headers={"X-CSRF-Token": csrf},
                json=payload,
            )
            assert r.status_code == 200

        throttled = client.post(
            "/v1/elevenlabs-agent/call-event",
            headers={"X-CSRF-Token": csrf},
            json=payload,
        )
        assert throttled.status_code == 429
