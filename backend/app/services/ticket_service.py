"""
app/services/ticket_service.py – Ticket CRUD, PII redaction, audit history, and webhooks.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Sequence

import httpx
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.db.models import AnswerHistory, Ticket, User
from app.utils.logger import get_logger
from app.utils.security import SlidingWindowRateLimiter, redact_pii, validate_llm_input

logger = get_logger(__name__)

VALID_TICKET_STATUSES = {"open", "in_progress", "answered"}
VALID_TICKET_TEAMS = (
    "Technical/Platform",
    "Trading Support",
    "Business/Sales",
    "Compliance/Legal",
)
_TEAM_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Compliance/Legal",
        (
            "kyc",
            "aml",
            "regulation",
            "regulatory",
            "legal",
            "compliance",
            "jurisdiction",
            "audit",
        ),
    ),
    (
        "Trading Support",
        (
            "order history",
            "deposit",
            "withdraw",
            "withdrawal",
            "balance",
            "fill",
            "slippage",
            "margin",
            "liquidation",
            "usdt",
        ),
    ),
    (
        "Business/Sales",
        (
            "pricing",
            "plan",
            "partner",
            "partnership",
            "onboard",
            "enterprise",
            "contract",
            "quote",
            "sales",
            "billing",
            "tier",
            "hedge fund",
        ),
    ),
    (
        "Technical/Platform",
        (
            "bug",
            "error",
            "login",
            "api error",
            "crash",
            "404",
            "500",
            "down",
            "broken",
            "websocket",
            "timeout",
        ),
    ),
]


def classify_ticket_team(query_text: str, reason: str = "") -> str:
    """Route a ticket to one of the four operational teams based on query and reason."""
    haystack = f"{query_text} {reason}".lower()
    default_team = getattr(get_settings(), "ticket_default_team", "Trading Support")
    best_team = default_team
    best_score = 0
    for team, keywords in _TEAM_RULES:
        score = sum(1 for kw in keywords if kw in haystack)
        if score > best_score:
            best_score = score
            best_team = team
    return best_team


ticket_rate_limiter = SlidingWindowRateLimiter(window_seconds=60)
_TICKET_ID_RE = re.compile(r"\bticket\s*#?\s*(\d+)\b", re.IGNORECASE)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _send_tech_webhook(ticket: Ticket) -> None:
    """Send optional Slack/Discord webhook alert when a new ticket is created."""
    url = get_settings().tech_webhook_url.strip()
    if not url:
        return
    payload = {
        "text": (f"New Escalation Ticket #{ticket.id} | Reason: {ticket.reason}\nQuery: {ticket.query_text[:300]}")
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(url, json=payload)
    except Exception as exc:
        logger.warning("Tech webhook alert failed for ticket #%d: %s", ticket.id, exc)


async def create_ticket(
    db: AsyncSession,
    *,
    user_id: int,
    raw_query: str,
    reason: str,
    original_transcript: str | None = None,
    team: str | None = None,
) -> Ticket:
    """Validate, redact PII, HTML-escape, rate-limit, route, and persist a new ticket."""
    settings = get_settings()

    if not ticket_rate_limiter.allow(f"user:{user_id}", settings.ticket_rate_limit_rpm):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Ticket creation rate limit exceeded. Please wait a minute.",
        )

    try:
        validated_query = validate_llm_input(raw_query, settings.max_llm_input_chars)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    safe_query = redact_pii(validated_query)
    safe_reason = redact_pii((reason or "Escalated to technical team").strip())[:500]
    resolved_team = team if team in VALID_TICKET_TEAMS else classify_ticket_team(validated_query, reason)
    transcript_hash = hashlib.sha256(original_transcript.encode("utf-8")).hexdigest() if original_transcript else None

    ticket = Ticket(
        user_id=user_id,
        query_text=safe_query,
        original_transcript_hash=transcript_hash,
        reason=safe_reason,
        team=resolved_team,
        status="open",
        user_seen=False,
        updated=False,
    )
    db.add(ticket)
    await db.commit()
    await db.refresh(ticket)
    logger.info("Created escalation ticket #%d for user_id=%d", ticket.id, user_id)

    await _send_tech_webhook(ticket)

    if (
        getattr(settings, "external_query_api_enabled", False)
        and getattr(settings, "external_query_api_url", "").strip()
    ):
        try:
            from app.integrations.external_query_forwarder import (
                CustomerInfo,
                ExternalQueryPayload,
                QueryDetails,
                get_external_query_dispatcher,
            )

            user_res = await db.execute(select(User).where(User.id == user_id))
            owner = user_res.scalar_one_or_none()
            ext_payload = ExternalQueryPayload(
                event="ticket.created",
                idempotency_key=f"ticket-{ticket.id}",
                source="ticket_escalation",
                ticket_id=ticket.id,
                customer=CustomerInfo(
                    user_id=user_id,
                    username=owner.username if owner else None,
                ),
                query=QueryDetails(
                    query_text=ticket.query_text,
                    reason=ticket.reason,
                    team=ticket.team,
                ),
            )
            get_external_query_dispatcher().dispatch_background(ext_payload)
        except Exception as exc:
            logger.warning("External query forward schedule failed for ticket #%d: %s", ticket.id, exc)

    return ticket


async def list_user_tickets(db: AsyncSession, user_id: int) -> Sequence[Ticket]:
    res = await db.execute(
        select(Ticket).where(Ticket.user_id == user_id).order_by(Ticket.created_at.desc(), Ticket.id.desc())
    )
    return res.scalars().all()


async def count_unseen_answered(db: AsyncSession, user_id: int) -> int:
    res = await db.execute(
        select(func.count(Ticket.id)).where(
            Ticket.user_id == user_id,
            Ticket.status == "answered",
            Ticket.user_seen.is_(False),
        )
    )
    return int(res.scalar_one() or 0)


async def get_ticket_for_user(db: AsyncSession, ticket_id: int, current_user: User) -> Ticket:
    """Fetch a ticket, enforcing owner-or-tech authorization and marking user_seen."""
    res = await db.execute(select(Ticket).where(Ticket.id == ticket_id))
    ticket = res.scalar_one_or_none()
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ticket #{ticket_id} not found.")

    if ticket.user_id != current_user.id and current_user.role != "tech":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view this ticket.",
        )

    if ticket.user_id == current_user.id and ticket.status == "answered" and not ticket.user_seen:
        ticket.user_seen = True
        await db.commit()
        await db.refresh(ticket)

    return ticket


async def list_admin_tickets(
    db: AsyncSession,
    status_filter: str | None = None,
    team_filter: str | None = None,
) -> Sequence[Ticket]:
    stmt = select(Ticket).options(selectinload(Ticket.user)).order_by(Ticket.created_at.desc(), Ticket.id.desc())
    if status_filter:
        if status_filter not in VALID_TICKET_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid status '{status_filter}'. Allowed: {sorted(VALID_TICKET_STATUSES)}",
            )
        stmt = stmt.where(Ticket.status == status_filter)
    if team_filter:
        if team_filter not in VALID_TICKET_TEAMS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid team '{team_filter}'. Allowed: {list(VALID_TICKET_TEAMS)}",
            )
        stmt = stmt.where(Ticket.team == team_filter)
    res = await db.execute(stmt)
    return res.scalars().all()


async def get_admin_ticket(db: AsyncSession, ticket_id: int) -> Ticket:
    """Fetch any ticket by ID for tech console detail view."""
    res = await db.execute(select(Ticket).options(selectinload(Ticket.user)).where(Ticket.id == ticket_id))
    ticket = res.scalar_one_or_none()
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ticket #{ticket_id} not found.",
        )
    return ticket


async def update_ticket_answer(
    db: AsyncSession,
    *,
    ticket_id: int,
    tech_user_id: int,
    answer_text: str | None = None,
    new_status: str | None = None,
) -> Ticket:
    """Update a ticket's answer and/or status, log audit history, and re-notify user."""
    settings = get_settings()
    res = await db.execute(select(Ticket).where(Ticket.id == ticket_id))
    ticket = res.scalar_one_or_none()
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ticket #{ticket_id} not found.")

    target_status = new_status or ticket.status
    if target_status not in VALID_TICKET_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid status '{target_status}'. Allowed: {sorted(VALID_TICKET_STATUSES)}",
        )

    old_answer = ticket.answer_text
    old_status = ticket.status

    cleaned_answer = old_answer or ""
    if answer_text is not None:
        try:
            cleaned_answer = redact_pii(validate_llm_input(answer_text, settings.max_llm_input_chars))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

        if old_answer is not None:
            ticket.updated = True
        ticket.answer_text = cleaned_answer
        ticket.answered_by = tech_user_id
        ticket.answered_at = _utcnow()
        # Re-notify user whenever an answer is added or edited
        ticket.user_seen = False
        if new_status is None:
            target_status = "answered"

    ticket.status = target_status

    history_entry = AnswerHistory(
        ticket_id=ticket.id,
        edited_by=tech_user_id,
        old_answer=old_answer,
        new_answer=cleaned_answer,
        old_status=old_status,
        new_status=target_status,
    )
    db.add(history_entry)
    await db.commit()
    await db.refresh(ticket)
    logger.info(
        "Ticket #%d updated by tech user_id=%d (status=%s)",
        ticket.id,
        tech_user_id,
        ticket.status,
    )
    return ticket


async def get_ticket_history(db: AsyncSession, ticket_id: int) -> Sequence[AnswerHistory]:
    res = await db.execute(
        select(AnswerHistory)
        .options(selectinload(AnswerHistory.editor))
        .where(AnswerHistory.ticket_id == ticket_id)
        .order_by(AnswerHistory.changed_at.desc(), AnswerHistory.id.desc())
    )
    return res.scalars().all()


async def find_user_ticket_context(db: AsyncSession, user_id: int, query_text: str) -> str | None:
    """
    If the user asks about a previous ticket (e.g. 'ticket 5' or 'my ticket'),
    fetch only their own ticket(s) to inject as context for the assistant.
    """
    lowered = query_text.lower()
    match = _TICKET_ID_RE.search(query_text)
    if match:
        tid = int(match.group(1))
        res = await db.execute(select(Ticket).where(Ticket.id == tid, Ticket.user_id == user_id))
        t = res.scalar_one_or_none()
        if t is None:
            return f"User asked about ticket #{tid}, but no ticket #{tid} belongs to this user."
        ans = t.answer_text or "No answer from the technical team yet."
        return (
            f"Stored info for user's ticket #{t.id}: status={t.status}, question='{t.query_text}', tech_answer='{ans}'."
        )

    if "ticket" in lowered or "my query" in lowered or "my queries" in lowered:
        res = await db.execute(
            select(Ticket).where(Ticket.user_id == user_id).order_by(Ticket.created_at.desc()).limit(3)
        )
        tickets = res.scalars().all()
        if not tickets:
            return "User has no previous support tickets."
        parts = [
            f"Ticket #{t.id} (status={t.status}): question='{t.query_text}', answer='{t.answer_text or 'Pending'}'"
            for t in tickets
        ]
        return "User's recent tickets: " + " | ".join(parts)

    return None


async def delete_user_ticket(
    db: AsyncSession,
    ticket_id: int,
    user: User,
) -> None:
    """Allow a user to delete their own query (or a tech/admin to delete any query)."""
    stmt = select(Ticket).where(Ticket.id == ticket_id)
    if user.role != "tech":
        stmt = stmt.where(Ticket.user_id == user.id)
    res = await db.execute(stmt)
    ticket = res.scalar_one_or_none()
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ticket #{ticket_id} not found.",
        )
    await db.delete(ticket)
    await db.commit()
    logger.info("Deleted ticket #%d by user_id=%d (role=%s)", ticket_id, user.id, user.role)


async def delete_admin_ticket(
    db: AsyncSession,
    ticket_id: int,
    tech_user: User,
) -> None:
    """Allow a tech/admin user to delete any ticket."""
    res = await db.execute(select(Ticket).where(Ticket.id == ticket_id))
    ticket = res.scalar_one_or_none()
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ticket #{ticket_id} not found.",
        )
    await db.delete(ticket)
    await db.commit()
    logger.info("Admin deleted ticket #%d by tech_user_id=%d", ticket_id, tech_user.id)
