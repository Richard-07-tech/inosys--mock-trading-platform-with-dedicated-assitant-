"""
app/db/database.py – Async SQLAlchemy engine, session factory, and init_db().
"""

from __future__ import annotations

import os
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
        _session_factory = async_sessionmaker(_engine, class_=AsyncSession, expire_on_commit=False)
        _configured_url = url
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


async def init_db() -> None:
    """Ensure the database schema is migrated via Alembic (no ad-hoc DDL/PRAGMA).

    When ``SKIP_STARTUP_MIGRATIONS=true`` (e.g. Docker entrypoint already ran
    ``python -m app.db.migrate`` before launching multi-worker Uvicorn), only a
    read-only check for ``alembic_version`` is performed so workers never race
    on schema changes.
    """
    import app.db.models  # noqa: F401 - ensure ORM metadata is registered
    from app.db.migrate import migrate_database, verify_db_migrated

    engine = get_engine()
    skip = os.environ.get("SKIP_STARTUP_MIGRATIONS", "").strip().lower() in ("1", "true", "yes")
    if skip:
        await verify_db_migrated(engine=engine)
    else:
        await migrate_database(engine=engine)


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding an AsyncSession."""
    factory = get_session_factory()
    async with factory() as session:
        yield session
