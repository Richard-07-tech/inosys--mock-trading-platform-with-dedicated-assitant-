"""Tests for Alembic migrations: fresh DB, legacy DB stamping, schema parity, and fail-fast verify."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import inspect

import app.db.models  # noqa: F401
from app.db.database import Base
from app.db.migrate import BASELINE_REVISION, migrate_database, verify_db_migrated

_BACKEND_DIR = Path(__file__).resolve().parents[1]


def _sqlite_url(path: Path) -> str:
    return f"sqlite+aiosqlite:///{path.as_posix()}"


@pytest.mark.asyncio
async def test_fresh_db_upgrade_head_matches_models(tmp_path: Path):
    """(a) Fresh DB -> upgrade head creates all tables and columns matching Base.metadata."""
    db_file = tmp_path / "fresh.db"
    url = _sqlite_url(db_file)

    action = await migrate_database(url)
    assert action == "created"
    assert db_file.exists()

    # Verify alembic_version and every table/column matches Base.metadata
    conn = sqlite3.connect(db_file)
    try:
        ver = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version").fetchall()]
        assert ver == [BASELINE_REVISION]

        actual_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        expected_tables = set(Base.metadata.tables.keys())
        assert expected_tables.issubset(actual_tables)

        for tbl_name, tbl in Base.metadata.tables.items():
            actual_cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl_name}")').fetchall()}
            expected_cols = {col.name for col in tbl.columns}
            assert actual_cols == expected_cols, f"Column mismatch on {tbl_name}: {actual_cols} vs {expected_cols}"
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_legacy_db_is_stamped_and_preserves_data(tmp_path: Path):
    """(b) Pre-Alembic DB with existing tables & rows -> stamped at 0001 and upgraded with data intact."""
    db_file = tmp_path / "legacy.db"
    url = _sqlite_url(db_file)

    # Create a legacy-style database using raw Base.metadata.create_all (no alembic_version table)
    from sqlalchemy import create_engine

    sync_engine = create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        Base.metadata.create_all(sync_engine)
        assert "alembic_version" not in set(inspect(sync_engine).get_table_names())
    finally:
        sync_engine.dispose()

    # Seed realistic rows across users, tickets, and message_feedback
    conn = sqlite3.connect(db_file)
    try:
        conn.execute(
            "INSERT INTO users (id, username, password_hash, role, token_version, created_at) "
            "VALUES (1, 'legacy_trader', 'hashed_pw', 'user', 2, '2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO tickets (id, user_id, query_text, reason, team, status, created_at, user_seen, updated) "
            "VALUES (10, 1, 'Withdrawal stuck', 'Urgent', 'Trading Support', 'open', '2026-01-02T00:00:00+00:00', 0, 1)"
        )
        conn.execute(
            "INSERT INTO message_feedback (id, user_id, session_id, message_index, rating, created_at) "
            "VALUES (5, 1, 'sess-legacy', 0, 'up', '2026-01-02T00:00:00+00:00')"
        )
        conn.commit()
    finally:
        conn.close()

    # First run stamps at 0001_initial_schema and upgrades to head
    action1 = await migrate_database(url)
    assert action1 == "stamped_and_upgraded"

    # Second run is idempotent
    action2 = await migrate_database(url)
    assert action2 == "upgraded"

    # Verify version and that every seeded row survived untouched
    conn = sqlite3.connect(db_file)
    try:
        ver = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version").fetchall()]
        assert ver == [BASELINE_REVISION]
        user = conn.execute("SELECT username, token_version FROM users WHERE id=1").fetchone()
        assert user == ("legacy_trader", 2)
        ticket = conn.execute("SELECT query_text, team, updated FROM tickets WHERE id=10").fetchone()
        assert ticket == ("Withdrawal stuck", "Trading Support", 1)
        fb = conn.execute("SELECT session_id, rating FROM message_feedback WHERE id=5").fetchone()
        assert fb == ("sess-legacy", "up")
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_alembic_check_reports_no_pending_diffs(tmp_path: Path):
    """(c) `alembic check` exits 0 with zero autogenerate drift after upgrade head."""
    db_file = tmp_path / "check.db"
    url = _sqlite_url(db_file)

    await migrate_database(url)

    env = dict(os.environ)
    env["DATABASE_URL"] = url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "check"],
        cwd=str(_BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"alembic check failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


@pytest.mark.asyncio
async def test_verify_db_migrated_fails_loudly_on_unmigrated_db(tmp_path: Path):
    """Read-only worker startup check fails loudly if alembic_version is missing."""
    db_file = tmp_path / "unmigrated.db"
    url = _sqlite_url(db_file)

    with pytest.raises(RuntimeError, match="alembic_version"):
        await verify_db_migrated(url)

    await migrate_database(url)
    await verify_db_migrated(url)
