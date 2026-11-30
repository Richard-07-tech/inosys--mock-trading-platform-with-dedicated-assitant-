"""
app/api/auth_routes.py – Registration, login, logout, and current-user endpoints.
Uses httponly JWT cookie + double-submit CSRF cookie.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import get_db
from app.db.models import User
from app.services.auth_service import (
    COOKIE_NAME,
    CSRF_COOKIE_NAME,
    create_access_token,
    enforce_csrf,
    generate_csrf_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.utils.security import enforce_rate_limit

router = APIRouter(prefix="/api/auth", tags=["Auth"])


class AuthPayload(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(..., min_length=6, max_length=128)


class UserOut(BaseModel):
    id: int
    username: str
    role: str


def _set_auth_cookies(response: Response, user: User) -> str:
    settings = get_settings()
    token = create_access_token(user.id, user.username, user.role)
    csrf = generate_csrf_token()
    max_age = settings.jwt_expire_minutes * 60
    is_secure = bool(
        getattr(settings, "cookie_secure", False)
        or str(getattr(settings, "app_env", "development")).lower() == "production"
    )

    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_secure,
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf,
        httponly=False,  # readable by frontend JS to send X-CSRF-Token header
        samesite="lax",
        secure=is_secure,
        max_age=max_age,
        path="/",
    )
    return csrf


@router.post("/register", response_model=UserOut, dependencies=[Depends(enforce_rate_limit)])
async def register(
    body: AuthPayload,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> UserOut:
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
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)

    _set_auth_cookies(response, user)
    return UserOut(id=user.id, username=user.username, role=user.role)


@router.post("/login", response_model=UserOut, dependencies=[Depends(enforce_rate_limit)])
async def login(
    body: AuthPayload,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    res = await db.execute(select(User).where(User.username == body.username))
    user = res.scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )

    _set_auth_cookies(response, user)
    return UserOut(id=user.id, username=user.username, role=user.role)


@router.post("/logout", dependencies=[Depends(enforce_csrf)])
async def logout(response: Response) -> dict[str, str]:
    response.delete_cookie(COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return {"status": "logged_out"}


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut(id=user.id, username=user.username, role=user.role)
