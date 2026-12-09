"""Stateless DialogEngine: RAG grounding + Redis/in-memory session history + LLM streaming."""

from __future__ import annotations

import difflib
import json
import re
import time
from typing import Any, AsyncIterator

from app.config import AppBehaviorConfig
from app.core.sessions import SessionState, SessionStore
from app.dialog.actions.base import ActionContext, ActionRegistry, ActionResult
from app.dialog.prompts import normalize_language_code, render_system_prompt
from app.llm.base import LLMProvider
from app.services.escalation_service import sanitize_assistant_output
from app.utils.logger import get_logger
from app.utils.security import redact_pii

logger = get_logger(__name__)

_SENTENCE_SPLIT_RE = re.compile(r"([.!?।])\s+")
_USER_SPECIFIC_RE = re.compile(
    r"\b(my\s+(account|order|balance|deposit|withdrawal|kyc|ticket|wallet|funds|transaction)|order\s+#?[a-z0-9-]+)\b",
    re.I,
)
_TOOL_INTENT_RE = re.compile(
    r"\b(ord[-_#]?\d+|order\s*(status|id|#)|my\s+(account|profile|data|balance|orders?|tickets?|quer(?:y|ies))|"
    r"check\s+(my|ord|order)|open\s+(a\s+)?ticket|create\s+(a\s+)?ticket|raise\s+(a\s+)?ticket)\b",
    re.I,
)

_ESCALATION_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(
            r"\b(missing funds|uncredited deposit|failed deposit|stuck withdrawal|"
            r"wrong network|wrong address|wrong chain|lost funds|balance discrepancy|"
            r"money (didn'?t|never|hasn'?t) (arrive|show|credit|reach)|"
            r"deposit (never|didn'?t|hasn'?t) (show|credit|arrive)|"
            r"(deposit|withdrawal|transfer|payout) (is )?(still )?(pending|stuck|delayed|frozen|failed|missing)|"
            r"(pending|stuck|delayed|failed|missing) (deposit|withdrawal|transfer|payout))\b",
            re.I,
        ),
        "Trading Support",
        "Account deposit/withdrawal recovery issue",
    ),
    (
        re.compile(
            r"\b(fraud|scam|scammed|hacked|stolen|unauthorized|suspicious activity|"
            r"account lock(ed|out)|locked out|can'?t (get into|access) my account|"
            r"law enforcement|subpoena|legal request|legal (case|review|matter)|compliance (complaint|case|review)|"
            r"my\s+(kyc|aml)|(kyc|aml)\s+(status|rejected|pending|failed|stuck|review|issue|problem)|"
            r"(rejected|pending|failed|stuck).{0,20}\bkyc\b)\b",
            re.I,
        ),
        "Compliance/Legal",
        "Security, KYC, compliance, or legal escalation",
    ),
    (
        re.compile(
            r"\b(bug report|report a bug|login (error|problem|fails?)|"
            r"(can'?t|cannot|unable to) (log ?in|sign ?in)|password reset|reset my password|"
            r"api (error|failure|returns?)|websocket.{0,25}(error|fail\w*|drop\w*|disconnect\w*)|"
            r"app (crash\w*|freez\w*|not working|broken)|server error|500 error|404 error|"
            r"keeps? (crashing|failing|disconnecting|freezing))\b",
            re.I,
        ),
        "Technical/Platform",
        "Technical or platform issue reported by user",
    ),
    (
        re.compile(
            r"\b(enterprise (plan|pricing|account)|price quote|custom quote|partnership|"
            r"institutional account|commercial plan|sales team|otc (desk|settlement|dispute|quote))\b",
            re.I,
        ),
        "Business/Sales",
        "Business, enterprise, or sales inquiry",
    ),
    (
        re.compile(
            r"\b(talk to (a )?human|speak (to|with) (a )?human|human (agent|support|representative)|"
            r"real person|live agent|customer (care|support) agent|"
            r"connect me (to|with) (someone|support|an agent|human)|"
            r"(create|open|raise|file|submit|log) (a )?(support )?(ticket|query)|escalate)\b",
            re.I,
        ),
        "Trading Support",
        "User requested human support agent",
    ),
)

_REPLY_ESCALATION_RE = re.compile(
    r"(i am escalating this|escalat(?:e|ing|ed) (?:this )?to (?:the |our )?(?:inocys|inosis|support|team)|"
    r"i do not have that exact detail|i don'?t have that exact detail|"
    r"connect you with (?:the |our )?(?:inocys|inosis|support|right) (?:support|team)|"
    r"reach out to (?:the |our )?(?:inocys|inosis) support|"
    r"contact (?:the |our )?(?:inocys|inosis) support|contact our support team|"
    r"forward(?:ed|ing)? (?:this |your )?(?:query|request|issue|case) to (?:our |the )?(?:support|team)|"
    r"transfer(?:red|ring)? (?:this |your )?(?:query|request|issue|case) to|"
    r"(?:i'?ve|i have) transferred (?:your |this )?(?:query|request|issue|case)|"
    r"pass(?:ed|ing) (?:it|this|your query|your issue) to (?:our |the )?(?:support |right )?team|"
    r"hand(?:ed|ing) (?:it|this|your query) over to (?:our |the )?(?:support |human )?team|"
    r"they'?ll pick it up from here|"
    r"(?:cannot|can'?t|unable to|don'?t have access to) (?:check|access|look up|view) your account)",
    re.I,
)


def detect_reply_needs_escalation(reply_text: str) -> bool:
    """Return True when the LLM itself states it lacks info or is escalating to human support."""
    if not reply_text:
        return False
    return bool(_REPLY_ESCALATION_RE.search(reply_text))


_FUZZY_ESCALATION_TERMS: dict[str, tuple[str, str]] = {
    "subpoena": ("Compliance/Legal", "Security, compliance, or legal escalation"),
    "unauthorized": ("Compliance/Legal", "Security, compliance, or legal escalation"),
    "scammed": ("Compliance/Legal", "Security, compliance, or legal escalation"),
    "hacked": ("Compliance/Legal", "Security, compliance, or legal escalation"),
    "uncredited": ("Trading Support", "Account deposit/withdrawal recovery issue"),
    "escalate": ("Trading Support", "User requested human support agent"),
}

_FUZZY_PAIR_TRIGGERS: tuple[tuple[str, str, str, str], ...] = (
    ("withdrawal", "stuck", "Trading Support", "Account deposit/withdrawal recovery issue"),
    ("deposit", "missing", "Trading Support", "Account deposit/withdrawal recovery issue"),
    ("funds", "missing", "Trading Support", "Account deposit/withdrawal recovery issue"),
    ("account", "locked", "Compliance/Legal", "Security, compliance, or legal escalation"),
)


def _format_source_label(source_file: str) -> str:
    """Turn internal filename like 'refund_policy.md' into a clean label 'Refund Policy'."""
    stem = source_file.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if stem.lower().endswith(".md"):
        stem = stem[:-3]
    return stem.replace("_", " ").replace("-", " ").strip().title()


def detect_escalation_intent(text: str) -> tuple[str, str] | None:
    """Return (team, reason) using regex paraphrases + fuzzy typo matching."""
    raw = text or ""
    for pat, team, reason in _ESCALATION_PATTERNS:
        if pat.search(raw):
            return team, reason

    tokens = re.findall(r"[a-z]{4,}", raw.casefold())
    if not tokens:
        return None
    vocab = list(_FUZZY_ESCALATION_TERMS.keys())
    for tok in tokens:
        if len(tok) >= 5:
            matches = difflib.get_close_matches(tok, vocab, n=1, cutoff=0.78)
            if matches:
                return _FUZZY_ESCALATION_TERMS[matches[0]]

    for w1, w2, team, reason in _FUZZY_PAIR_TRIGGERS:
        has_w1 = any(difflib.get_close_matches(t, [w1], n=1, cutoff=0.80) for t in tokens)
        has_w2 = any(difflib.get_close_matches(t, [w2], n=1, cutoff=0.80) for t in tokens)
        if has_w1 and has_w2:
            return team, reason
    return None


class DialogEngine:
    """Conversation core: grounding, session state, streaming text turns (zero HTTP/audio deps)."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        actions: ActionRegistry,
        sessions: SessionStore,
        behavior: AppBehaviorConfig,
    ) -> None:
        self._llm = llm
        self._actions = actions
        self._sessions = sessions
        self._behavior = behavior
        # Short-TTL exact-match FAQ response cache: (lang, norm_q) -> (reply, sources, expires_at)
        self._faq_cache: dict[tuple[str, str], tuple[str, list[str], float]] = {}
        self._last_sources: dict[str, list[str]] = {}
        self._last_ticket: dict[str, dict[str, Any] | None] = {}

    def get_last_sources(self, session_id: str) -> list[str]:
        return list(self._last_sources.get(session_id, []))

    def get_last_ticket(self, session_id: str) -> dict[str, Any] | None:
        return self._last_ticket.get(session_id)

    @staticmethod
    def _is_cacheable_faq(clean_user: str, history: list[dict[str, str]]) -> bool:
        if history:
            return False
        if len(clean_user) > 180 or _USER_SPECIFIC_RE.search(clean_user):
            return False
        return True

    @staticmethod
    def _normalize_faq_key(language_code: str, text: str) -> tuple[str, str]:
        norm = re.sub(r"[^a-z0-9\u0900-\u0d7f]+", " ", text.casefold()).strip()
        return (normalize_language_code(language_code), norm)

    async def stream_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        user_id: int | None = None,
        language_code: str | None = None,
        system_prompt_override: str | None = None,
        db: Any = None,
    ) -> AsyncIterator[str]:
        self._last_ticket[session_id] = None
        state = await self._sessions.get(session_id)
        if state is None:
            state = SessionState(
                session_id=session_id,
                language_code=language_code or self._behavior.sarvam.default_language,
            )
        elif language_code:
            state.language_code = language_code

        clean_user = redact_pii(user_text.strip())
        ctx = ActionContext(
            session_id=session_id,
            user_id=user_id,
            language_code=state.language_code,
        )

        max_msgs = self._behavior.session.max_history_turns * 2
        history = state.history[-max_msgs:]

        # Check FAQ cache before RAG/LLM for clean, non-user-specific first-turn questions
        cacheable = self._is_cacheable_faq(clean_user, history)
        cache_key = self._normalize_faq_key(state.language_code, clean_user)
        if cacheable and cache_key in self._faq_cache:
            cached_reply, cached_sources, exp = self._faq_cache[cache_key]
            if time.monotonic() < exp:
                self._last_sources[session_id] = list(cached_sources)
                yield cached_reply
                state.history.append({"role": "user", "content": clean_user})
                state.history.append({"role": "assistant", "content": cached_reply})
                state.history = state.history[-max_msgs:]
                await self._sessions.save(state, ttl_seconds=self._behavior.session.ttl_seconds)
                return
            self._faq_cache.pop(cache_key, None)

        # Phase 1 deterministic RAG lookup via ActionRegistry
        rag_res = await self._actions.run("knowledge_query", ctx, query=clean_user)
        context_block = (rag_res.data or {}).get("context", "") if rag_res.ok else ""
        raw_chunks = (rag_res.data or {}).get("chunks", []) if rag_res.ok else []
        source_labels: list[str] = []
        for ch in raw_chunks:
            lbl = _format_source_label(str(ch.get("source") or ""))
            if lbl and lbl not in source_labels:
                source_labels.append(lbl)
        self._last_sources[session_id] = source_labels[:3]

        sys_prompt = system_prompt_override or render_system_prompt(
            state.language_code,
            context_block=context_block,
        )

        messages = [
            {"role": "system", "content": sys_prompt},
            *history,
            {"role": "user", "content": clean_user},
        ]

        sanitized_chunks: list[str] = []
        buf = ""
        first_chunk = True

        def _emit_sanitized(raw_seg: str) -> str:
            nonlocal first_chunk
            clean_seg = sanitize_assistant_output(raw_seg, system_prompt=sys_prompt)
            sanitized_chunks.append(clean_seg)
            out = clean_seg if first_chunk else f" {clean_seg}"
            first_chunk = False
            return out

        # Bounded LLM tool-calling loop (max 3 rounds) ONLY when query signals account/order/ticket intent
        # (avoids slow non-streaming tool schemas + TPM exhaustion on ordinary FAQ/educational turns)
        callable_tools = [
            t for t in self._actions.to_llm_tools() if t.get("function", {}).get("name") != "knowledge_query"
        ]
        tool_messages: list[dict[str, Any]] = list(messages)
        tool_reply: str | None = None
        used_tools = False
        if callable_tools and _TOOL_INTENT_RE.search(clean_user):
            for _round in range(3):
                tool_resp = await self._llm.chat_with_tools(tool_messages, tools=callable_tools)
                if tool_resp is None:
                    break
                calls = tool_resp.get("tool_calls") or []
                if not calls:
                    candidate = (tool_resp.get("content") or "").strip()
                    if candidate:
                        tool_reply = candidate
                    break
                used_tools = True
                tool_messages.append(
                    {
                        "role": "assistant",
                        "content": tool_resp.get("content") or "",
                        "tool_calls": [
                            {
                                "id": c.get("id") or f"call_{_round}",
                                "type": "function",
                                "function": {
                                    "name": c.get("name", ""),
                                    "arguments": c.get("arguments", "{}")
                                    if isinstance(c.get("arguments"), str)
                                    else json.dumps(c.get("arguments", {})),
                                },
                            }
                            for c in calls
                        ],
                    }
                )
                for c in calls:
                    raw_args = c.get("arguments", "{}")
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                        if not isinstance(parsed_args, dict):
                            parsed_args = {}
                    except (json.JSONDecodeError, TypeError) as exc:
                        logger.warning(
                            "Malformed tool arguments from LLM for tool=%s: %s",
                            c.get("name", ""),
                            exc,
                        )
                        parsed_args = {}
                    action_res = await self.dispatch_tool_call(
                        name=c.get("name", ""),
                        arguments=parsed_args,
                        session_id=session_id,
                        user_id=user_id,
                        language_code=state.language_code,
                        db=db,
                    )
                    if c.get("name") == "create_ticket" and action_res.ok and isinstance(action_res.data, dict):
                        self._last_ticket[session_id] = {
                            "ticket_id": action_res.data.get("ticket_id"),
                            "team": action_res.data.get("team", "Trading Support"),
                            "reason": str(parsed_args.get("reason") or "Escalated by assistant"),
                        }
                    tool_payload = (
                        {"ok": True, "data": action_res.data}
                        if action_res.ok
                        else {"ok": False, "error": action_res.error or "Action failed"}
                    )
                    tool_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": c.get("id") or f"call_{_round}",
                            "content": json.dumps(tool_payload),
                        }
                    )
            else:
                # Reached max 3 tool rounds — produce final answer without tools
                final_txt = (await self._llm.chat(tool_messages)).strip()
                if final_txt:
                    tool_reply = final_txt

        if tool_reply:
            buf = tool_reply
            while True:
                m = _SENTENCE_SPLIT_RE.search(buf)
                if not m:
                    break
                end = m.end(1)
                seg = buf[:end].strip()
                buf = buf[end:].lstrip()
                if seg:
                    yield _emit_sanitized(seg)
            if buf.strip():
                yield _emit_sanitized(buf.strip())
        else:
            async for delta in self._llm.stream(messages):
                buf += delta
                while True:
                    m = _SENTENCE_SPLIT_RE.search(buf)
                    if not m:
                        break
                    end = m.end(1)
                    seg = buf[:end].strip()
                    buf = buf[end:].lstrip()
                    if seg:
                        yield _emit_sanitized(seg)

            rem = buf.strip()
            if rem:
                yield _emit_sanitized(rem)

        assistant_text = " ".join(sanitized_chunks).strip()
        if assistant_text:
            if cacheable and not used_tools and not detect_reply_needs_escalation(assistant_text):
                if len(self._faq_cache) >= 128:
                    self._faq_cache.pop(next(iter(self._faq_cache)))
                self._faq_cache[cache_key] = (
                    assistant_text,
                    list(self._last_sources.get(session_id, [])),
                    time.monotonic() + 120.0,
                )
            state.history.append({"role": "user", "content": clean_user})
            state.history.append({"role": "assistant", "content": assistant_text})
            state.history = state.history[-max_msgs:]
            await self._sessions.save(state, ttl_seconds=self._behavior.session.ttl_seconds)

    async def create_escalation_ticket(
        self,
        *,
        session_id: str,
        user_text: str,
        reason: str,
        team: str | None = None,
        user_id: int | None = None,
        language_code: str = "en-IN",
        db: Any = None,
    ) -> dict[str, Any]:
        """Create a support ticket + handoff record for human escalation."""
        from app.services.ticket_service import classify_ticket_team

        resolved_team = team or classify_ticket_team(user_text, reason)
        ctx = ActionContext(
            session_id=session_id,
            user_id=user_id,
            language_code=normalize_language_code(language_code),
            extra={"db": db} if db is not None else {},
        )
        ticket_id = None
        if db is not None and user_id is not None:
            t_res = await self._actions.run(
                "create_ticket",
                ctx,
                question=redact_pii(user_text.strip()),
                reason=reason,
                team=resolved_team,
            )
            if t_res.ok and isinstance(t_res.data, dict):
                ticket_id = t_res.data.get("ticket_id")
                resolved_team = t_res.data.get("team", resolved_team)
        await self._actions.run("handoff_to_human", ctx, reason=reason, team=resolved_team)
        return {
            "escalated": True,
            "ticket_id": ticket_id,
            "team": resolved_team,
            "reason": reason,
        }

    async def check_and_escalate(
        self,
        *,
        session_id: str,
        user_text: str,
        user_id: int | None = None,
        language_code: str = "en-IN",
        db: Any = None,
    ) -> dict[str, Any] | None:
        """Phase 2 action dispatch: run create_ticket + handoff_to_human when escalation triggers."""
        hit = detect_escalation_intent(user_text)
        if hit is None:
            return None
        team, reason = hit
        return await self.create_escalation_ticket(
            session_id=session_id,
            user_text=user_text,
            reason=reason,
            team=team,
            user_id=user_id,
            language_code=language_code,
            db=db,
        )

    async def set_language(self, *, session_id: str, language_code: str) -> str:
        """Persist confirmed active language in SessionStore."""
        norm = normalize_language_code(language_code)
        state = await self._sessions.get(session_id) or SessionState(session_id=session_id)
        state.language_code = norm
        await self._sessions.save(state, ttl_seconds=self._behavior.session.ttl_seconds)
        return norm

    async def dispatch_tool_call(
        self,
        *,
        name: str,
        arguments: dict,
        session_id: str,
        user_id: int | None = None,
        language_code: str = "en-IN",
        db: Any = None,
    ) -> ActionResult:
        """Phase 2 tool-call dispatcher routing LLM tool calls through ActionRegistry."""
        ctx = ActionContext(
            session_id=session_id,
            user_id=user_id,
            language_code=normalize_language_code(language_code),
            extra={"db": db} if db is not None else {},
        )
        return await self._actions.run(name, ctx, **(arguments or {}))
