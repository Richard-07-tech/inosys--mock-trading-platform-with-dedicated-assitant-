"""
app/db/reset_demo.py – Reset the dev database and seed a clean, realistic demo set.

Usage:
    python -m app.db.reset_demo
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import delete

from app.db.database import get_engine, get_session_factory, init_db
from app.db.models import AnswerHistory, Ticket, User
from app.services.auth_service import hash_password


async def reset_and_seed_demo() -> None:
    await init_db()
    session_factory = get_session_factory()

    async with session_factory() as db:
        # Clear all existing test/dev rows
        await db.execute(delete(AnswerHistory))
        await db.execute(delete(Ticket))
        await db.execute(delete(User))
        await db.commit()

        # Seed 1 tech user and 2 realistic demo users
        tech = User(
            username="tech_support",
            password_hash=hash_password("TechDemo123!"),
            role="tech",
        )
        alice = User(
            username="alice_trader",
            password_hash=hash_password("AliceDemo123!"),
            role="user",
        )
        bob = User(
            username="bob_partner",
            password_hash=hash_password("BobDemo123!"),
            role="user",
        )
        db.add_all([tech, alice, bob])
        await db.commit()
        await db.refresh(tech)
        await db.refresh(alice)
        await db.refresh(bob)

        now = datetime.now(timezone.utc)
        demo_tickets = [
            Ticket(
                user_id=alice.id,
                query_text="My USDT withdrawal has been pending for over 4 hours.",
                reason="Withdrawal processing delay",
                team="Trading Support",
                status="open",
                user_seen=False,
                updated=False,
            ),
            Ticket(
                user_id=alice.id,
                query_text="The WebSocket market feed disconnects every 10 minutes on Chrome.",
                reason="WebSocket stability investigation",
                team="Technical/Platform",
                status="in_progress",
                user_seen=False,
                updated=False,
            ),
            Ticket(
                user_id=bob.id,
                query_text="Can we get institutional API rate limits and volume pricing for our desk?",
                reason="Enterprise partnership pricing inquiry",
                team="Business/Sales",
                status="answered",
                answer_text="Our institutional desk tier includes 1,200 req/min and custom maker rebates. Sales will email your onboarding packet today.",
                answered_by=tech.id,
                answered_at=now,
                user_seen=False,
                updated=False,
            ),
            Ticket(
                user_id=bob.id,
                query_text="Where can I submit updated AML compliance documents for EU MiCA?",
                reason="Regulatory compliance documentation",
                team="Compliance/Legal",
                status="open",
                user_seen=False,
                updated=False,
            ),
        ]
        db.add_all(demo_tickets)
        await db.commit()
        print(
            f"Reset complete. Seeded 3 users (tech_support, alice_trader, bob_partner) and {len(demo_tickets)} demo tickets."
        )

    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(reset_and_seed_demo())
