"""ElevenLabs Conversational AI Live Voice Agent routes (/v1/elevenlabs-agent/*).

Generates short-lived signed WebSocket URLs server-side so ELEVENLABS_AGENT_API_KEY
never leaves the backend, while keeping full Inocys auth, CSRF, rate-limit, and
ticket-escalation parity (via /v1/elevenlabs-agent/call-event and /create-ticket).
"""

from __future__ import annotations

from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import get_db
from app.db.models import User
from app.dialog.engine import detect_escalation_intent, detect_reply_needs_escalation
from app.dialog.prompts import render_system_prompt
from app.services.auth_service import enforce_csrf, get_current_user
from app.services.escalation_service import sanitize_assistant_output
from app.services.ticket_service import VALID_TICKET_TEAMS, classify_ticket_team, create_ticket
from app.utils.logger import get_logger
from app.utils.security import rate_limiter, redact_pii

logger = get_logger(__name__)
router = APIRouter(prefix="/v1/elevenlabs-agent", tags=["ElevenLabs Voice Agent"])

ELEVENLABS_SIGNED_URL_ENDPOINT = "https://api.elevenlabs.io/v1/convai/conversation/get-signed-url"


def _resolve_agent_credentials() -> tuple[str, str]:
    settings = get_settings()
    agent_id = (getattr(settings, "elevenlabs_agent_id", "") or "").strip()
    api_key = (
        getattr(settings, "elevenlabs_agent_api_key", "")
        or getattr(settings, "elevenlabs_api_key", "")
        or ""
    ).strip()
    return agent_id, api_key


@router.get("/config")
async def elevenlabs_agent_config() -> dict[str, Any]:
    """Expose non-sensitive ElevenLabs live agent availability (never API keys)."""
    agent_id, api_key = _resolve_agent_credentials()
    return {
        "enabled": bool(agent_id and api_key),
        "agent_id": agent_id if (agent_id and api_key) else "",
    }


@router.post("/signed-url", dependencies=[Depends(enforce_csrf)])
async def create_elevenlabs_agent_signed_url(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Fetch a short-lived signed WebSocket URL for the configured ElevenLabs Agent."""
    if not rate_limiter.allow(f"v1_el_agent:{current_user.id}", 30):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded.",
        )

    agent_id, api_key = _resolve_agent_credentials()
    if not agent_id or not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ElevenLabs Live Voice Agent is not configured.",
        )

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(
                ELEVENLABS_SIGNED_URL_ENDPOINT,
                params={"agent_id": agent_id},
                headers={"xi-api-key": api_key},
            )
    except httpx.TimeoutException as exc:
        logger.warning("ElevenLabs signed-url request timed out")
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Voice agent connection timed out. Please try again.",
        ) from exc
    except httpx.HTTPError as exc:
        logger.warning("ElevenLabs signed-url network error: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to reach ElevenLabs voice service.",
        ) from exc

    if resp.status_code != 200:
        logger.warning("ElevenLabs signed-url rejected | status=%d", resp.status_code)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Voice agent authorization failed. Please check ElevenLabs agent credentials.",
        )

    data = resp.json()
    signed_url = str(data.get("signed_url") or "").strip()
    if not signed_url:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="ElevenLabs returned an empty signed URL.",
        )

    return {
        "signed_url": signed_url,
        "agent_id": agent_id,
        "user_id": current_user.id,
        "username": current_user.username,
    }


class ElevenLabsCreateTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_text: str = Field(..., min_length=1, max_length=4000)
    reason: str = Field(default="Transferred from live voice call", max_length=500)
    team: str = Field(default="", max_length=64)


@router.post("/create-ticket", dependencies=[Depends(enforce_csrf)])
async def create_ticket_from_live_call(
    body: ElevenLabsCreateTicketRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Handle `create_ticket` client_tool_call from an active ElevenLabs live voice call."""
    if not rate_limiter.allow(f"v1_el_ticket:{current_user.id}", 30):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded.",
        )

    clean_query = redact_pii(body.query_text.strip())
    clean_reason = redact_pii((body.reason or "Transferred from live voice call").strip())
    raw_team = (body.team or "").strip()
    resolved_team = raw_team if raw_team in VALID_TICKET_TEAMS else classify_ticket_team(clean_query, clean_reason)

    ticket = await create_ticket(
        db,
        user_id=current_user.id,
        raw_query=clean_query,
        reason=f"[Live Call] {clean_reason}",
        team=resolved_team,
    )
    logger.info(
        "ElevenLabs live-call client tool created ticket #%d for user_id=%d team=%s",
        ticket.id,
        current_user.id,
        ticket.team,
    )
    return {
        "ticket_id": ticket.id,
        "team": ticket.team,
        "reason": clean_reason,
        "tool_result": (
            f"Support ticket #{ticket.id} has been created and transferred to our {ticket.team} team. "
            f"Tell the caller their ticket number is {ticket.id} and they can track it in My Queries."
        ),
    }


class CallEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    text: str = Field(..., min_length=1, max_length=4000)
    last_user_text: str = Field(default="", max_length=4000)
    language_code: str = Field(default="en-IN", max_length=16)


@router.post("/call-event", dependencies=[Depends(enforce_csrf)])
async def handle_call_event(
    body: CallEventRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Mirror live call transcripts through Inocys security, sanitization & ticket-escalation rules."""
    if not rate_limiter.allow(f"v1_el_event:{current_user.id}", 120):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded.",
        )

    clean_text = redact_pii(body.text.strip())
    if body.role == "assistant":
        sys_prompt = render_system_prompt(body.language_code, context_block="")
        clean_text = sanitize_assistant_output(clean_text, system_prompt=sys_prompt)

    escalated = False
    ticket_id: int | None = None
    team = ""
    reason = ""

    if body.role == "user":
        hit = detect_escalation_intent(clean_text)
        if hit is not None:
            team, reason = hit
            ticket = await create_ticket(
                db,
                user_id=current_user.id,
                raw_query=clean_text,
                reason=f"[Live Call] {reason}",
                team=team,
            )
            escalated = True
            ticket_id = ticket.id
            team = ticket.team
    elif body.role == "assistant" and detect_reply_needs_escalation(clean_text):
        src_query = redact_pii((body.last_user_text or clean_text).strip())
        team = classify_ticket_team(src_query, "Live voice call escalation")
        reason = "Live voice call escalated to human support team"
        ticket = await create_ticket(
            db,
            user_id=current_user.id,
            raw_query=src_query,
            reason=f"[Live Call] {reason}",
            team=team,
        )
        escalated = True
        ticket_id = ticket.id
        team = ticket.team

    return {
        "sanitized_text": clean_text,
        "escalated": escalated,
        "ticket_id": ticket_id,
        "team": team,
        "reason": reason,
    }
