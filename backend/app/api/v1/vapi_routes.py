"""Vapi Live Voice Agent session, call-event protocol bridge, and server webhook (/v1/vapi/*).

Applies the exact same Inocys rules, PII redaction, output sanitization, RAG grounding,
and user ticket escalation/shifting protocols to the Vapi Live Call Agent as the
existing STT/TTS assistant.
"""

from __future__ import annotations

import json
import secrets
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_app_behavior, get_settings
from app.db.database import get_db
from app.db.models import User
from app.dialog.actions.base import ActionContext
from app.dialog.engine import detect_escalation_intent, detect_reply_needs_escalation
from app.dialog.prompts import normalize_language_code, render_system_prompt
from app.services.auth_service import enforce_csrf, get_current_user, hash_password
from app.services.escalation_service import sanitize_assistant_output
from app.services.ticket_service import VALID_TICKET_TEAMS, classify_ticket_team, create_ticket
from app.utils.logger import get_logger
from app.utils.security import rate_limiter, redact_pii

logger = get_logger(__name__)
router = APIRouter(prefix="/v1/vapi", tags=["Vapi Voice Agent"])

_VAPI_CALLER_USERNAME = "vapi_phone_caller"


class VapiSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language_code: str = Field(default="en-IN", max_length=16)


class VapiCallEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    text: str = Field(..., min_length=1, max_length=4000)
    last_user_text: str = Field(default="", max_length=4000)
    language_code: str = Field(default="en-IN", max_length=16)


async def _get_or_create_vapi_caller(db: AsyncSession) -> User:
    """Return a dedicated non-privileged user row for inbound PSTN calls without web auth."""
    res = await db.execute(select(User).where(User.username == _VAPI_CALLER_USERNAME))
    user = res.scalar_one_or_none()
    if user is None:
        user = User(
            username=_VAPI_CALLER_USERNAME,
            password_hash=hash_password(secrets.token_urlsafe(32)),
            role="user",
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
    return user


def _verify_vapi_secret(request: Request) -> None:
    expected = (get_settings().vapi_webhook_secret or "").strip()
    if not expected:
        return
    provided = (request.headers.get("x-vapi-secret") or "").strip()
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Vapi webhook secret.",
        )


def build_vapi_transient_assistant(
    *,
    language_code: str = "en-IN",
    user: User | None = None,
) -> dict[str, Any]:
    """Build a Vapi assistant config enforcing all Inocys prompts, voice, and escalation rules."""
    behavior = get_app_behavior()
    norm_lang = normalize_language_code(language_code)
    sys_prompt = render_system_prompt(norm_lang, context_block="").replace("\n\nCONTEXT:\n(empty)", "").strip()
    sys_prompt += (
        "\n\nLIVE VOICE CALL GUIDANCE:\n"
        "- You are speaking live on a voice call while the user may be viewing the Inocys trading terminal.\n"
        "- Guide the user calmly in 1-2 short natural sentences and stop. Never use markdown or bullet lists.\n"
        "- If the user asks about missing funds, stuck withdrawals/deposits, KYC status/rejection, login/bugs, "
        "security/fraud, enterprise inquiries, or any Inocys detail you do not have, reply with the escalation "
        "phrase so our system automatically logs a support ticket to their My Queries dashboard."
    )

    cfg: dict[str, Any] = {
        "name": "Inocys Live Voice Agent",
        "firstMessage": "Hi, this is Inocys Support. I'm your AI voice assistant — how can I help you today?",
        "transcriber": {
            "provider": "deepgram",
            "model": "nova-3",
            "language": "multi",
        },
        "model": {
            "provider": "groq",
            "model": "llama-3.3-70b-versatile",
            "temperature": 0.4,
            "messages": [{"role": "system", "content": sys_prompt}],
        },
        "voice": {
            "provider": "11labs",
            "model": behavior.elevenlabs.model_id,
            "voiceId": behavior.elevenlabs.voice_id,
        },
        "silenceTimeoutSeconds": 35,
        "maxDurationSeconds": 600,
    }
    if user is not None:
        cfg["metadata"] = {
            "user_id": user.id,
            "username": user.username,
            "language_code": norm_lang,
        }
    return cfg


@router.get("/config")
async def vapi_public_config() -> dict[str, Any]:
    """Expose non-sensitive Vapi web-call availability (never private keys)."""
    settings = get_settings()
    pub = (settings.vapi_public_key or "").strip()
    aid = (settings.vapi_assistant_id or "").strip()
    return {
        "enabled": bool(pub),
        "public_key": pub,
        "assistant_id": aid,
    }


@router.post("/session", dependencies=[Depends(enforce_csrf)])
async def create_vapi_call_session(
    body: VapiSessionRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return authenticated Vapi live-call parameters with Inocys policy & user metadata."""
    if not rate_limiter.allow(f"v1_vapi_session:{current_user.id}", 30):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded.",
        )
    settings = get_settings()
    pub = (settings.vapi_public_key or "").strip()
    aid = (settings.vapi_assistant_id or "").strip()
    if not pub:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vapi live voice calling is not configured (VAPI_PUBLIC_KEY missing).",
        )

    assistant_config = build_vapi_transient_assistant(
        language_code=body.language_code,
        user=current_user,
    )
    return {
        "enabled": True,
        "public_key": pub,
        "assistant_id": aid or None,
        "assistant_config": assistant_config,
        "assistant_overrides": {
            "metadata": {
                "user_id": current_user.id,
                "username": current_user.username,
                "language_code": normalize_language_code(body.language_code),
            }
        },
    }


@router.post("/call-event", dependencies=[Depends(enforce_csrf)])
async def handle_vapi_call_event(
    body: VapiCallEventRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Mirror live Vapi call transcripts through Inocys security, sanitization & ticket-escalation rules.

    Ensures that even on localhost (without an external webhook tunnel), any escalation
    triggered during a Vapi voice call logs a real SQLite ticket under the logged-in user.
    """
    if not rate_limiter.allow(f"v1_vapi_event:{current_user.id}", 120):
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


@router.post("/webhook")
async def vapi_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Handle Vapi server events (tool-calls, status-update, end-of-call-report)."""
    _verify_vapi_secret(request)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload.")

    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict):
        return {"ok": True}

    msg_type = str(message.get("type") or "")
    if msg_type != "tool-calls":
        logger.info("Vapi webhook event received | type=%s", msg_type or "unknown")
        return {"ok": True}

    # Resolve ticket owner from call metadata (if authenticated web caller), else fallback service user
    call_obj = message.get("call") if isinstance(message.get("call"), dict) else {}
    overrides = call_obj.get("assistantOverrides") if isinstance(call_obj.get("assistantOverrides"), dict) else {}
    meta = overrides.get("metadata") or call_obj.get("metadata") or {}
    meta_uid = meta.get("user_id") if isinstance(meta, dict) else None

    tool_calls = message.get("toolCallList") or message.get("toolCalls") or []
    results: list[dict[str, str]] = []
    module = getattr(request.app.state, "assistant_module", None)

    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        call_id = str(tc.get("id") or "")
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments", {})
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args)
            except Exception:
                args = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}

        if name == "create_ticket":
            query_text = str(args.get("query_text") or args.get("question") or "").strip()
            reason = str(args.get("reason") or "Escalated from Vapi voice call").strip()
            raw_team = str(args.get("team") or "").strip()
            team = raw_team if raw_team in VALID_TICKET_TEAMS else None
            if not query_text:
                results.append({"toolCallId": call_id, "result": "Missing query_text for ticket."})
                continue

            owner_id: int | None = None
            if isinstance(meta_uid, int) and meta_uid > 0:
                u_res = await db.execute(select(User).where(User.id == meta_uid))
                if u_res.scalar_one_or_none() is not None:
                    owner_id = meta_uid
            if owner_id is None:
                caller = await _get_or_create_vapi_caller(db)
                owner_id = caller.id

            ticket = await create_ticket(
                db,
                user_id=owner_id,
                raw_query=redact_pii(query_text),
                reason=reason,
                team=team,
            )
            results.append({
                "toolCallId": call_id,
                "result": (
                    f"Support ticket #{ticket.id} created and routed to {ticket.team}. "
                    "Inform the caller of the ticket number and that a specialist will follow up in My Queries."
                ),
            })
        elif name == "knowledge_query":
            q = str(args.get("query") or "").strip()
            if not q or module is None:
                results.append({"toolCallId": call_id, "result": "No relevant Inocys knowledge found."})
                continue
            res = await module.registry.run(
                "knowledge_query",
                ActionContext(session_id="vapi-call"),
                query=q,
            )
            ctx_text = (res.data or {}).get("context", "") if res.ok else ""
            results.append({
                "toolCallId": call_id,
                "result": ctx_text or "No relevant Inocys knowledge found. Escalate if this is account-specific.",
            })
        else:
            results.append({"toolCallId": call_id, "result": f"Unsupported tool '{name}'."})

    return {"results": results}
