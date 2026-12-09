"""Unit tests for the backend External Query Forwarding Framework."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from app.integrations.external_query_forwarder import (
    CustomerInfo,
    ExternalQueryDispatcher,
    ExternalQueryPayload,
    HttpExternalQueryAdapter,
    QueryDetails,
    compute_hmac_signature,
)
from main import create_app


def _sample_payload() -> ExternalQueryPayload:
    return ExternalQueryPayload(
        idempotency_key="req-abc-123",
        source="voice_agent",
        ticket_id=42,
        customer=CustomerInfo(
            name="Aarav Sharma",
            email="aarav@example.com",
            phone="+919876543210",
            user_id=7,
            username="aarav_s",
        ),
        query=QueryDetails(
            query_text="My ETH deposit has been pending for 3 hours.",
            reason="Uncredited deposit",
            team="Trading Support",
            category="deposit",
            language="en-IN",
            priority="high",
        ),
        metadata={"channel": "live_voice"},
    )


@pytest.mark.asyncio
async def test_http_adapter_skips_when_disabled_or_blank_url():
    adapter = HttpExternalQueryAdapter(url="", enabled=False)
    res = await adapter.send(_sample_payload())
    assert res.delivered is False
    assert res.skipped is True
    assert res.attempts == 0


@pytest.mark.asyncio
async def test_http_adapter_bearer_auth_hmac_signature_and_custom_mapper():
    seen: dict = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = request.content
        return httpx.Response(201, json={"ok": True})

    secret = "super-secret-signing-key"
    adapter = HttpExternalQueryAdapter(
        url="https://partner.example.com/v1/queries",
        enabled=True,
        auth_mode="bearer",
        api_key="ext_token_123",
        signing_secret=secret,
        max_retries=1,
        backoff_base_seconds=0.0,
        payload_mapper=lambda p: {
            "fullName": p.customer.name,
            "contactEmail": p.customer.email,
            "contactPhone": p.customer.phone,
            "message": p.query.query_text,
            "team": p.query.team,
        },
        transport=httpx.MockTransport(_handler),
    )

    payload = _sample_payload()
    dispatcher = ExternalQueryDispatcher([adapter])
    results = await dispatcher.dispatch(payload)
    assert len(results) == 1
    assert results[0].delivered is True
    assert results[0].status_code == 201
    assert results[0].attempts == 1

    assert seen["headers"]["authorization"] == "Bearer ext_token_123"
    assert seen["headers"]["idempotency-key"] == "req-abc-123"
    assert seen["headers"]["x-inocys-signature"] == compute_hmac_signature(seen["body"], secret)

    parsed = json.loads(seen["body"].decode("utf-8"))
    assert parsed == {
        "fullName": "Aarav Sharma",
        "contactEmail": "aarav@example.com",
        "contactPhone": "+919876543210",
        "message": "My ETH deposit has been pending for 3 hours.",
        "team": "Trading Support",
    }


@pytest.mark.asyncio
async def test_http_adapter_retries_on_503_and_stops_on_400():
    calls = {"n": 0}

    def _flaky_handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, json={"accepted": True})

    adapter = HttpExternalQueryAdapter(
        url="https://partner.example.com/v1/queries",
        enabled=True,
        auth_mode="api_key",
        api_key="k_123",
        api_key_header="X-Partner-Key",
        max_retries=3,
        backoff_base_seconds=0.0,
        transport=httpx.MockTransport(_flaky_handler),
    )
    res = await adapter.send(_sample_payload())
    assert res.delivered is True
    assert res.attempts == 3

    # 400 Bad Request must NOT be retried
    bad_calls = {"n": 0}

    def _bad_req(_request: httpx.Request) -> httpx.Response:
        bad_calls["n"] += 1
        return httpx.Response(400, text="Invalid payload")

    adapter2 = HttpExternalQueryAdapter(
        url="https://partner.example.com/v1/queries",
        enabled=True,
        max_retries=3,
        backoff_base_seconds=0.0,
        transport=httpx.MockTransport(_bad_req),
    )
    res2 = await adapter2.send(_sample_payload())
    assert res2.delivered is False
    assert res2.status_code == 400
    assert bad_calls["n"] == 1


def test_external_query_api_endpoints_auth_and_rbac():
    app = create_app()
    username = f"extq_{uuid.uuid4().hex[:8]}"
    password = "Str0ngPass!123"

    with TestClient(app) as client:
        # Unauthenticated forward -> 401
        unauth = client.post("/api/external-queries/forward", json={"query_text": "Hello"})
        assert unauth.status_code == 401

        # Unauthenticated status -> 401
        unauth_st = client.get("/api/external-queries/status")
        assert unauth_st.status_code == 401

        r = client.post("/api/auth/register", json={"username": username, "password": password})
        assert r.status_code == 200
        token = r.json()["access_token"]

        # Authenticated user can call /forward (returns skipped=True while disabled in .env)
        fwd = client.post(
            "/api/external-queries/forward",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "name": "Aarav Sharma",
                "email": "aarav@example.com",
                "phone": "+919876543210",
                "query_text": "Need help with OTC onboarding",
                "team": "Business/Sales",
            },
        )
        assert fwd.status_code == 200
        data = fwd.json()
        assert data["idempotency_key"]
        assert data["results"][0]["skipped"] is True

        # Normal user cannot read admin /status -> 403
        st = client.get(
            "/api/external-queries/status",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert st.status_code == 403
