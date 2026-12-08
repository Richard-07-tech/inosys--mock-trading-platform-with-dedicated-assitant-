"""Unit tests for the Vapi phone-agent webhook & public config routes."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import get_settings
from main import create_app


def test_vapi_webhook_secret_validation_and_tool_calls(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vapi_webhook_secret", "test_vapi_secret_987")
    monkeypatch.setattr(settings, "vapi_public_key", "pub_test_123")
    monkeypatch.setattr(settings, "vapi_assistant_id", "asst_test_456")

    app = create_app()
    with TestClient(app) as client:
        # 1. Public config exposes only public key + assistant ID (never secrets)
        cfg = client.get("/v1/vapi/config")
        assert cfg.status_code == 200
        body = cfg.json()
        assert body == {
            "enabled": True,
            "public_key": "pub_test_123",
            "assistant_id": "asst_test_456",
        }
        assert "test_vapi_secret_987" not in cfg.text

        # 2. Wrong or missing secret -> 401
        bad = client.post(
            "/v1/vapi/webhook",
            headers={"x-vapi-secret": "wrong"},
            json={"message": {"type": "status-update"}},
        )
        assert bad.status_code == 401

        # 3. Valid secret + create_ticket + knowledge_query tool-calls
        resp = client.post(
            "/v1/vapi/webhook",
            headers={"x-vapi-secret": "test_vapi_secret_987"},
            json={
                "message": {
                    "type": "tool-calls",
                    "toolCallList": [
                        {
                            "id": "tc_1",
                            "function": {
                                "name": "create_ticket",
                                "arguments": {
                                    "query_text": "Caller reports withdrawal stuck for 48 hours",
                                    "reason": "Stuck withdrawal",
                                    "team": "Trading Support",
                                },
                            },
                        },
                        {
                            "id": "tc_2",
                            "function": {
                                "name": "knowledge_query",
                                "arguments": {"query": "What is the trading fee on Inocys?"},
                            },
                        },
                    ],
                }
            },
        )
        assert resp.status_code == 200
        results = resp.json()["results"]
        assert len(results) == 2
        assert results[0]["toolCallId"] == "tc_1"
        assert "Support ticket #" in results[0]["result"]
        assert "Trading Support" in results[0]["result"]
        assert results[1]["toolCallId"] == "tc_2"
        assert len(results[1]["result"]) > 10


def test_vapi_session_and_call_event_enforce_inocys_protocols_and_user_tickets(monkeypatch):
    import time

    settings = get_settings()
    monkeypatch.setattr(settings, "vapi_public_key", "pub_live_test_key")
    monkeypatch.setattr(settings, "vapi_assistant_id", "")

    app = create_app()
    with TestClient(app) as client:
        uname = f"vapi_caller_{int(time.time() * 1000)}"
        reg = client.post("/api/auth/register", json={"username": uname, "password": "Password123!"})
        assert reg.status_code in (200, 201)
        csrf = client.cookies.get("csrf_token", "")

        # 1. Authenticated /v1/vapi/session returns Inocys transient assistant config
        sess = client.post(
            "/v1/vapi/session",
            headers={"X-CSRF-Token": csrf},
            json={"language_code": "en-IN"},
        )
        assert sess.status_code == 200
        sdata = sess.json()
        assert sdata["enabled"] is True
        assert sdata["public_key"] == "pub_live_test_key"
        assert sdata["assistant_config"]["voice"]["model"] == "eleven_flash_v2_5"
        sys_msg = sdata["assistant_config"]["model"]["messages"][0]["content"]
        assert "AI support assistant for Inocys" in sys_msg

        # 2. User escalation during live call logs a real ticket owned by THIS user
        ev = client.post(
            "/v1/vapi/call-event",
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

        # Verify ticket is visible in the user's own /api/tickets/mine!
        mine = client.get("/api/tickets/mine")
        assert mine.status_code == 200
        assert any(t["id"] == edata["ticket_id"] for t in mine.json()["tickets"])

        # 3. Frontend serves both modes + local CSP-safe Vapi Web SDK bundle
        html = client.get("/").text
        assert 'id="fw-mode-chat"' in html
        assert 'id="fw-mode-call"' in html
        assert 'id="fw-call-pill"' in html
        assert client.get("/static/js/vendor/vapi-web.bundle.js").status_code == 200
        assert client.get("/static/js/vapi-call-client.js").status_code == 200
        assert client.get("/static/js/elevenlabs-call-client.js").status_code == 200


def test_elevenlabs_agent_config_and_signed_url_auth(monkeypatch):
    import time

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

        # 2. Signed URL endpoint requires authentication & CSRF
        unauth = client.post("/v1/elevenlabs-agent/signed-url")
        assert unauth.status_code in (401, 403)

        uname = f"el_caller_{int(time.time() * 1000)}"
        reg = client.post("/api/auth/register", json={"username": uname, "password": "Password123!"})
        assert reg.status_code in (200, 201)
        csrf = client.cookies.get("csrf_token", "")

        # Mock upstream ElevenLabs signed-url HTTP call
        import httpx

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

        # Confirm ticket is visible in user's My Queries (/api/tickets/mine)
        mine = client.get("/api/tickets/mine").json()["tickets"]
        matched = [t for t in mine if t["id"] == tdata["ticket_id"]]
        assert len(matched) == 1
        assert "user@example.com" not in matched[0]["query_text"]

        # 4. Fallback detector also catches "I have transferred your query" assistant phrasing
        fb = client.post(
            "/v1/vapi/call-event",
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
