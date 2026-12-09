"""
app/api/auth_routes.py – Registration, login, Bearer token issuance, rotating refresh
tokens, server-side logout revocation, password change, and current-user endpoints.

Supports both:
- Browser sessions: HttpOnly access_token (15m) + HttpOnly refresh_token (7d) + CSRF cookie
- API / Mobile / External clients: Authorization: Bearer <access_token> + JSON refresh_token
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Cookie, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import get_db
from app.db.models import User
from app.services.auth_service import (
    COOKIE_NAME,
    CSRF_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    enforce_csrf,
    generate_csrf_token,
    get_current_user,
    get_optional_user,
    hash_password,
    issue_token_pair,
    revoke_user_tokens,
    rotate_refresh_token,
    verify_password,
)
from app.utils.security import SlidingWindowRateLimiter, enforce_rate_limit

router = APIRouter(prefix="/api/auth", tags=["Auth"])

# Separate limiter for login attempts, keyed on (IP, username).
login_rate_limiter = SlidingWindowRateLimiter(window_seconds=60)
_LOGIN_RATE_LIMIT = 10  # attempts per (IP, username) per 60 s


class AuthPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(..., min_length=6, max_length=128)


class UserOut(BaseModel):
    id: int
    username: str
    role: str


class AuthTokenResponse(UserOut):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class RefreshPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str | None = Field(default=None, min_length=10, max_length=2048)


class ChangePasswordPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., min_length=6, max_length=128)
    new_password: str = Field(..., min_length=6, max_length=128)


def _is_secure_cookie() -> bool:
    settings = get_settings()
    return bool(
        getattr(settings, "cookie_secure", False)
        or str(getattr(settings, "app_env", "development")).lower() == "production"
    )


def _set_auth_cookies(
    response: Response,
    access_token: str,
    refresh_token: str,
) -> str:
    settings = get_settings()
    csrf = generate_csrf_token()
    access_max_age = int(getattr(settings, "jwt_access_expire_minutes", 15)) * 60
    refresh_max_age = int(getattr(settings, "jwt_refresh_expire_days", 7)) * 86400
    is_secure = _is_secure_cookie()

    response.set_cookie(
        key=COOKIE_NAME,
        value=access_token,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=access_max_age,
        path="/",
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=refresh_max_age,
        path="/api/auth",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf,
        httponly=False,  # readable by frontend JS to send X-CSRF-Token header
        samesite="lax",
        secure=is_secure,
        max_age=refresh_max_age,
        path="/",
    )
    return csrf


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/api/auth")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")


async def _authenticate_credentials(
    request: Request,
    body: AuthPayload,
    db: AsyncSession,
) -> User:
    client_ip = request.client.host if request.client else "unknown"
    login_key = f"login:{client_ip}:{body.username.lower()}"

    await enforce_rate_limit(request)

    if not login_rate_limiter.allow(login_key, _LOGIN_RATE_LIMIT):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Please wait a moment before trying again.",
        )

    res = await db.execute(select(User).where(User.username == body.username))
    user = res.scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )
    return user


@router.post("/register", response_model=AuthTokenResponse, dependencies=[Depends(enforce_rate_limit)])
async def register(
    body: AuthPayload,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthTokenResponse:
    existing = await db.execute(select(User).where(User.username == body.username))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already taken.",
        )

    user = User(
        username=body.username,
        password_hash=hash_password(body.password),
        role="user",
        token_version=0,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    access_token, refresh_token, expires_in = await issue_token_pair(db, user)
    _set_auth_cookies(response, access_token, refresh_token)
    return AuthTokenResponse(
        id=user.id,
        username=user.username,
        role=user.role,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    request: Request,
    body: AuthPayload,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> AuthTokenResponse:
    user = await _authenticate_credentials(request, body, db)
    access_token, refresh_token, expires_in = await issue_token_pair(db, user)
    _set_auth_cookies(response, access_token, refresh_token)
    return AuthTokenResponse(
        id=user.id,
        username=user.username,
        role=user.role,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


@router.post("/token", response_model=AuthTokenResponse)
async def issue_bearer_token(
    request: Request,
    body: AuthPayload,
    db: AsyncSession = Depends(get_db),
) -> AuthTokenResponse:
    """Explicit Bearer-token endpoint for API, mobile, and external clients (no cookies set)."""
    user = await _authenticate_credentials(request, body, db)
    access_token, refresh_token, expires_in = await issue_token_pair(db, user)
    return AuthTokenResponse(
        id=user.id,
        username=user.username,
        role=user.role,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


@router.post("/refresh", response_model=AuthTokenResponse, dependencies=[Depends(enforce_rate_limit)])
async def refresh_tokens(
    response: Response,
    body: RefreshPayload | None = Body(default=None),
    refresh_cookie: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> AuthTokenResponse:
    """Rotate a refresh token (from JSON body, Bearer header, or HttpOnly cookie)."""
    raw_refresh: str | None = None
    used_cookie = False
    if body and body.refresh_token:
        raw_refresh = body.refresh_token.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        raw_refresh = authorization[7:].strip()
    elif refresh_cookie:
        raw_refresh = refresh_cookie
        used_cookie = True

    if not raw_refresh:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token required.",
        )

    try:
        user, new_access, new_refresh, expires_in = await rotate_refresh_token(db, raw_refresh)
    except HTTPException:
        if used_cookie:
            _clear_auth_cookies(response)
        raise

    if used_cookie:
        _set_auth_cookies(response, new_access, new_refresh)

    return AuthTokenResponse(
        id=user.id,
        username=user.username,
        role=user.role,
        access_token=new_access,
        refresh_token=new_refresh,
        expires_in=expires_in,
    )


@router.post("/logout", dependencies=[Depends(enforce_csrf)])
async def logout(
    response: Response,
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Revoke all active JWTs and refresh tokens for the user and clear browser cookies."""
    if user is not None:
        await revoke_user_tokens(db, user)
    _clear_auth_cookies(response)
    return {"status": "logged_out"}


@router.post("/change-password", response_model=AuthTokenResponse, dependencies=[Depends(enforce_csrf)])
async def change_password(
    body: ChangePasswordPayload,
    response: Response,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuthTokenResponse:
    """Update password, revoke all previous sessions, and issue a fresh token pair."""
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )
    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from current password.",
        )

    user.password_hash = hash_password(body.new_password)
    await revoke_user_tokens(db, user)
    access_token, refresh_token, expires_in = await issue_token_pair(db, user)

    auth_header = request.headers.get("authorization", "")
    if not auth_header.lower().startswith("bearer "):
        _set_auth_cookies(response, access_token, refresh_token)

    return AuthTokenResponse(
        id=user.id,
        username=user.username,
        role=user.role,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut(id=user.id, username=user.username, role=user.role)
