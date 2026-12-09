"""Tests for short-lived access JWTs, rotating refresh tokens, Bearer endpoint, and revocation."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.services.auth_service import decode_access_token, decode_refresh_token
from main import create_app


def _unique_user(prefix: str = "jwtu") -> tuple[str, str]:
    return f"{prefix}_{uuid.uuid4().hex[:8]}", "Str0ngPass!123"


def test_bearer_token_endpoint_claims_and_refresh_rejection_as_access():
    app = create_app()
    username, password = _unique_user("bearer")
    with TestClient(app) as client:
        reg = client.post("/api/auth/register", json={"username": username, "password": password})
        assert reg.status_code == 200
        reg_data = reg.json()
        assert reg_data["token_type"] == "bearer"
        assert reg_data["expires_in"] == 900  # 15 minutes default
        assert reg_data["access_token"]
        assert reg_data["refresh_token"]

        # Verify access & refresh JWT claims
        acc_claims = decode_access_token(reg_data["access_token"])
        ref_claims = decode_refresh_token(reg_data["refresh_token"])
        assert acc_claims is not None
        assert ref_claims is not None
        assert acc_claims["type"] == "access"
        assert ref_claims["type"] == "refresh"
        assert acc_claims["jti"] != ref_claims["jti"]
        assert acc_claims["tv"] == 0
        assert acc_claims["exp"] - acc_claims["iat"] == 900
        assert ref_claims["exp"] - ref_claims["iat"] == 7 * 86400

        # Refresh token MUST NOT be accepted as an access token
        assert decode_access_token(reg_data["refresh_token"]) is None

    # Fresh client without cookies: use /api/auth/token (Bearer-only)
    with TestClient(app) as api_client:
        tok = api_client.post("/api/auth/token", json={"username": username, "password": password})
        assert tok.status_code == 200
        assert "set-cookie" not in {k.lower() for k in tok.headers.keys()}
        body = tok.json()

        # Access token works as Bearer
        me_ok = api_client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {body['access_token']}"},
        )
        assert me_ok.status_code == 200
        assert me_ok.json()["username"] == username

        # Refresh token rejected as Bearer on /me
        me_bad = api_client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {body['refresh_token']}"},
        )
        assert me_bad.status_code == 401


def test_refresh_token_rotation_and_reuse_detection():
    app = create_app()
    username, password = _unique_user("rotate")
    with TestClient(app) as client:
        reg = client.post("/api/auth/register", json={"username": username, "password": password})
        assert reg.status_code == 200
        r1 = reg.json()["refresh_token"]

    with TestClient(app) as api_client:
        # Rotate r1 -> r2
        rot = api_client.post("/api/auth/refresh", json={"refresh_token": r1})
        assert rot.status_code == 200
        d2 = rot.json()
        a2, r2 = d2["access_token"], d2["refresh_token"]
        assert r2 != r1

        # New access token a2 works
        assert api_client.get("/api/auth/me", headers={"Authorization": f"Bearer {a2}"}).status_code == 200

        # Replaying old rotated token r1 triggers reuse detection -> 401 and revokes ALL sessions
        reuse = api_client.post("/api/auth/refresh", json={"refresh_token": r1})
        assert reuse.status_code == 401
        assert "reuse" in reuse.json()["detail"].lower()

        # Even the previously valid a2 and r2 are now immediately revoked!
        assert api_client.get("/api/auth/me", headers={"Authorization": f"Bearer {a2}"}).status_code == 401
        assert api_client.post("/api/auth/refresh", json={"refresh_token": r2}).status_code == 401


def test_logout_and_password_change_revoke_copied_bearer_tokens():
    app = create_app()
    username, password = _unique_user("revoke")
    with TestClient(app) as client:
        reg = client.post("/api/auth/register", json={"username": username, "password": password})
        assert reg.status_code == 200
        copied_access = reg.json()["access_token"]
        copied_refresh = reg.json()["refresh_token"]

        # Logout via Bearer revokes token_version and all refresh tokens
        out = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {copied_access}"})
        assert out.status_code == 200

    with TestClient(app) as api_client:
        # Copied access and refresh tokens are immediately rejected after logout
        assert api_client.get("/api/auth/me", headers={"Authorization": f"Bearer {copied_access}"}).status_code == 401
        assert api_client.post("/api/auth/refresh", json={"refresh_token": copied_refresh}).status_code == 401

        # Log back in and change password
        tok = api_client.post("/api/auth/token", json={"username": username, "password": password})
        assert tok.status_code == 200
        old_access = tok.json()["access_token"]
        old_refresh = tok.json()["refresh_token"]

        new_pw = "NewStr0ngPass!456"
        chg = api_client.post(
            "/api/auth/change-password",
            headers={"Authorization": f"Bearer {old_access}"},
            json={"current_password": password, "new_password": new_pw},
        )
        assert chg.status_code == 200
        fresh_access = chg.json()["access_token"]

        # Old tokens are revoked; fresh token works
        assert api_client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_access}"}).status_code == 401
        assert api_client.post("/api/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401
        assert api_client.get("/api/auth/me", headers={"Authorization": f"Bearer {fresh_access}"}).status_code == 200
