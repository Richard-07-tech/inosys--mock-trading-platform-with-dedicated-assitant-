from __future__ import annotations

import asyncio
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

# Ensure `backend/` is on sys.path even when invoked from repo root via `-c backend/alembic.ini`.
_BACKEND_DIR = str(Path(__file__).resolve().parents[1])
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

import app.db.models  # noqa: E402, F401 - populate Base.metadata with all ORM models
from app.config import get_settings  # noqa: E402
from app.db.database import Base  # noqa: E402

# Alembic Config object providing access to values in alembic.ini.
config = context.config

# Configure Python logging unless the caller opted out (e.g. programmatic app/test runs).
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _resolve_database_url() -> str:
    """Resolve DB URL without hard-coding a path.

    Priority:
    1. Explicit `sqlalchemy.url` set on Alembic Config (tests / programmatic callers)
    2. `DATABASE_URL` environment variable (allows standalone CLI / CI runs without full app secrets)
    3. `get_settings().database_url` (standard app configuration)
    """
    configured = (config.get_main_option("sqlalchemy.url") or "").strip()
    if configured:
        return configured
    env_url = (os.environ.get("DATABASE_URL") or "").strip()
    if env_url:
        return env_url
    return get_settings().database_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = _resolve_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create an AsyncEngine and run migrations inside a synchronous run_sync callback."""
    section = dict(config.get_section(config.config_ini_section, {}))
    section["sqlalchemy.url"] = _resolve_database_url()
    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    If a caller already opened a connection and passed it via `config.attributes["connection"]`
    (e.g., inside an active asyncio event loop), reuse it directly instead of calling asyncio.run().
    """
    existing_conn = config.attributes.get("connection")
    if existing_conn is not None:
        do_run_migrations(existing_conn)
        return

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
