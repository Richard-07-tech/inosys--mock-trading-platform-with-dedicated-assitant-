"""
app/services/auth_service.py – Password hashing (bcrypt), short-lived access JWTs,
rotating refresh tokens (hashed in DB), token_version revocation, CSRF, and RBAC.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import get_db
from app.db.models import RefreshToken, User

COOKIE_NAME = "access_token"
REFRESH_COOKIE_NAME = "refresh_token"
CSRF_COOKIE_NAME = "csrf_token"
ALGORITHM = "HS256"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def hash_password(plain: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a plaintext password against its bcrypt hash."""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def hash_token(token: str) -> str:
    """Return a SHA-256 hex digest so raw refresh tokens are never stored in DB."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(
    user_id: int,
    username: str,
    role: str,
    *,
    token_version: int = 0,
) -> str:
    """Create a short-lived signed access JWT with type='access', jti, and token_version."""
    settings = get_settings()
    now = _utcnow()
    ttl_minutes = getattr(settings, "jwt_access_expire_minutes", 15)
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "type": "access",
        "jti": uuid.uuid4().hex,
        "tv": int(token_version),
        "iat": now,
        "exp": now + timedelta(minutes=ttl_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=ALGORITHM)


def create_refresh_token(
    user_id: int,
    *,
    token_version: int = 0,
) -> tuple[str, str, datetime]:
    """Create a signed refresh JWT and return (raw_token, jti, expires_at)."""
    settings = get_settings()
    now = _utcnow()
    ttl_days = getattr(settings, "jwt_refresh_expire_days", 7)
    expires_at = now + timedelta(days=ttl_days)
    jti = uuid.uuid4().hex
    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "jti": jti,
        "tv": int(token_version),
        "iat": now,
        "exp": expires_at,
    }
    raw = jwt.encode(payload, settings.jwt_secret_key, algorithm=ALGORITHM)
    return raw, jti, expires_at


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def decode_token(token: str, *, expected_type: str | None = None) -> dict | None:
    """Decode and validate a JWT; optionally enforce token type ('access' | 'refresh')."""
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None
    if expected_type is not None and payload.get("type") != expected_type:
        return None
    return payload


def decode_access_token(token: str) -> dict | None:
    """Decode and validate an access JWT (rejects refresh tokens and invalid/expired tokens)."""
    return decode_token(token, expected_type="access")


def decode_refresh_token(token: str) -> dict | None:
    """Decode and validate a refresh JWT."""
    return decode_token(token, expected_type="refresh")


async def issue_token_pair(
    db: AsyncSession,
    user: User,
) -> tuple[str, str, int]:
    """Issue a fresh access + refresh token pair and persist the hashed refresh token."""
    settings = get_settings()
    ttl_seconds = int(getattr(settings, "jwt_access_expire_minutes", 15)) * 60
    tv = int(getattr(user, "token_version", 0) or 0)

    access_token = create_access_token(user.id, user.username, user.role, token_version=tv)
    refresh_token, jti, expires_at = create_refresh_token(user.id, token_version=tv)

    db.add(
        RefreshToken(
            user_id=user.id,
            jti=jti,
            token_hash=hash_token(refresh_token),
            expires_at=expires_at,
        )
    )
    await db.commit()
    return access_token, refresh_token, ttl_seconds


async def revoke_user_tokens(db: AsyncSession, user: User) -> None:
    """Immediately revoke all access and refresh JWTs for a user."""
    now = _utcnow()
    user.token_version = int(getattr(user, "token_version", 0) or 0) + 1
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    await db.commit()


async def rotate_refresh_token(
    db: AsyncSession,
    raw_refresh_token: str,
) -> tuple[User, str, str, int]:
    """Validate a refresh token, detect reuse, revoke it, and issue a rotated pair."""
    payload = decode_refresh_token(raw_refresh_token)
    if not payload or "sub" not in payload or "jti" not in payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token.",
        )

    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token subject.",
        )

    user_res = await db.execute(select(User).where(User.id == user_id))
    user = user_res.scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account not found.",
        )

    token_hash = hash_token(raw_refresh_token)
    tok_res = await db.execute(
        select(RefreshToken).where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.user_id == user.id,
        )
    )
    stored = tok_res.scalar_one_or_none()
    if stored is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token not recognized.",
        )

    if int(payload.get("tv", -1)) != int(getattr(user, "token_version", 0) or 0):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session has been revoked. Please log in again.",
        )

    # Reuse detection: if an already-rotated/revoked refresh token from the CURRENT
    # token_version is presented again, revoke ALL sessions immediately to contain theft.
    if stored.revoked_at is not None:
        await revoke_user_tokens(db, user)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token reuse detected. All sessions have been revoked.",
        )

    now = _utcnow()
    if _as_utc(stored.expires_at) <= now:
        stored.revoked_at = now
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has expired. Please log in again.",
        )

    settings = get_settings()
    ttl_seconds = int(getattr(settings, "jwt_access_expire_minutes", 15)) * 60
    tv = int(getattr(user, "token_version", 0) or 0)

    new_access = create_access_token(user.id, user.username, user.role, token_version=tv)
    new_refresh, new_jti, new_expires_at = create_refresh_token(user.id, token_version=tv)

    stored.revoked_at = now
    stored.replaced_by_jti = new_jti
    db.add(
        RefreshToken(
            user_id=user.id,
            jti=new_jti,
            token_hash=hash_token(new_refresh),
            expires_at=new_expires_at,
        )
    )
    await db.commit()
    return user, new_access, new_refresh, ttl_seconds


async def get_optional_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
    access_token: str | None = Cookie(default=None),
    authorization: str | None = Header(default=None),
) -> User | None:
    """Return the authenticated User from Bearer header or httponly cookie, or None."""
    token: str | None = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    elif access_token:
        token = access_token
    if not token:
        return None

    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        return None

    try:
        user_id = int(payload["sub"])
    except (TypeError, ValueError):
        return None

    res = await db.execute(select(User).where(User.id == user_id))
    user = res.scalar_one_or_none()
    if user is None:
        return None

    # Enforce token_version revocation (invalidates copied JWTs after logout / password change)
    expected_tv = int(getattr(user, "token_version", 0) or 0)
    if int(payload.get("tv", -1)) != expected_tv:
        return None

    return user


async def get_current_user(
    user: User | None = Depends(get_optional_user),
) -> User:
    """Require an authenticated user (401 otherwise)."""
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please log in.",
        )
    return user


async def require_tech(
    user: User = Depends(get_current_user),
) -> User:
    """Require role == 'tech' (403 otherwise)."""
    if user.role != "tech":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Technical team privileges required.",
        )
    return user


async def enforce_csrf(
    request: Request,
    access_token: str | None = Cookie(default=None),
    csrf_token: str | None = Cookie(default=None),
    x_csrf_token: str | None = Header(default=None),
) -> None:
    """
    Double-submit CSRF check for cookie-authenticated mutating requests.
    Skipped when authenticating via explicit Bearer header (non-cookie API clients).
    """
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return
    if not access_token:
        return
    if not csrf_token or not x_csrf_token or not secrets.compare_digest(csrf_token, x_csrf_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token.",
        )
