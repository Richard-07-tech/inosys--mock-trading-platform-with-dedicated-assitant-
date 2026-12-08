"""
tests/test_llm.py – Unit & integration tests for the LLM module, fallbacks,
PII redaction, session history trimming, and live barge-in cancellation.
All external API calls are mocked.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import openai
import pytest

from app.llm import (
    CerebrasProvider,
    FallbackLLMProvider,
    GroqProvider,
    LLMAuthError,
    LLMNetworkError,
    LLMProvider,
    LLMRateLimitError,
    LLMTimeoutError,
    OllamaProvider,
)
from app.services.assistant_service import ConversationSession
from app.utils.security import SlidingWindowRateLimiter, redact_pii, validate_llm_input


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_req() -> httpx.Request:
    return httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


def _make_resp(status_code: int) -> httpx.Response:
    return httpx.Response(status_code, request=_make_req())


class DummyLLM(LLMProvider):
    """Configurable in-memory LLM stub for testing fallbacks and sessions."""

    def __init__(self, name: str, tokens: list[str] | None = None, exc: Exception | None = None):
        self._name = name
        self._tokens = tokens or ["Hello", " there!"]
        self._exc = exc
        self.seen_messages: list[list[dict[str, str]]] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def default_model(self) -> str:
        return f"{self._name}-model"

    async def chat(self, messages, *, model=None, temperature=0.6, max_tokens=512) -> str:
        self.seen_messages.append(messages)
        if self._exc:
            raise self._exc
        return "".join(self._tokens)

    async def stream(self, messages, *, model=None, temperature=0.6, max_tokens=512):
        self.seen_messages.append(messages)
        if self._exc:
            raise self._exc
        for tok in self._tokens:
            await asyncio.sleep(0)
            yield tok


# ── GroqProvider tests (mocking AsyncOpenAI) ──────────────────────────────────

class TestGroqProvider:
    @pytest.mark.asyncio
    async def test_stream_success(self):
        provider = GroqProvider(api_key="gsk_test_key")

        chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Hi "))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="there!"))]),
        ]

        async def fake_stream():
            for c in chunks:
                yield c

        provider._client.chat.completions.create = AsyncMock(return_value=fake_stream())

        out = []
        async for tok in provider.stream([{"role": "user", "content": "hello"}]):
            out.append(tok)

        assert "".join(out) == "Hi there!"

    @pytest.mark.asyncio
    async def test_auth_error_translated(self):
        provider = GroqProvider(api_key="gsk_bad")
        err = openai.AuthenticationError("bad key", response=_make_resp(401), body=None)
        provider._client.chat.completions.create = AsyncMock(side_effect=err)

        with pytest.raises(LLMAuthError):
            await provider.chat([{"role": "user", "content": "hi"}])

    @pytest.mark.asyncio
    async def test_rate_limit_translated(self):
        provider = GroqProvider(api_key="gsk_test")
        err = openai.RateLimitError("429", response=_make_resp(429), body=None)
        provider._client.chat.completions.create = AsyncMock(side_effect=err)

        with pytest.raises(LLMRateLimitError):
            await provider.chat([{"role": "user", "content": "hi"}])

    @pytest.mark.asyncio
    async def test_timeout_translated(self):
        provider = GroqProvider(api_key="gsk_test")
        err = openai.APITimeoutError(request=_make_req())
        provider._client.chat.completions.create = AsyncMock(side_effect=err)

        with pytest.raises(LLMTimeoutError):
            await provider.chat([{"role": "user", "content": "hi"}])

    @pytest.mark.asyncio
    async def test_network_drop_translated(self):
        provider = GroqProvider(api_key="gsk_test")
        err = openai.APIConnectionError(request=_make_req())
        provider._client.chat.completions.create = AsyncMock(side_effect=err)

        with pytest.raises(LLMNetworkError):
            await provider.chat([{"role": "user", "content": "hi"}])


# ── FallbackLLMProvider tests ─────────────────────────────────────────────────

class TestFallbackProvider:
    @pytest.mark.asyncio
    async def test_switches_on_429_and_timeout(self):
        groq = DummyLLM("groq", exc=LLMRateLimitError("429"))
        cerebras = DummyLLM("cerebras", exc=LLMTimeoutError("timeout"))
        ollama = DummyLLM("ollama", tokens=["Local ", "reply."])

        fb = FallbackLLMProvider([groq, cerebras, ollama])
        tokens = [t async for t in fb.stream([{"role": "user", "content": "ping"}])]

        assert "".join(tokens) == "Local reply."
        assert fb.last_used_provider == "ollama"

    @pytest.mark.asyncio
    async def test_chat_failover_logs_provider(self, caplog):
        groq = DummyLLM("groq", exc=LLMRateLimitError("429"))
        cerebras = DummyLLM("cerebras", tokens=["Cerebras ok"])

        fb = FallbackLLMProvider([groq, cerebras])
        with caplog.at_level("INFO"):
            reply = await fb.chat([{"role": "user", "content": "hi"}])

        assert reply == "Cerebras ok"
        assert fb.last_used_provider == "cerebras"
        assert "provider=cerebras" in caplog.text

    @pytest.mark.asyncio
    async def test_auth_error_does_not_failover(self):
        groq = DummyLLM("groq", exc=LLMAuthError("bad key"))
        cerebras = DummyLLM("cerebras", tokens=["should not run"])

        fb = FallbackLLMProvider([groq, cerebras])
        with pytest.raises(LLMAuthError):
            await fb.chat([{"role": "user", "content": "hi"}])


# ── Security & PII redaction tests ────────────────────────────────────────────

class TestSecurity:
    def test_redact_pii(self):
        raw = "Call me at +91 98765 43210 or email alice@example.com, card 4111-1111-1111-1111."
        cleaned = redact_pii(raw)
        assert "98765" not in cleaned
        assert "alice@example.com" not in cleaned
        assert "4111" not in cleaned
        assert "[REDACTED_PHONE]" in cleaned
        assert "[REDACTED_EMAIL]" in cleaned
        assert "[REDACTED_CARD]" in cleaned

    def test_validate_llm_input_size(self):
        with pytest.raises(ValueError, match="empty"):
            validate_llm_input("   ", 100)
        with pytest.raises(ValueError, match="too long"):
            validate_llm_input("x" * 101, 100)
        assert validate_llm_input("  hello  ", 100) == "hello"

    def test_rate_limiter(self):
        rl = SlidingWindowRateLimiter(window_seconds=60)
        assert rl.allow("1.2.3.4", 2) is True
        assert rl.allow("1.2.3.4", 2) is True
        assert rl.allow("1.2.3.4", 2) is False
        assert rl.allow("5.6.7.8", 2) is True


# ── ConversationSession history & cancellation tests ──────────────────────────

class TestConversationSession:
    @pytest.mark.asyncio
    async def test_history_trimmed_to_max_turns(self):
        llm = DummyLLM("groq", tokens=["ok"])
        session = ConversationSession(llm, max_turns=3)

        for i in range(5):
            _ = [t async for t in session.stream_reply(f"turn {i}")]

        # 3 turns = 6 messages (user + assistant * 3)
        assert len(session.history) == 6
        assert session.history[0]["content"] == "turn 2"

    @pytest.mark.asyncio
    async def test_pii_redacted_before_llm(self):
        llm = DummyLLM("groq", tokens=["noted"])
        session = ConversationSession(llm)
        _ = [t async for t in session.stream_reply("My email is bob@test.org")]

        sent_user_msg = llm.seen_messages[0][-1]["content"]
        assert "bob@test.org" not in sent_user_msg
        assert "[REDACTED_EMAIL]" in sent_user_msg

    @pytest.mark.asyncio
    async def test_cancellation_rolls_back_turn(self):
        class SlowLLM(DummyLLM):
            async def stream(self, messages, *, model=None, temperature=0.6, max_tokens=512):
                yield "part1"
                await asyncio.sleep(5)
                yield "part2"

        session = ConversationSession(SlowLLM("groq"))

        async def consume():
            async for _ in session.stream_reply("interrupt me"):
                pass

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert session.history == []


class TestServiceUnavailableFailover:
    def test_openai_503_translates_to_retryable_network_error(self):
        import httpx
        import openai
        from app.llm.base import LLMNetworkError
        from app.llm.openai_compat import _translate_openai_error

        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        resp = httpx.Response(503, request=req)
        err = openai.InternalServerError("Service Unavailable", response=resp, body=None)
        translated = _translate_openai_error("groq", err)
        assert isinstance(translated, LLMNetworkError)

    @pytest.mark.asyncio
    async def test_fallback_switches_to_sarvam_on_429_and_503(self):
        from app.llm.base import LLMNetworkError, LLMRateLimitError
        from app.llm.fallback import FallbackLLMProvider

        groq_429 = DummyLLM("groq", exc=LLMRateLimitError("[groq] Rate limit exceeded"))
        sarvam_ok = DummyLLM("sarvam", tokens=["sarvam-ok"])
        fb = FallbackLLMProvider([groq_429, sarvam_ok])
        assert await fb.chat([{"role": "user", "content": "hi"}]) == "sarvam-ok"
        assert fb.last_used_provider == "sarvam"

        groq_503 = DummyLLM("groq", exc=LLMNetworkError("[groq] Upstream service unavailable (HTTP 503)"))
        fb2 = FallbackLLMProvider([groq_503, sarvam_ok])
        assert await fb2.chat([{"role": "user", "content": "hi"}]) == "sarvam-ok"
        assert fb2.last_used_provider == "sarvam"
