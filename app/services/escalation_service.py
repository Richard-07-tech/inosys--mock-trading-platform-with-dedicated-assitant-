"""
app/services/escalation_service.py – Structured LLM escalation decision & ticket creation.

Forces the LLM to return JSON {can_answer, answer, reason} validated by Pydantic.
Never invents an answer when escalating.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.base import LLMProvider, LLMProviderError
from app.services.ticket_service import create_ticket, find_user_ticket_context
from app.utils.logger import get_logger
from app.utils.security import redact_pii

logger = get_logger(__name__)

ESCALATION_SYSTEM_PROMPT = (
    "You are a concise, helpful voice assistant. "
    "You MUST respond ONLY with a valid JSON object matching this exact schema:\n"
    '{"can_answer": boolean, "answer": string, "reason": string}\n\n'
    "Rules:\n"
    "1. Set can_answer=true ONLY if you are confident you can answer accurately from general knowledge "
    "or from the provided ticket context.\n"
    "2. Set can_answer=false if the request is out of scope, requires account-specific or human/team "
    "action (e.g. billing refunds, withdrawals/deposits, KYC verification, compliance/legal approvals, "
    "enterprise partnership pricing, server logs, account resets, bug investigation, internal systems), "
    "or if you have low confidence.\n"
    "3. When can_answer=false, leave answer as an empty string \"\" and explain why in reason. NEVER guess or invent an answer.\n"
    "4. When can_answer=true, write answer in short, natural, spoken-friendly sentences with NO markdown, "
    "bullet lists, or code blocks."
)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.DOTALL)


class EscalationDecision(BaseModel):
    can_answer: bool
    answer: str = ""
    reason: str = ""


@dataclass
class EscalationResult:
    escalated: bool
    spoken_response: str
    ticket_id: int | None = None
    reason: str = ""
    provider_used: str | None = None
    team: str = ""


def parse_escalation_decision(raw_text: str) -> EscalationDecision:
    """Parse and Pydantic-validate the LLM JSON decision; escalate on parse failure."""
    cleaned = _FENCE_RE.sub("", (raw_text or "").strip()).strip()
    try:
        data = json.loads(cleaned)
        return EscalationDecision.model_validate(data)
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        logger.warning("Escalation JSON parse failed (%s); escalating safely", exc)
        return EscalationDecision(
            can_answer=False,
            answer="",
            reason="Could not verify structured assistant response",
        )


async def evaluate_and_respond(
    *,
    llm: LLMProvider,
    history_messages: list[dict[str, str]],
    user_text: str,
    db: AsyncSession | None = None,
    user_id: int | None = None,
    max_tokens: int = 512,
) -> EscalationResult:
    """
    Ask the LLM for a structured {can_answer, answer, reason} decision.
    If can_answer is False or all LLM providers fail, create a ticket (when
    authenticated) and return a spoken-friendly escalation notice.
    """
    safe_user_text = redact_pii(user_text.strip())

    # Inject user's own ticket context if they ask about a previous ticket
    ticket_ctx = None
    if db is not None and user_id is not None:
        ticket_ctx = await find_user_ticket_context(db, user_id, safe_user_text)

    messages: list[dict[str, str]] = [
        {"role": "system", "content": ESCALATION_SYSTEM_PROMPT}
    ]
    if ticket_ctx:
        messages.append({"role": "system", "content": ticket_ctx})
    messages.extend(history_messages)

    decision: EscalationDecision
    try:
        raw_reply = await llm.chat(messages, temperature=0.3, max_tokens=max_tokens)
        decision = parse_escalation_decision(raw_reply)
    except LLMProviderError as exc:
        logger.error("All LLM providers failed; escalating query: %s", exc)
        decision = EscalationDecision(
            can_answer=False,
            answer="",
            reason="All LLM providers failed or timed out",
        )

    provider_used = getattr(llm, "last_used_provider", None) or llm.name

    if decision.can_answer and decision.answer.strip():
        return EscalationResult(
            escalated=False,
            spoken_response=decision.answer.strip(),
            reason=decision.reason,
            provider_used=provider_used,
        )

    # Escalate without inventing an answer
    reason = decision.reason.strip() or "Requires technical team review"
    ticket_id: int | None = None
    ticket_team: str = ""
    if db is not None and user_id is not None:
        ticket = await create_ticket(
            db,
            user_id=user_id,
            raw_query=safe_user_text,
            reason=reason,
            original_transcript=user_text,
        )
        ticket_id = ticket.id
        ticket_team = ticket.team or ""
        spoken = (
            f"I've forwarded your question to our technical team. "
            f"Your ticket number is {ticket_id}, and you'll be notified as soon as they reply."
        )
    else:
        spoken = (
            "I can't answer that directly and need to forward it to our technical team. "
            "Please log in first so I can create a ticket and notify you when they reply."
        )

    return EscalationResult(
        escalated=True,
        spoken_response=spoken,
        ticket_id=ticket_id,
        reason=reason,
        provider_used=provider_used,
        team=ticket_team,
    )
