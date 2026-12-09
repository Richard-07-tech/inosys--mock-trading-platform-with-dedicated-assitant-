"""
app/db/seed_tech.py – Seed a tech account from env vars or CLI (no default password in code).

CLI usage:
    python -m app.db.seed_tech --username techlead --password "StrongPassword123!"
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select

from app.config import get_settings
from app.db.database import get_session_factory, init_db
from app.db.models import User
from app.services.auth_service import hash_password
from app.utils.logger import get_logger

logger = get_logger(__name__)


async def ensure_tech_user(username: str, password: str) -> User:
    """Create a tech user if not already present; never overwrites an existing user."""
    await init_db()
    factory = get_session_factory()
    async with factory() as db:
        res = await db.execute(select(User).where(User.username == username))
        existing = res.scalar_one_or_none()
        if existing is not None:
            if existing.role != "tech":
                existing.role = "tech"
                await db.commit()
                await db.refresh(existing)
                logger.info("Promoted existing user '%s' to tech role", username)
            return existing

        user = User(
            username=username,
            password_hash=hash_password(password),
            role="tech",
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        logger.info("Seeded tech account '%s'", username)
        return user


async def seed_tech_from_env() -> None:
    """Seed tech account on startup ONLY if both TECH_SEED_USERNAME and TECH_SEED_PASSWORD are set."""
    settings = get_settings()
    if settings.tech_seed_username.strip() and settings.tech_seed_password.strip():
        await ensure_tech_user(
            settings.tech_seed_username.strip(),
            settings.tech_seed_password.strip(),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed a technical team user account")
    parser.add_argument("--username", required=True, help="Tech username")
    parser.add_argument("--password", required=True, help="Tech password (min 8 chars)")
    args = parser.parse_args()
    if len(args.password) < 8:
        raise SystemExit("Password must be at least 8 characters.")
    asyncio.run(ensure_tech_user(args.username.strip(), args.password))
    print(f"Tech user '{args.username.strip()}' is ready.")


if __name__ == "__main__":
    main()
