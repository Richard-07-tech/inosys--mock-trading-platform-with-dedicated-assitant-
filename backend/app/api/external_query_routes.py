"""
app/api/external_query_routes.py – Backend-only API endpoints for forwarding
customer query details (name, contact details, query asked, metadata) to external APIs.
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.db.models import User
from app.integrations.external_query_forwarder import (
    CustomerInfo,
    ExternalQueryPayload,
    ForwardResult,
    QueryDetails,
    get_external_query_dispatcher,
)
from app.services.auth_service import enforce_csrf, get_current_user, require_tech
from app.utils.security import enforce_rate_limit

router = APIRouter(prefix="/api/external-queries", tags=["External Query Forwarding"])


class ForwardQueryRequest(BaseModel):
    """Request schema for submitting customer + query info to the external API."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=32)
    query_text: str = Field(..., min_length=1, max_length=4000)
    reason: str = Field(default="", max_length=500)
    team: str = Field(default="Trading Support", max_length=64)
    category: str = Field(default="general", max_length=64)
    language: str = Field(default="en-IN", max_length=16)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    source: str = Field(default="api", max_length=64)
    ticket_id: int | None = None
    idempotency_key: str | None = Field(default=None, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ForwardQueryResponse(BaseModel):
    idempotency_key: str
    results: list[ForwardResult]


@router.post(
    "/forward",
    response_model=ForwardQueryResponse,
    dependencies=[Depends(enforce_rate_limit), Depends(enforce_csrf)],
)
async def forward_query(
    body: ForwardQueryRequest,
    user: User = Depends(get_current_user),
) -> ForwardQueryResponse:
    """Forward structured customer + query information to configured external API(s)."""
    payload_kwargs: dict[str, Any] = {
        "source": body.source,
        "ticket_id": body.ticket_id,
        "customer": CustomerInfo(
            name=body.name,
            email=body.email,
            phone=body.phone,
            user_id=user.id,
            username=user.username,
        ),
        "query": QueryDetails(
            query_text=body.query_text,
            reason=body.reason,
            team=body.team,
            category=body.category,
            language=body.language,
            priority=body.priority,
        ),
        "metadata": body.metadata,
    }
    if body.idempotency_key:
        payload_kwargs["idempotency_key"] = body.idempotency_key

    payload = ExternalQueryPayload(**payload_kwargs)
    dispatcher = get_external_query_dispatcher()
    results = await dispatcher.dispatch(payload)
    return ForwardQueryResponse(idempotency_key=payload.idempotency_key, results=results)


@router.get("/status")
async def external_query_status(
    _admin: User = Depends(require_tech),
) -> dict[str, Any]:
    """Admin-only diagnostic status (never exposes API keys or signing secrets)."""
    s = get_settings()
    raw_url = (getattr(s, "external_query_api_url", "") or "").strip()
    parsed = urlparse(raw_url) if raw_url else None
    return {
        "enabled": bool(getattr(s, "external_query_api_enabled", False)),
        "configured": bool(raw_url),
        "target_host": parsed.netloc if parsed and parsed.netloc else None,
        "auth_mode": getattr(s, "external_query_api_auth_mode", "bearer"),
        "signing_enabled": bool((getattr(s, "external_query_api_signing_secret", "") or "").strip()),
        "timeout_seconds": float(getattr(s, "external_query_api_timeout_seconds", 10.0)),
        "max_retries": int(getattr(s, "external_query_api_max_retries", 3)),
    }
