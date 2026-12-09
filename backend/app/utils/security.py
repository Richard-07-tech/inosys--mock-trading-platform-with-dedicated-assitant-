"""
app/utils/security.py – Shared input normalization, allow-lists, PII/secrets redaction,
and sliding-window rate limiting.
"""

from __future__ import annotations

import ipaddress
import re
import time
import unicodedata
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.config import get_settings

# ── Server-side Allow-Lists ───────────────────────────────────────────────────

_CURATED_BASES: tuple[str, ...] = (
    "BTC",
    "ETH",
    "SOL",
    "BNB",
    "XRP",
    "DOGE",
    "ADA",
    "TRX",
    "AVAX",
    "LINK",
    "DOT",
    "LTC",
    "NEAR",
    "UNI",
    "AAVE",
    "SHIB",
    "USDC",
    "BCH",
    "XLM",
    "ATOM",
)
ALLOWED_TERMINAL_PAIRS: frozenset[str] = frozenset(
    {f"{base}/USDT" for base in _CURATED_BASES} | {f"{base}/INR" for base in _CURATED_BASES}
)
ALLOWED_TIMEFRAMES: frozenset[str] = frozenset({"1m", "5m", "15m", "1h", "4h", "1D", "1W"})
ALLOWED_CHART_TYPES: frozenset[str] = frozenset({"candlestick", "line"})
ALLOWED_INDICATORS: frozenset[str] = frozenset({"MA", "EMA", "RSI", "VOLUME"})
ALLOWED_LIVE_ENCODINGS: frozenset[str] = frozenset({"linear16", "opus", "flac", "mulaw", "alaw"})

# ── Text Normalization ────────────────────────────────────────────────────────

# Zero-width, BOM, and bidirectional override characters
_INVISIBLE_BIDI_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u061c]")
_MULTI_SPACE_RE = re.compile(r"[^\S\n]{2,}")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def normalize_text(
    text: str,
    *,
    max_chars: int | None = None,
    allow_newlines: bool = True,
) -> str:
    """
    Safely normalize untrusted text:
      1. NFKC Unicode normalization
      2. Strip null bytes, ASCII control chars, zero-width & bidi-override chars
      3. Collapse abusive whitespace
      4. Enforce max_chars after normalization (if provided)
    """
    if not isinstance(text, str):
        raise ValueError("Input must be a string.")

    norm = unicodedata.normalize("NFKC", text)
    norm = _INVISIBLE_BIDI_RE.sub("", norm)

    cleaned_chars: list[str] = []
    for ch in norm:
        code = ord(ch)
        if code == 0:
            continue
        if ch == "\n" and allow_newlines:
            cleaned_chars.append(ch)
        elif ch == "\t":
            cleaned_chars.append(" ")
        elif code < 32 or code == 127:
            continue
        else:
            cleaned_chars.append(ch)

    norm = "".join(cleaned_chars)
    if allow_newlines:
        norm = _MULTI_SPACE_RE.sub(" ", norm)
        norm = _MULTI_NEWLINE_RE.sub("\n\n", norm)
    else:
        norm = re.sub(r"\s+", " ", norm)

    norm = norm.strip()
    if max_chars is not None and len(norm) > max_chars:
        raise ValueError(f"Input text too long ({len(norm)} chars). Max allowed: {max_chars}.")
    return norm


def sanitize_header_value(value: str) -> str:
    """Strip CR/LF and control characters to prevent HTTP header injection."""
    return re.sub(r"[\r\n\x00-\x1f\x7f]+", "", str(value or "")).strip()


# ── Secrets & PII Redaction Patterns ──────────────────────────────────────────

# Private key PEM blocks
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.IGNORECASE,
)

# Bearer tokens & JWTs
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{10,}\b", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")

# Common API key / token prefixes
_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9]{16,}|dg_[A-Za-z0-9_-]{16,}|"
    r"ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}|AIza[0-9A-Za-z_-]{30,}|"
    r"AKIA[0-9A-Z]{16})\b"
)

# Credit / debit card candidate (13-19 digits with optional space/dash, validated via Luhn)
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")

# Email addresses
_EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")

# Indian PAN (AAAAA9999A), IFSC (AAAA0AAAAAA), Aadhaar (12 digits starting 2-9)
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
_AADHAAR_RE = re.compile(r"(?<![\d-])[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}(?![\d-])")

# UPI IDs (e.g., rahul@okicici, name.pay@upi, user@ybl) — requires non-TLD handle
_UPI_RE = re.compile(
    r"\b[a-zA-Z0-9._-]{2,}@(?:upi|ybl|okhdfcbank|okaxis|okicici|oksbi|paytm|"
    r"apl|ibl|axl|sbi|hdfcbank|icici|kotak|axisbank|indus|federal|barodampay|"
    r"waaxis|wahdfcbank|waicici|wasbi|postbank|airtel|jio|slice|jupiteraxis|fbl)\b",
    re.IGNORECASE,
)

# IBAN
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")

# Crypto wallet addresses (EVM 0x..., BTC bc1..., BTC legacy 1.../3..., Solana-like base58)
_ETH_ADDR_RE = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
_BTC_BECH32_RE = re.compile(r"\bbc1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{25,87}\b", re.IGNORECASE)
_BTC_LEGACY_RE = re.compile(r"\b[13][a-km-zA-HJ-NP-Z1-9]{25,34}\b")
_SOL_ADDR_RE = re.compile(
    r"\b(?=[1-9A-HJ-NP-Za-km-z]{32,44}\b)(?=.*\d)(?=.*[A-Z])(?=.*[a-z])[1-9A-HJ-NP-Za-km-z]{32,44}\b"
)

# Phone numbers:
# 1) International with + or 00 prefix (e.g. +91 98765 43210, +1-800-555-0199)
# 2) Formatted phones with area code/dashes/spaces (e.g. (555) 123-4567, 555-123-4567)
# 3) Indian 10-digit mobile numbers starting with 6-9 (e.g. 9876543210 or 98765 43210)
_INTL_PHONE_RE = re.compile(r"(?:\+|00)\d{1,3}[\s.-]?(?:\(?\d{2,5}\)?[\s.-]?)?\d{3,5}[\s.-]?\d{4,5}\b")
_FORMATTED_PHONE_RE = re.compile(r"(?:\(\d{3,5}\)\s*\d{3,4}[\s.-]?\d{4}|\b\d{3}-\d{3}-\d{4}\b)")
_IN_MOBILE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")


def luhn_check(digits: str) -> bool:
    """Return True if the digit string passes the Luhn mod-10 checksum."""
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def redact_secrets(text: str) -> str:
    """Redact API keys, JWTs, Bearer tokens, and private key blocks."""
    if not text:
        return text
    redacted = _PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", text)
    redacted = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", redacted)
    redacted = _JWT_RE.sub("[REDACTED_JWT]", redacted)
    redacted = _API_KEY_RE.sub("[REDACTED_SECRET]", redacted)
    return redacted


def redact_pii(text: str) -> str:
    """
    Redact secrets and PII (cards with Luhn check, emails, Indian PAN/IFSC/Aadhaar/UPI,
    IBAN, crypto wallets, and phone numbers) before text leaves user control.
    """
    if not text:
        return text

    redacted = redact_secrets(text)

    # Cards (Luhn-verified only, so non-Luhn IDs/timestamps are preserved)
    def _replace_card(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        if luhn_check(digits):
            return "[REDACTED_CARD]"
        return match.group(0)

    redacted = _CARD_RE.sub(_replace_card, redacted)

    # Crypto wallets & IBAN (before phone/Aadhaar so hex/digits inside addresses aren't split)
    redacted = _ETH_ADDR_RE.sub("[REDACTED_WALLET]", redacted)
    redacted = _BTC_BECH32_RE.sub("[REDACTED_WALLET]", redacted)
    redacted = _BTC_LEGACY_RE.sub("[REDACTED_WALLET]", redacted)
    redacted = _SOL_ADDR_RE.sub("[REDACTED_WALLET]", redacted)
    redacted = _IBAN_RE.sub("[REDACTED_IBAN]", redacted)

    # Emails & UPI IDs
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", redacted)
    redacted = _UPI_RE.sub("[REDACTED_UPI]", redacted)

    # Indian IDs (PAN, IFSC, Aadhaar)
    redacted = _PAN_RE.sub("[REDACTED_PAN]", redacted)
    redacted = _IFSC_RE.sub("[REDACTED_IFSC]", redacted)
    redacted = _AADHAAR_RE.sub("[REDACTED_AADHAAR]", redacted)

    # Phone numbers (avoids formatted INR prices like 62,35,484 or dates like 2026-11-30)
    redacted = _INTL_PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    redacted = _FORMATTED_PHONE_RE.sub("[REDACTED_PHONE]", redacted)
    redacted = _IN_MOBILE_RE.sub("[REDACTED_PHONE]", redacted)

    return redacted


def validate_llm_input(text: str, max_chars: int) -> str:
    """Normalize and validate user text is non-empty and within configured character limits."""
    cleaned = normalize_text(text, max_chars=max_chars, allow_newlines=True)
    if not cleaned:
        raise ValueError("Input text cannot be empty.")
    return cleaned


# ── In-Memory Sliding Window Rate Limiter ─────────────────────────────────────


class SlidingWindowRateLimiter:
    """Per-key (IP/user) sliding-window rate limiter with idle-key pruning."""

    def __init__(self, window_seconds: int = 60, *, prune_interval: int = 100) -> None:
        self._window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._prune_interval = max(1, prune_interval)
        self._ops = 0

    def prune(self, now: float | None = None) -> int:
        """Remove idle keys whose latest hit has aged out of the sliding window."""
        cur = time.monotonic() if now is None else now
        cutoff = cur - self._window
        stale_keys = [k for k, q in self._hits.items() if not q or q[-1] < cutoff]
        for k in stale_keys:
            del self._hits[k]
        return len(stale_keys)

    def allow(self, key: str, limit: int) -> bool:
        now = time.monotonic()
        cutoff = now - self._window
        self._ops += 1
        if self._ops >= self._prune_interval or len(self._hits) > 1000:
            self._ops = 0
            self.prune(now)

        q = self._hits[key]
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True

    def reset(self) -> None:
        self._hits.clear()
        self._ops = 0


rate_limiter = SlidingWindowRateLimiter(window_seconds=60)


def _is_trusted_proxy(peer_ip: str, networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]) -> bool:
    if not networks or not peer_ip:
        return False
    try:
        addr = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def get_client_ip(request: Request) -> str:
    """Resolve client IP, trusting X-Forwarded-For only when the peer is a configured trusted proxy."""
    peer_ip = request.client.host if request.client else "unknown"
    settings = get_settings()
    networks = getattr(settings, "trusted_proxy_networks", ()) or ()
    if networks and _is_trusted_proxy(peer_ip, networks):
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            # Walk right-to-left skipping trusted proxy hops so client-injected headers can't spoof IPs
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            for hop in reversed(parts):
                if not _is_trusted_proxy(hop, networks):
                    return hop
            if parts:
                return parts[0]
    return peer_ip


async def enforce_rate_limit(request: Request) -> None:
    """FastAPI dependency that enforces RATE_LIMIT_RPM per client IP."""
    settings = get_settings()
    client_ip = get_client_ip(request)
    if not rate_limiter.allow(client_ip, settings.rate_limit_rpm):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please slow down and try again shortly.",
        )
