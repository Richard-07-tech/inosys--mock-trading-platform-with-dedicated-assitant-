"""Safely remove explicitly selected tickets from a non-production database."""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db.database import get_session_factory
from app.db.models import Ticket, User


async def remove_selected_tickets(
    *,
    username: str,
    ticket_ids: list[int],
    query_contains: str,
    apply: bool,
) -> list[int]:
    settings = get_settings()
    if settings.app_env.strip().lower() not in {"development", "test"}:
        raise RuntimeError("Ticket cleanup is allowed only in development or test environments.")
    if not username.strip() or not ticket_ids or not query_contains.strip():
        raise ValueError("A username, ticket ID, and matching query text are required.")

    async with get_session_factory()() as db:
        user = (
            await db.execute(select(User).where(User.username == username.strip()))
        ).scalar_one_or_none()
        if user is None:
            raise ValueError("The specified user does not exist.")

        tickets = (
            await db.execute(
                select(Ticket)
                .options(selectinload(Ticket.history))
                .where(Ticket.id.in_(ticket_ids))
            )
        ).scalars().all()
        by_id = {ticket.id: ticket for ticket in tickets}
        if set(by_id) != set(ticket_ids):
            raise ValueError("One or more selected ticket IDs do not exist.")
        expected_text = query_contains.casefold()
        for ticket in tickets:
            if ticket.user_id != user.id:
                raise ValueError("A selected ticket belongs to a different user.")
            if expected_text not in ticket.query_text.casefold():
                raise ValueError("A selected ticket does not match the required query text.")

        if apply:
            for ticket in tickets:
                await db.delete(ticket)
            await db.commit()
        return sorted(by_id)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Dry-run by default; remove only explicitly matched ticket IDs."
    )
    parser.add_argument("--username", required=True)
    parser.add_argument("--ticket-id", type=int, action="append", required=True)
    parser.add_argument("--query-contains", required=True)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Commit the removal. Without this flag, only validate and preview.",
    )
    args = parser.parse_args()
    ids = asyncio.run(
        remove_selected_tickets(
            username=args.username,
            ticket_ids=args.ticket_id,
            query_contains=args.query_contains,
            apply=args.apply,
        )
    )
    action = "Removed" if args.apply else "Validated (dry run)"
    print(f"{action} ticket IDs: {', '.join(map(str, ids))}")


if __name__ == "__main__":
    main()
