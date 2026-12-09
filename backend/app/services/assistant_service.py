"""
app/services/assistant_service.py – Voice assistant orchestration over LLMProvider.

Handles:
- Spoken-friendly system prompt (domain knowledge loaded from docs/assistant/)
- Per-session conversation history trimmed to the last N turns (~10)
- PII redaction & input size validation before calling the LLM
- Clean cancellation support when the user interrupts mid-stream
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any, AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.base import LLMProvider
from app.services.assistant_policy import build_assistant_system_prompt
from app.services.escalation_service import EscalationResult, evaluate_and_respond, has_disclaimer_caveat
from app.utils.logger import get_logger
from app.utils.security import redact_pii, validate_llm_input

logger = get_logger(__name__)


@lru_cache(maxsize=1)
def get_voice_system_prompt() -> str:
    """Build and cache the base voice system prompt lazily on first use (never at import time)."""
    prompt = build_assistant_system_prompt()
    logger.info("VAULT system prompt loaded (%d chars)", len(prompt))
    return prompt


class ConversationSession:
    """Maintains trimmed turn history for a single voice/chat session."""

    def __init__(
        self,
        llm: LLMProvider,
        *,
        max_turns: int = 10,
        max_input_chars: int = 4000,
        max_tokens: int = 512,
        system_prompt: str | None = None,
        retriever: Any | None = None,
    ) -> None:
        self._llm = llm
        self._max_turns = max_turns
        self._max_input_chars = max_input_chars
        self._max_tokens = max_tokens
        self._system_prompt = system_prompt if system_prompt is not None else get_voice_system_prompt()
        self._retriever = retriever
        # Stores alternating {"role": "user"|"assistant", "content": "..."}
        self._history: list[dict[str, str]] = []
        # Track once-per-session market/demo disclaimer delivery (P0-3)
        self._disclaimer_shown: bool = False

    @property
    def disclaimer_shown(self) -> bool:
        return self._disclaimer_shown

    def set_disclaimer_shown(self, shown: bool) -> None:
        self._disclaimer_shown = bool(shown)

    @property
    def history(self) -> list[dict[str, str]]:
        return list(self._history)

    def load_history(self, messages: list[dict[str, str]]) -> None:
        """Seed prior validated turns for an isolated session."""
        self._history = [
            {"role": m["role"], "content": str(m["content"])}
            for m in messages
            if m.get("role") in ("user", "assistant") and m.get("content")
        ]
        if any(m["role"] == "assistant" and has_disclaimer_caveat(m["content"]) for m in self._history):
            self._disclaimer_shown = True
        self._trim_history()

    def _trim_history(self) -> None:
        """Keep only the last max_turns user+assistant pairs (2 * max_turns messages)."""
        max_messages = self._max_turns * 2
        if len(self._history) > max_messages:
            self._history = self._history[-max_messages:]

    def _build_messages(self) -> list[dict[str, str]]:
        return [{"role": "system", "content": self._system_prompt}, *self._history]

    async def stream_reply(self, raw_user_text: str) -> AsyncIterator[str]:
        """
        Validate, redact PII, append user turn, and stream assistant tokens.
        If cancelled mid-stream, rolls back the unanswered user turn cleanly.
        """
        validated = validate_llm_input(raw_user_text, self._max_input_chars)
        safe_text = redact_pii(validated)

        self._history.append({"role": "user", "content": safe_text})
        self._trim_history()

        messages = self._build_messages()
        collected: list[str] = []

        try:
            async for token in self._llm.stream(
                messages,
                max_tokens=self._max_tokens,
            ):
                collected.append(token)
                yield token
        except asyncio.CancelledError:
            logger.info("LLM stream cancelled (user interrupted)")
            # Remove unanswered user turn so history stays alternating/clean
            if self._history and self._history[-1]["role"] == "user":
                self._history.pop()
            raise
        except Exception:
            if self._history and self._history[-1]["role"] == "user":
                self._history.pop()
            raise

        full_reply = "".join(collected).strip()
        if full_reply:
            self._history.append({"role": "assistant", "content": full_reply})
            self._trim_history()

    async def evaluate_reply(
        self,
        raw_user_text: str,
        *,
        db: AsyncSession | None = None,
        user_id: int | None = None,
    ) -> EscalationResult:
        """
        Structured escalation-aware reply:
        - Redacts PII & validates length
        - Uses LLM JSON decision {can_answer, answer, reason}
        - Creates a ticket if unanswerable/out-of-scope/failed
        - Keeps trimmed 10-turn history
        """
        validated = validate_llm_input(raw_user_text, self._max_input_chars)
        safe_text = redact_pii(validated)

        self._history.append({"role": "user", "content": safe_text})
        self._trim_history()

        try:
            result = await evaluate_and_respond(
                llm=self._llm,
                history_messages=list(self._history),
                user_text=safe_text,
                db=db,
                user_id=user_id,
                max_tokens=self._max_tokens,
                retriever=self._retriever,
                disclaimer_already_shown=self._disclaimer_shown,
            )
        except asyncio.CancelledError:
            logger.info("Escalation evaluation cancelled (user interrupted)")
            if self._history and self._history[-1]["role"] == "user":
                self._history.pop()
            raise
        except Exception:
            if self._history and self._history[-1]["role"] == "user":
                self._history.pop()
            raise

        if result.contains_advice and has_disclaimer_caveat(result.spoken_response):
            self._disclaimer_shown = True

        self._history.append({"role": "assistant", "content": result.spoken_response})
        self._trim_history()
        return result
