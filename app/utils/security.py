"""
app/utils/security.py – PII redaction, input validation, and rate limiting.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.config import get_settings

# ── PII Redaction Patterns ────────────────────────────────────────────────────

# Email addresses
_EMAIL_RE = re.compile(
    r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b"
)

# Credit / debit card numbers (13-19 digits, optionally separated by space or dash)
_CARD_RE = re.compile(
    r"\b(?:\d[ -]*?){13,19}\b"
)

# Phone numbers (international, US, Indian 10-digit mobile, etc.)
# Matches e.g. +91 98765 43210, (555) 123-4567, 555-123-4567, +1-800-555-0199, 9876543210
_PHONE_RE = re.compile(
    r"(?:(?:\+|00)\d{1,3}[\s.-]?)?(?:\(?\d{3,5}\)?[\s.-]?)?\d{3,5}[\s.-]?\d{4,5}\b"
)


def redact_pii(text: str) -> str:
    """
    Redact obvious PII (cards, emails, phone numbers) before sending text to an LLM.
    Order matters: cards first (13-19 digits), then emails, then phone numbers.
    """
    if not text:
        return text

    redacted = _CARD_RE.sub("[REDACTED_CARD]", text)
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", redacted)

    def _replace_phone(match: re.Match[str]) -> str:
        digits_only = re.sub(r"\D", "", match.group(0))
        # Avoid redacting short numbers like years (2024) or times (10:30)
        if len(digits_only) >= 7:
            return "[REDACTED_PHONE]"
        return match.group(0)

    redacted = _PHONE_RE.sub(_replace_phone, redacted)
    return redacted


def validate_llm_input(text: str, max_chars: int) -> str:
    """Ensure user text is non-empty and within configured character limits."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Input text cannot be empty.")
    if len(cleaned) > max_chars:
        raise ValueError(
            f"Input text too long ({len(cleaned)} chars). Max allowed: {max_chars}."
        )
    return cleaned


# ── In-Memory Sliding Window Rate Limiter ─────────────────────────────────────

class SlidingWindowRateLimiter:
    """Simple per-key (IP) sliding-window rate limiter (requests per 60 seconds)."""

    def __init__(self, window_seconds: int = 60) -> None:
        self._window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int) -> bool:
        now = time.monotonic()
        cutoff = now - self._window
        q = self._hits[key]
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True

    def reset(self) -> None:
        self._hits.clear()


rate_limiter = SlidingWindowRateLimiter(window_seconds=60)


async def enforce_rate_limit(request: Request) -> None:
    """FastAPI dependency that enforces RATE_LIMIT_RPM per client IP."""
    settings = get_settings()
    client_ip = request.client.host if request.client else "unknown"
    if not rate_limiter.allow(client_ip, settings.rate_limit_rpm):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please slow down and try again shortly.",
        )
