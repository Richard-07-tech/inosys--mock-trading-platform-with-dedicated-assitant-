"""
app/api/ticket_routes.py – User ticket endpoints and tech-only admin endpoints.
"""

from __future__ import annotations

from datetime import datetime
from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Optional
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import get_db
from app.db.models import Ticket, User
from app.services.auth_service import enforce_csrf, get_current_user, require_tech
from app.services.ticket_service import (
    count_unseen_answered,
    create_ticket,
    delete_admin_ticket,
    delete_user_ticket,
    get_admin_ticket,
    get_ticket_for_user,
    get_ticket_history,
    list_admin_tickets,
    list_user_tickets,
    update_ticket_answer,
)
from app.utils.security import enforce_rate_limit

router = APIRouter(prefix="/api", tags=["Tickets"])


class CreateTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_text: str = Field(..., min_length=1, max_length=4000)
    reason: str = Field(default="Escalated to technical team", max_length=500)
    team: Optional[Literal["Technical/Platform", "Trading Support", "Business/Sales", "Compliance/Legal"]] = None


class TicketOut(BaseModel):
    id: int
    user_id: int
    username: Optional[str] = None
    query_text: str
    reason: str
    team: str = "Trading Support"
    status: str
    answer_text: Optional[str] = None
    answered_by: Optional[int] = None
    created_at: datetime
    answered_at: Optional[datetime] = None
    user_seen: bool
    updated: bool = False


class MyTicketsResponse(BaseModel):
    unread_count: int
    tickets: list[TicketOut]


class AdminUpdateTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer_text: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    status: Optional[Literal["open", "in_progress", "answered"]] = None


class AnswerHistoryOut(BaseModel):
    id: int
    ticket_id: int
    edited_by: int
    editor_username: Optional[str] = None
    old_answer: Optional[str] = None
    new_answer: str
    old_status: Optional[str] = None
    new_status: str
    changed_at: datetime


def _to_ticket_out(t: Ticket, username: str | None = None) -> TicketOut:
    return TicketOut(
        id=t.id,
        user_id=t.user_id,
        username=username,
        query_text=t.query_text,
        reason=t.reason,
        team=t.team or getattr(get_settings(), "ticket_default_team", "Trading Support"),
        status=t.status,
        answer_text=t.answer_text,
        answered_by=t.answered_by,
        created_at=t.created_at,
        answered_at=t.answered_at,
        user_seen=t.user_seen,
        updated=bool(t.updated),
    )


# ── User endpoints ────────────────────────────────────────────────────────────


@router.post(
    "/tickets",
    response_model=TicketOut,
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def create_ticket_endpoint(
    body: CreateTicketRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TicketOut:
    ticket = await create_ticket(
        db,
        user_id=user.id,
        raw_query=body.query_text,
        reason=body.reason,
        team=body.team,
    )
    return _to_ticket_out(ticket, username=user.username)


@router.get(
    "/tickets/mine",
    response_model=MyTicketsResponse,
    dependencies=[Depends(enforce_rate_limit)],
)
async def get_my_tickets(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MyTicketsResponse:
    tickets = await list_user_tickets(db, user.id)
    unread = await count_unseen_answered(db, user.id)
    return MyTicketsResponse(
        unread_count=unread,
        tickets=[_to_ticket_out(t, username=user.username) for t in tickets],
    )


@router.get(
    "/tickets/{ticket_id}",
    response_model=TicketOut,
    dependencies=[Depends(enforce_rate_limit)],
)
async def get_single_ticket(
    ticket_id: int = Path(..., ge=1, le=2_147_483_647),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TicketOut:
    ticket = await get_ticket_for_user(db, ticket_id, user)
    return _to_ticket_out(ticket)


@router.delete(
    "/tickets/{ticket_id}",
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def delete_single_ticket(
    ticket_id: int = Path(..., ge=1, le=2_147_483_647),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await delete_user_ticket(db, ticket_id, user)
    return {"deleted": True, "ticket_id": ticket_id}


# ── Tech-only admin endpoints ─────────────────────────────────────────────────


@router.get(
    "/admin/tickets",
    response_model=list[TicketOut],
    dependencies=[Depends(enforce_rate_limit)],
)
async def admin_list_tickets(
    status: Optional[str] = Query(default=None, description="open | in_progress | answered"),
    team: Optional[str] = Query(
        default=None, description="Technical/Platform | Trading Support | Business/Sales | Compliance/Legal"
    ),
    _tech: User = Depends(require_tech),
    db: AsyncSession = Depends(get_db),
) -> list[TicketOut]:
    tickets = await list_admin_tickets(db, status_filter=status, team_filter=team)
    return [_to_ticket_out(t, username=t.user.username if t.user else None) for t in tickets]


@router.get(
    "/admin/tickets/{ticket_id}",
    response_model=TicketOut,
    dependencies=[Depends(enforce_rate_limit)],
)
async def admin_get_ticket(
    ticket_id: int = Path(..., ge=1, le=2_147_483_647),
    _tech: User = Depends(require_tech),
    db: AsyncSession = Depends(get_db),
) -> TicketOut:
    ticket = await get_admin_ticket(db, ticket_id)
    return _to_ticket_out(ticket, username=ticket.user.username if ticket.user else None)


@router.patch(
    "/admin/tickets/{ticket_id}",
    response_model=TicketOut,
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def admin_update_ticket(
    body: AdminUpdateTicketRequest,
    ticket_id: int = Path(..., ge=1, le=2_147_483_647),
    tech: User = Depends(require_tech),
    db: AsyncSession = Depends(get_db),
) -> TicketOut:
    ticket = await update_ticket_answer(
        db,
        ticket_id=ticket_id,
        tech_user_id=tech.id,
        answer_text=body.answer_text,
        new_status=body.status,
    )
    return _to_ticket_out(ticket)


@router.delete(
    "/admin/tickets/{ticket_id}",
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def admin_delete_ticket(
    ticket_id: int = Path(..., ge=1, le=2_147_483_647),
    tech: User = Depends(require_tech),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await delete_admin_ticket(db, ticket_id, tech)
    return {"deleted": True, "ticket_id": ticket_id}


@router.get(
    "/admin/tickets/{ticket_id}/history",
    response_model=list[AnswerHistoryOut],
    dependencies=[Depends(enforce_rate_limit)],
)
async def admin_ticket_history(
    ticket_id: int = Path(..., ge=1, le=2_147_483_647),
    _tech: User = Depends(require_tech),
    db: AsyncSession = Depends(get_db),
) -> list[AnswerHistoryOut]:
    rows = await get_ticket_history(db, ticket_id)
    return [
        AnswerHistoryOut(
            id=r.id,
            ticket_id=r.ticket_id,
            edited_by=r.edited_by,
            editor_username=r.editor.username if r.editor else None,
            old_answer=r.old_answer,
            new_answer=r.new_answer,
            old_status=r.old_status,
            new_status=r.new_status,
            changed_at=r.changed_at,
        )
        for r in rows
    ]
