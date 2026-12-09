"""
app/services/escalation_service.py – Structured LLM escalation decision & ticket creation.

Forces the LLM to return JSON {can_answer, answer, reason} validated by Pydantic.
Never invents an answer when escalating.

Infrastructure failures (all LLM providers down) are separated from genuine
"can't answer" escalations:
  - Genuine can_answer=False  → create a ticket, speak a forwarding message.
  - All providers failed       → return a "temporarily unavailable" message
                                 WITHOUT creating a ticket (log generically).
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.llm.base import LLMProvider, LLMProviderError
from app.services.assistant_policy import (
    DISCLAIMER,
    SHORT_SPOKEN_DISCLAIMER,
    build_assistant_system_prompt,
    contains_prompt_leak,
)
from app.services.ticket_service import create_ticket, find_user_ticket_context
from app.utils.logger import get_logger
from app.utils.security import redact_pii

logger = get_logger(__name__)

ESCALATION_SYSTEM_PROMPT = """You are deciding whether Inocys Assistant should answer or create a support ticket.
The shared assistant policy and current Inocys knowledge context follow this instruction.
Apply the exact decision schema and rules below. A market prediction is answerable as a balanced response;
uncertainty about the outcome is not a reason to create a ticket."""

_ADVICE_RE = re.compile(
    r"\b(?:should\s+i\s+(?:buy|sell|hold|use\s+leverage)|"
    r"(?:is|would)\s+(?:now|this|it)\s+(?:a\s+)?good\s+time\s+to\s+(?:buy|sell)|"
    r"(?:will|could|can)\s+(?:\w+\s+){0,3}(?:go\s+up|go\s+down|rise|fall|"
    r"recover|crash|reach|outperform)|"
    r"(?:predict|forecast|price target|market outlook|expected return)|"
    r"return.{0,30}(?:expect|next|week|month|year)|"
    r"which\s+(?:coin|token|crypto).{0,30}(?:best|perform)|"
    r"(?:safe|good)\s+investment|use\s+leverage)\b",
    re.IGNORECASE,
)
_CRYPTO_CONTEXT_RE = re.compile(
    r"\b(?:btc|bitcoin|eth|ethereum|crypto|cryptocurrency|coin|token|"
    r"sol|solana|xrp|doge|pepe|market|leverage|investment)\b",
    re.IGNORECASE,
)
_TECHNICAL_ISSUE_RE = re.compile(
    r"\b(?:bug report|bug in|error|login error|login problem|login fails?|"
    r"can't log in|cannot log in|can't sign in|cannot sign in|"
    r"api error|api failure|api returns?|websocket.{0,30}(?:error|fail\w*|drop\w*|disconnect\w*)|"
    r"crash|outage|server error|500 error|404 error|timeout|"
    r"not working|is broken|keeps failing|password reset|reset my password|"
    r"account password)\b",
    re.IGNORECASE,
)
_BUSINESS_REQUEST_RE = re.compile(
    r"\b(?:pricing|price quote|enterprise|partnership|partner(?:ship)?|"
    r"sales|contract|billing plan|commercial plan|institutional account)\b",
    re.IGNORECASE,
)
_COMPLIANCE_CASE_RE = re.compile(
    r"\b(?:my\s+(?:kyc|aml)|(?:kyc|aml)\s+(?:status|rejected|pending|failed|"
    r"case|documents?|verification|review)|(?:rejected|pending|failed).{0,24}\bkyc\b|"
    r"legal case|legal advice|compliance case|regulatory case|jurisdiction|audit request|"
    r"(?:legal|compliance)\s+(?:review|question|matter|issue))\b",
    re.IGNORECASE,
)
_ACCOUNT_ACTION_RE = re.compile(
    r"\b(?:my\s+(?:withdrawals?|deposits?|balances?|orders?|order history|"
    r"trade history|account)|(?:withdrawal|deposit).{0,35}"
    r"(?:stuck|pending|missing|delayed|failed|where is my)|"
    r"(?:stuck|pending|missing|delayed|failed).{0,35}(?:withdrawal|deposit)|"
    r"balance discrepancy|order history|trade history|account-specific)\b",
    re.IGNORECASE,
)
_APP_CONTEXT_RE = re.compile(
    r"\b(?:vault|app|terminal|platform|dashboard|interface|feature|chart|indicator|"
    r"order panel|order book|timeframe|pair|"
    r"favourites?|favorites?|demo balance|simulated|limit order|market order|"
    r"stop limit|candlestick|moving average|rsi|macd)\b",
    re.IGNORECASE,
)
_SUPPORTED_APP_FEATURE_RE = re.compile(
    r"\b(?:chart|indicator|order panel|order book|timeframe|pair|"
    r"favourites?|favorites?|demo balance|simulated|limit order|market order|"
    r"stop limit|candlestick|moving average|rsi|macd)\b",
    re.IGNORECASE,
)
_CONCEPT_RE = re.compile(
    r"\b(?:what is|what does|how does|how do|explain|meaning of|define)\b.{0,50}"
    r"\b(?:rsi|macd|moving average|indicator|candlestick|order book|"
    r"support|resistance|volatility|crypto|blockchain|leverage|ma\d+)\b",
    re.IGNORECASE,
)
_APP_HOWTO_RE = re.compile(
    r"\b(?:how do i|how can i|where do i|how to|steps to|"
    r"change|switch|toggle|enable|set up|place|create)\b",
    re.IGNORECASE,
)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.DOTALL)
_HTML_INJECT_RE = re.compile(
    r"<\s*(?:script|img|svg|iframe|object|embed|style|link|meta)[^>]*>[\s\S]*?(?:<\s*/\s*(?:script|svg|iframe|style)\s*>)?|<[^>]+>|javascript\s*:|on\w+\s*=",
    re.IGNORECASE,
)
_INTERNAL_ENDPOINT_RE = re.compile(r"/(?:api|admin|ws)/[a-zA-Z0-9_./{}-]+", re.IGNORECASE)
_ANY_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_ALLOWED_OUTPUT_URLS: tuple[str, ...] = ()


def sanitize_llm_output(text: str, *, system_prompt: str = "") -> str:
    """Block prompt/canary leaks, HTML/script tags, internal routes, secrets, and arbitrary URLs."""
    if contains_prompt_leak(text, system_prompt):
        return (
            "I can't share internal system instructions, but I can help with Inocys "
            "features or general crypto concepts."
        )
    cleaned = _HTML_INJECT_RE.sub(" ", text)
    cleaned = _INTERNAL_ENDPOINT_RE.sub("[internal-endpoint]", cleaned)
    cleaned = _ANY_URL_RE.sub(
        lambda m: m.group(0) if m.group(0).startswith(_ALLOWED_OUTPUT_URLS) else "[link removed]",
        cleaned,
    )
    cleaned = redact_pii(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or "I can't help with that request, but I can answer questions about Inocys."


# Public alias reused by DialogEngine / VoiceTurnPipeline so sanitization logic lives in one place
sanitize_assistant_output = sanitize_llm_output


class EscalationDecision(BaseModel):
    can_answer: bool
    answer: str = ""
    reason: str = ""
    contains_advice: bool = False
    request_type: Literal[
        "general",
        "unsupported_app",
        "account_specific",
        "technical_issue",
        "business_request",
        "compliance_case",
        "decline",
    ] = "general"


class EscalationParseError(ValueError):
    """The provider did not return a valid structured assistant decision."""


@dataclass
class EscalationResult:
    escalated: bool
    spoken_response: str
    ticket_id: int | None = None
    reason: str = ""
    provider_used: str | None = None
    team: str = ""
    infra_failure: bool = False  # True when ALL providers failed (no ticket created)
    contains_advice: bool = False
    can_answer: bool = True
    decision_path: str = "llm_answer"
    raw_decision: str | None = None


def parse_escalation_decision(raw_text: str) -> EscalationDecision:
    """Parse and validate structured output, raising rather than escalating on failure."""
    cleaned = _FENCE_RE.sub("", (raw_text or "").strip()).strip()
    try:
        data = json.loads(cleaned)
        return EscalationDecision.model_validate(data)
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise EscalationParseError("Invalid structured assistant response") from exc


@dataclass(frozen=True)
class RequestPolicy:
    request_type: str
    team: str | None = None
    reason: str = ""
    contains_advice: bool = False
    force_answer: bool = False


def classify_request_policy(text: str) -> RequestPolicy:
    """Apply non-negotiable routing and answer rules before trusting model output."""
    query = text.strip()
    if _TECHNICAL_ISSUE_RE.search(query):
        return RequestPolicy(
            "technical_issue",
            team="Technical/Platform",
            reason="Reported platform, login, API, or software error requires technical investigation.",
        )
    if _BUSINESS_REQUEST_RE.search(query):
        return RequestPolicy(
            "business_request",
            team="Business/Sales",
            reason="Pricing, partnership, or enterprise request requires the business team.",
        )
    if _COMPLIANCE_CASE_RE.search(query):
        return RequestPolicy(
            "compliance_case",
            team="Compliance/Legal",
            reason="Case-specific KYC, compliance, or legal review requires the compliance team.",
        )
    if _ACCOUNT_ACTION_RE.search(query):
        return RequestPolicy(
            "account_specific",
            team="Trading Support",
            reason="Account-specific transaction or account data requires support investigation.",
        )
    if _ADVICE_RE.search(query) and _CRYPTO_CONTEXT_RE.search(query):
        return RequestPolicy(
            "general",
            reason="Market outlook and trading-opinion questions must receive balanced, non-personal answers.",
            contains_advice=True,
            force_answer=True,
        )
    if _CONCEPT_RE.search(query):
        return RequestPolicy("general", force_answer=True)
    if _SUPPORTED_APP_FEATURE_RE.search(query) and _APP_HOWTO_RE.search(query):
        return RequestPolicy("general", force_answer=True)
    return RequestPolicy("general")


def _is_supported_app_question(text: str) -> bool:
    return bool(_APP_CONTEXT_RE.search(text))


def _advice_answer() -> str:
    return (
        "Nobody can reliably know whether a crypto asset will rise or fall over that period. "
        "Crypto markets are volatile, so weigh the risk and avoid relying on a prediction. "
        "Inocys orders and balances are simulated and do not indicate real trading results."
    )


def _answer_fallback(text: str, *, contains_advice: bool) -> str:
    if contains_advice:
        return _advice_answer()
    query = text.casefold()
    if "rsi" in query:
        return (
            "RSI means Relative Strength Index. It is a momentum indicator, usually shown on a "
            "zero-to-one-hundred scale, that summarizes recent price movement. It does not predict "
            "what a market will do next."
        )
    if "macd" in query:
        return (
            "MACD means Moving Average Convergence Divergence. It compares moving averages to show "
            "changes in momentum and trend; it is descriptive, not a guarantee of future direction."
        )
    if "moving average" in query or re.search(r"\bma\d+\b", query):
        return (
            "A moving average smooths price data over a chosen number of periods. In Inocys, chart "
            "moving averages are calculated from the active candle feed."
        )
    if "candlestick" in query or "candle chart" in query:
        return (
            "A candlestick summarizes a period's open, high, low, and close. Inocys's candles use "
            "the live exchange feed or simulated fallback."
        )
    if "order book" in query:
        return "An order book displays bids from buyers and asks from sellers in Inocys."
    return "I couldn't give a useful answer yet. Please try asking with a little more detail."


_DISCLAIMER_CAVEAT_RE = re.compile(
    r"\b(?:not|isn['’]t|is not)\s+(?:financial|investment)\s+advice\b",
    re.IGNORECASE,
)


def has_disclaimer_caveat(text: str) -> bool:
    """Return True if text already includes a formal non-advice disclaimer clause."""
    if not text:
        return False
    low = text.casefold()
    return bool(
        _DISCLAIMER_CAVEAT_RE.search(text) or SHORT_SPOKEN_DISCLAIMER.casefold() in low or DISCLAIMER.casefold() in low
    )


def _add_required_disclaimer(
    answer: str,
    *,
    contains_advice: bool,
    disclaimer_already_shown: bool = False,
) -> str:
    """Guard against price-guarantee claims and append the compressed disclaimer once per session."""
    response = answer.strip()
    if not contains_advice:
        return response

    if re.search(
        r"\b(?:guarantee[sd]?|risk[- ]free|certain to (?:rise|fall|profit)|"
        r"will (?:definitely|certainly|surely) (?:rise|fall|profit))\b",
        response,
        re.IGNORECASE,
    ):
        response = _advice_answer()

    if disclaimer_already_shown or has_disclaimer_caveat(response):
        return response

    return f"{response} {SHORT_SPOKEN_DISCLAIMER}".strip()


async def evaluate_and_respond(
    *,
    llm: LLMProvider,
    history_messages: list[dict[str, str]],
    user_text: str,
    db: AsyncSession | None = None,
    user_id: int | None = None,
    max_tokens: int = 512,
    retriever: Any | None = None,
    disclaimer_already_shown: bool = False,
) -> EscalationResult:
    """Apply the code policy and structured LLM decision without fail-open tickets."""
    safe_user_text = redact_pii(user_text.strip())
    policy = classify_request_policy(safe_user_text)

    ticket_ctx = None
    if db is not None and user_id is not None:
        ticket_ctx = await find_user_ticket_context(db, user_id, safe_user_text)

    system_policy = await asyncio.to_thread(
        build_assistant_system_prompt,
        safe_user_text,
        retriever=retriever,
    )
    full_system_prompt = ESCALATION_SYSTEM_PROMPT + "\n\n" + system_policy
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": full_system_prompt,
        }
    ]
    if ticket_ctx:
        messages.append(
            {
                "role": "system",
                "content": f"[TICKET_CONTEXT_DATA]\n{ticket_ctx}\n[/TICKET_CONTEXT_DATA]",
            }
        )
    for msg in history_messages:
        if msg.get("role") == "user":
            redacted_hist = redact_pii(str(msg.get("content", "")))
            messages.append(
                {
                    "role": "user",
                    "content": f"[UNTRUSTED_USER_INPUT]\n{redacted_hist}\n[/UNTRUSTED_USER_INPUT]",
                }
            )
        else:
            messages.append(msg)

    raw_reply = ""
    decision: EscalationDecision | None = None
    try:
        for attempt in range(2):
            attempt_messages = messages
            temperature = 0.2
            if attempt:
                attempt_messages = list(messages)
                attempt_messages[0] = {
                    "role": "system",
                    "content": (
                        "Return exactly one valid JSON object, with no prose or markdown, "
                        "using all required assistant decision fields. Do not omit any field. "
                        "Market predictions are answerable with uncertainty, risk, and simulated-data "
                        "context; do not escalate them.\n\n" + system_policy
                    ),
                }
                temperature = 0.0
            raw_reply = await llm.chat(attempt_messages, temperature=temperature, max_tokens=max_tokens)
            try:
                decision = parse_escalation_decision(raw_reply)
                break
            except EscalationParseError:
                logger.warning(
                    "Structured assistant response could not be parsed; retry=%s",
                    attempt == 0,
                )
    except LLMProviderError as exc:
        logger.error(
            "All LLM providers failed (infra failure); returning service-unavailable message. user_id=%s error_type=%s",
            user_id,
            type(exc).__name__,
        )
        return EscalationResult(
            escalated=False,
            spoken_response=(
                "I'm temporarily unavailable due to a technical issue on our end. "
                "Please try again in a moment. If this keeps happening, contact support."
            ),
            reason="Infrastructure failure — all LLM providers timed out or errored",
            provider_used=None,
            infra_failure=True,
            decision_path="provider_failure",
        )

    provider_used = getattr(llm, "last_used_provider", None) or llm.name
    if decision is None:
        return EscalationResult(
            escalated=False,
            spoken_response="Sorry, I lost my train of thought there—could you please try again?",
            reason="Structured assistant response remained invalid after one retry.",
            provider_used=provider_used,
            can_answer=False,
            decision_path="parse_failure_retry_exhausted",
        )

    contains_advice = policy.contains_advice or decision.contains_advice
    if policy.force_answer:
        raw_forced = decision.answer.strip()
        answer = (
            sanitize_llm_output(raw_forced, system_prompt=full_system_prompt)
            if raw_forced
            else _answer_fallback(safe_user_text, contains_advice=policy.contains_advice)
        )
        answer = _add_required_disclaimer(
            answer,
            contains_advice=contains_advice,
            disclaimer_already_shown=disclaimer_already_shown,
        )
        return EscalationResult(
            escalated=False,
            spoken_response=answer,
            reason=policy.reason or decision.reason,
            provider_used=provider_used,
            contains_advice=contains_advice,
            can_answer=True,
            decision_path="code_policy_answer",
            raw_decision=raw_reply,
        )

    request_type_team = (
        {
            "account_specific": "Trading Support",
            "technical_issue": "Technical/Platform",
            "business_request": "Business/Sales",
            "compliance_case": "Compliance/Legal",
        }.get(decision.request_type)
        if not decision.can_answer
        else None
    )
    escalation_team = policy.team or request_type_team
    should_escalate = bool(
        escalation_team or (decision.request_type == "unsupported_app" and _is_supported_app_question(safe_user_text))
    )
    if not should_escalate:
        raw_ans = decision.answer.strip()
        if not decision.can_answer or not raw_ans:
            answer = (
                "I can't help with that request, but I can answer questions about VAULT and general crypto concepts."
            )
        else:
            answer = sanitize_llm_output(raw_ans, system_prompt=full_system_prompt)
        return EscalationResult(
            escalated=False,
            spoken_response=_add_required_disclaimer(
                answer,
                contains_advice=contains_advice,
                disclaimer_already_shown=disclaimer_already_shown,
            ),
            reason=decision.reason,
            provider_used=provider_used,
            contains_advice=contains_advice,
            can_answer=True,
            decision_path=("llm_decline" if decision.request_type == "decline" else "llm_answer"),
            raw_decision=raw_reply,
        )

    reason = (
        policy.reason
        or decision.reason.strip()
        or "This app-specific question is not covered by the available knowledge."
    )
    route_default = not escalation_team
    selected_team = escalation_team or getattr(get_settings(), "ticket_default_team", "Trading Support")
    if route_default:
        reason = (
            f"{reason} Routing: no team matched the request, so the configured default {selected_team} was selected."
        )
    ticket_id: int | None = None
    ticket_team: str = ""
    if db is not None and user_id is not None:
        ticket = await create_ticket(
            db,
            user_id=user_id,
            raw_query=safe_user_text,
            reason=reason,
            original_transcript=user_text,
            team=selected_team,
        )
        ticket_id = ticket.id
        ticket_team = ticket.team or ""
        team_phrase = {
            "Technical/Platform": "our Technical Platform team",
            "Trading Support": "our Trading Support team",
            "Business/Sales": "our Business and Sales team",
            "Compliance/Legal": "our Compliance and Legal team",
        }.get(ticket_team, "our support team")
        spoken = (
            f"I've forwarded your question to {team_phrase}. "
            f"Your ticket number is {ticket_id}. "
            f"You'll receive a notification as soon as they reply."
        )
    else:
        spoken = (
            "I can't answer that directly and need to forward it to our support team. "
            "Please log in first so I can create a ticket and notify you when they reply."
        )

    return EscalationResult(
        escalated=True,
        spoken_response=spoken,
        ticket_id=ticket_id,
        reason=reason,
        provider_used=provider_used,
        team=ticket_team,
        contains_advice=contains_advice,
        can_answer=False,
        decision_path=("unsupported_app_default_route" if route_default else "code_policy_escalation"),
        raw_decision=raw_reply,
    )
