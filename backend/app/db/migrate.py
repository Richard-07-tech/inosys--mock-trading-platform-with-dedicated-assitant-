"""
app/db/migrate.py – Alembic migration runner & legacy-DB stamper.

Supports both programmatic invocation and CLI execution:
    python -m app.db.migrate

Behavior:
  - Fresh DB (no core tables, no alembic_version): runs `alembic upgrade head`.
  - Legacy pre-Alembic DB (core tables exist, no alembic_version): stamps at
    `0001_initial_schema` and then runs `alembic upgrade head`.
  - Alembic-managed DB (alembic_version exists): runs `alembic upgrade head`.

Multi-process safety:
  - Acquires an exclusive OS advisory file lock beside SQLite database files
    so concurrent app/worker startups serialize instead of racing on DDL.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from pathlib import Path
from typing import Iterator

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, pool
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

logger = logging.getLogger(__name__)

BASELINE_REVISION = "0001_initial_schema"
CORE_TABLES = frozenset({"users", "tickets", "answer_history", "message_feedback", "refresh_tokens"})
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = _BACKEND_DIR / "alembic.ini"


def _resolve_url(database_url: str | None = None) -> str:
    if database_url:
        return database_url
    env_url = (os.environ.get("DATABASE_URL") or "").strip()
    if env_url:
        return env_url
    from app.config import get_settings

    return get_settings().database_url


def _sqlite_lock_path(database_url: str) -> Path | None:
    """Return a lock file path for file-backed SQLite URLs, or None for :memory: / non-SQLite."""
    parsed = make_url(database_url)
    if not parsed.drivername.startswith("sqlite"):
        return None
    db_path = parsed.database
    if not db_path or db_path == ":memory:" or db_path.startswith("file::memory:"):
        return None
    path = Path(db_path)
    if not path.is_absolute():
        path = Path.cwd() / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.with_name(f"{path.name}.migrate.lock")


@contextlib.contextmanager
def _migration_lock(database_url: str, timeout_seconds: float = 60.0) -> Iterator[None]:
    """Serialize concurrent migration runs on file-backed SQLite databases."""
    lock_path = _sqlite_lock_path(database_url)
    if lock_path is None:
        yield
        return

    fh = open(lock_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for DB migration lock: {lock_path}") from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    logger.warning("Failed to release Windows migration lock on %s", lock_path)
        else:
            import fcntl

            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for DB migration lock: {lock_path}") from None
                    time.sleep(0.1)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def _build_alembic_config(database_url: str, connection: Connection) -> Config:
    cfg = Config(str(_ALEMBIC_INI))
    # Escape '%' for Python's ConfigParser interpolation (e.g. Windows drive 'C%3A' or URL-encoded passwords)
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    cfg.attributes["connection"] = connection
    cfg.attributes["configure_logger"] = False
    return cfg


def _run_migration_sync(connection: Connection, database_url: str) -> str:
    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())
    has_alembic = "alembic_version" in existing_tables
    has_core = bool(existing_tables & CORE_TABLES)

    cfg = _build_alembic_config(database_url, connection)

    if has_alembic:
        command.upgrade(cfg, "head")
        logger.info("Alembic upgrade head complete (existing versioned database).")
        return "upgraded"

    if has_core:
        logger.info(
            "Detected pre-Alembic database with tables %s; stamping at %s then upgrading to head.",
            sorted(existing_tables & CORE_TABLES),
            BASELINE_REVISION,
        )
        command.stamp(cfg, BASELINE_REVISION)
        command.upgrade(cfg, "head")
        return "stamped_and_upgraded"

    logger.info("Detected fresh database; running Alembic upgrade head.")
    command.upgrade(cfg, "head")
    return "created"


async def migrate_database(
    database_url: str | None = None,
    *,
    engine: AsyncEngine | None = None,
) -> str:
    """Safely bring the target database to Alembic `head` (stamping legacy DBs if needed)."""
    url = _resolve_url(
        database_url or (engine.url.render_as_string(hide_password=False) if engine is not None else None)
    )
    owns_engine = engine is None
    with _migration_lock(url):
        target_engine = engine or create_async_engine(url, echo=False, poolclass=pool.NullPool)
        try:
            async with target_engine.connect() as conn:
                action = await conn.run_sync(_run_migration_sync, url)
                await conn.commit()
            return action
        finally:
            if owns_engine:
                await target_engine.dispose()


async def verify_db_migrated(
    database_url: str | None = None,
    *,
    engine: AsyncEngine | None = None,
) -> None:
    """Read-only check that `alembic_version` exists (used when startup migrations are skipped)."""
    url = _resolve_url(database_url or (str(engine.url) if engine is not None else None))
    owns_engine = engine is None
    target_engine = engine or create_async_engine(url, echo=False, poolclass=pool.NullPool)
    try:
        async with target_engine.connect() as conn:

            def _check(sync_conn: Connection) -> set[str]:
                return set(inspect(sync_conn).get_table_names())

            tables = await conn.run_sync(_check)
            if "alembic_version" not in tables:
                raise RuntimeError(
                    "Database has not been migrated (missing alembic_version table). "
                    "Run `python -m app.db.migrate` or `alembic upgrade head` before starting the app."
                )
    finally:
        if owns_engine:
            await target_engine.dispose()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")
    action = asyncio.run(migrate_database())
    logger.info("Database migration finished: action=%s", action)
    return 0


if __name__ == "__main__":
    sys.exit(main())
