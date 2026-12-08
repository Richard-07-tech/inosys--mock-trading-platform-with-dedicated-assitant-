"""
app/db/database.py – Async SQLAlchemy engine, session factory, and init_db().
"""
from __future__ import annotations

from typing import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_configured_url: str | None = None


def get_engine() -> AsyncEngine:
    global _engine, _session_factory, _configured_url
    url = get_settings().database_url
    if _engine is None or _configured_url != url:
        _engine = create_async_engine(url, echo=False, future=True)
        _session_factory = async_sessionmaker(
            _engine, class_=AsyncSession, expire_on_commit=False
        )
        _configured_url = url
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


async def init_db() -> None:
    """Create all tables if they do not exist yet and apply additive column migrations."""
    # Ensure models are imported so Base.metadata is populated
    import app.db.models  # noqa: F401
    from sqlalchemy import text

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        res = await conn.execute(text("PRAGMA table_info(tickets)"))
        cols = {row[1] for row in res.fetchall()}
        default_team = getattr(get_settings(), "ticket_default_team", "Trading Support")
        if "team" not in cols:
            default_team = default_team.replace("'", "''")
            await conn.execute(
                text(
                    "ALTER TABLE tickets ADD COLUMN team VARCHAR(64) "
                    f"NOT NULL DEFAULT '{default_team}'"
                )
            )
        else:
            await conn.execute(
                text("UPDATE tickets SET team = :team WHERE team IS NULL"),
                {"team": default_team},
            )
        if "updated" not in cols:
            await conn.execute(
                text("ALTER TABLE tickets ADD COLUMN updated BOOLEAN NOT NULL DEFAULT 0")
            )
        else:
            await conn.execute(
                text("UPDATE tickets SET updated = 0 WHERE updated IS NULL")
            )

        user_res = await conn.execute(text("PRAGMA table_info(users)"))
        user_cols = {row[1] for row in user_res.fetchall()}
        if "token_version" not in user_cols:
            await conn.execute(
                text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0")
            )
        else:
            await conn.execute(
                text("UPDATE users SET token_version = 0 WHERE token_version IS NULL")
            )


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding an AsyncSession."""
    factory = get_session_factory()
    async with factory() as session:
        yield session
