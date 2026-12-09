"""Tests for P0-2 Step 3: parallel streaming answer + fast classifier, late pivot, barge-in, and security."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import AsyncIterator

import pytest
from starlette.websockets import WebSocketState

from app.llm.base import LLMProvider
from app.rag.retriever import KnowledgeRetriever
from app.services import live_service, live_streaming
from app.services.assistant_policy import PROMPT_CANARY


class _FakeStreamingLLM(LLMProvider):
    """Programmable LLMProvider supporting both streaming tokens and fast classifier chat."""

    def __init__(
        self,
        *,
        tokens: list[str],
        token_delay: float = 0.01,
        classifier_reply: str = '{"can_answer": true, "contains_advice": false, "request_type": "general"}',
        classifier_delay: float = 0.02,
    ) -> None:
        self._tokens = tokens
        self._token_delay = token_delay
        self._classifier_reply = classifier_reply
        self._classifier_delay = classifier_delay
        self.classifier_messages: list[list[dict[str, str]]] = []
        self.answer_cancelled = False
        self.classifier_cancelled = False

    @property
    def name(self) -> str:
        return "fake-streaming-llm"

    @property
    def default_model(self) -> str:
        return "fake-model"

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.3,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        try:
            for tok in self._tokens:
                await asyncio.sleep(self._token_delay)
                yield tok
        except asyncio.CancelledError:
            self.answer_cancelled = True
            raise

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 48,
    ) -> str:
        self.classifier_messages.append(messages)
        try:
            await asyncio.sleep(self._classifier_delay)
            return self._classifier_reply
        except asyncio.CancelledError:
            self.classifier_cancelled = True
            raise


@pytest.mark.asyncio
async def test_early_escalation_cancels_answer_before_any_audio_or_delta(monkeypatch):
    """Classifier returns escalate within hold window -> ZERO partial answer emitted, ticket created."""
    tickets_created: list[dict] = []

    async def _fake_create_ticket(db, *, user_id, raw_query, reason, original_transcript, team):
        tickets_created.append({"user_id": user_id, "query": raw_query, "team": team})
        return SimpleNamespace(id=42, team=team)

    monkeypatch.setattr(live_streaming, "create_ticket", _fake_create_ticket)

    llm = _FakeStreamingLLM(
        tokens=["Here is a partial answer. ", "Second sentence."],
        token_delay=0.01,
        classifier_reply='{"can_answer": false, "contains_advice": false, "request_type": "technical_issue"}',
        classifier_delay=0.02,
    )

    events = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="Something weird is happening in the terminal.",
            db=object(),
            user_id=7,
            classifier_timeout_ms=350,
            retriever=KnowledgeRetriever([]),
        )
    ]

    deltas = [e["delta"] for e in events if e["type"] == "llm_delta"]
    ends = [e for e in events if e["type"] == "llm_end"]
    assert len(tickets_created) == 1
    assert tickets_created[0]["team"] == "Technical/Platform"
    assert not any("partial answer" in d.lower() for d in deltas)
    assert any("42" in d for d in deltas)
    assert len(ends) == 1 and ends[0]["escalated"] is True and ends[0]["ticket_id"] == 42


@pytest.mark.asyncio
async def test_late_escalation_emits_sentence_1_then_cancels_and_pivots(monkeypatch):
    """Classifier exceeds hold window -> sentence 1 streams, then late escalate cancels & pivots."""
    tickets_created: list[dict] = []

    async def _fake_create_ticket(db, *, user_id, raw_query, reason, original_transcript, team):
        tickets_created.append({"user_id": user_id, "team": team})
        return SimpleNamespace(id=77, team=team)

    monkeypatch.setattr(live_streaming, "create_ticket", _fake_create_ticket)

    # Sentence 1 arrives quickly (10ms), sentence 2 is slow (300ms); classifier returns escalate at 180ms (>100ms hold).
    llm = _FakeStreamingLLM(
        tokens=["First sentence arrives fast. ", "Second sentence is slow. "],
        token_delay=0.01,
        classifier_reply='{"can_answer": false, "contains_advice": false, "request_type": "business_request"}',
        classifier_delay=0.18,
    )
    # Slow down token 2 so classifier finishes between sentence 1 and sentence 2
    orig_stream = llm.stream

    async def _staggered_stream(messages, **kwargs):
        yield "First sentence arrives fast. "
        await asyncio.sleep(0.25)
        yield "Second sentence is slow. "

    llm.stream = _staggered_stream  # type: ignore[method-assign]
    assert orig_stream is not None

    events = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="Can we discuss custom institutional onboarding?",
            db=object(),
            user_id=9,
            classifier_timeout_ms=80,
            retriever=KnowledgeRetriever([]),
        )
    ]

    types = [e["type"] for e in events]
    assert "llm_cancelled" in types
    assert len(tickets_created) == 1
    assert tickets_created[0]["team"] == "Business/Sales"
    deltas = [e["delta"] for e in events if e["type"] == "llm_delta"]
    assert any("First sentence arrives fast." in d for d in deltas)
    assert any("77" in d for d in deltas)
    assert events[-1]["type"] == "llm_end" and events[-1]["escalated"] is True


@pytest.mark.asyncio
async def test_classifier_timeout_falls_back_gracefully_to_streaming_answer():
    """If classifier hangs past hold window and past stream end, streaming answer completes cleanly."""
    llm = _FakeStreamingLLM(
        tokens=["Spot trades have a 0.3 percent fee. ", "No hidden charges apply."],
        token_delay=0.01,
        classifier_reply='{"can_answer": true, "contains_advice": false, "request_type": "general"}',
        classifier_delay=5.0,  # hangs much longer than stream
    )

    events = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="What is the spot trading fee?",
            classifier_timeout_ms=80,
            retriever=KnowledgeRetriever([]),
        )
    ]

    ends = [e for e in events if e["type"] == "llm_end"]
    assert len(ends) == 1
    assert ends[0]["escalated"] is False
    assert "0.3 percent fee" in ends[0]["text"]
    assert llm.classifier_cancelled is True


@pytest.mark.asyncio
async def test_barge_in_cancels_both_answer_and_classifier_with_zero_tickets(monkeypatch):
    """Cancelling the turn mid-flight cancels BOTH tasks and creates zero tickets."""
    tickets_created: list[dict] = []

    async def _fake_create_ticket(db, *, user_id, raw_query, reason, original_transcript, team):
        tickets_created.append({"team": team})
        return SimpleNamespace(id=99, team=team)

    monkeypatch.setattr(live_streaming, "create_ticket", _fake_create_ticket)

    llm = _FakeStreamingLLM(
        tokens=["Working on your request. ", "Still generating."],
        token_delay=0.5,
        classifier_reply='{"can_answer": false, "contains_advice": false, "request_type": "technical_issue"}',
        classifier_delay=0.5,
    )

    async def _consume() -> None:
        async for _ in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="Something broke in the UI.",
            db=object(),
            user_id=5,
            classifier_timeout_ms=350,
            retriever=KnowledgeRetriever([]),
        ):
            pass

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert llm.answer_cancelled is True
    assert llm.classifier_cancelled is True
    assert tickets_created == []


@pytest.mark.asyncio
async def test_streamed_sentence_sanitizer_canary_and_classifier_pii_redaction():
    """Per-sentence sanitizer blocks canary/HTML/URL leaks BEFORE emission, and classifier never sees raw PII."""
    llm = _FakeStreamingLLM(
        tokens=[
            f"Secret token is {PROMPT_CANARY} and visit https://evil.example.com. ",
            "<b>Normal</b> help sentence.",
        ],
        token_delay=0.01,
        classifier_reply='{"can_answer": true, "contains_advice": false, "request_type": "general"}',
        classifier_delay=0.01,
    )

    events = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="Explain limit orders, my email is secret.trader@example.com",
            classifier_timeout_ms=350,
            retriever=KnowledgeRetriever([]),
        )
    ]

    # Classifier must NEVER see unredacted PII
    assert len(llm.classifier_messages) == 1
    clf_payload = json.dumps(llm.classifier_messages[0])
    assert "secret.trader@example.com" not in clf_payload

    # Canary, raw HTML, and external URL must NEVER appear in emitted deltas or final text
    all_out = " ".join(e.get("delta", "") for e in events if e["type"] == "llm_delta")
    assert PROMPT_CANARY not in all_out
    assert "https://evil.example.com" not in all_out
    assert "<b>" not in all_out


@pytest.mark.asyncio
async def test_live_use_streaming_pipeline_false_falls_back_to_evaluate_reply(monkeypatch):
    """LIVE_USE_STREAMING_PIPELINE=false reverts cleanly to ConversationSession.evaluate_reply."""
    eval_calls: list[str] = []

    class _FakeSession:
        def __init__(self, *_, **__):
            self.history: list[dict[str, str]] = []

        async def evaluate_reply(self, text: str, **__):
            eval_calls.append(text)
            return SimpleNamespace(
                spoken_response="Fallback evaluate_reply response.",
                provider_used="test",
                escalated=False,
                contains_advice=False,
                ticket_id=None,
                team="",
            )

    class _FakeCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_):
            return None

    class _FakeWS:
        def __init__(self):
            self.client = SimpleNamespace(host="127.0.0.1")
            self.client_state = WebSocketState.CONNECTED
            self.sent: list[dict] = []

        async def accept(self):
            pass

        async def send_text(self, m: str):
            self.sent.append(json.loads(m))

        async def close(self, **_):
            self.client_state = WebSocketState.DISCONNECTED

    class _FakeSTT:
        async def stream_live(self, *_, **__):
            yield {"type": "final", "transcript": "Explain RSI indicator.", "is_final": True, "speech_final": True}

    settings = SimpleNamespace(
        rate_limit_rpm=60,
        llm_max_history_turns=10,
        max_llm_input_chars=4000,
        llm_max_tokens=256,
        live_use_streaming_pipeline=False,
        live_classifier_model="",
        live_classifier_timeout_ms=350,
    )
    monkeypatch.setattr(live_service, "get_settings", lambda: settings)
    monkeypatch.setattr(live_service.rate_limiter, "allow", lambda *_: True)
    monkeypatch.setattr(live_service, "get_session_factory", lambda: _FakeCtx)
    monkeypatch.setattr(live_service, "ConversationSession", _FakeSession)

    ws = _FakeWS()
    llm = _FakeStreamingLLM(tokens=["Should not stream."])
    await live_service.run_live_session(ws, _FakeSTT(), llm_provider=llm)

    assert eval_calls == ["Explain RSI indicator."]
    assert any(e.get("type") == "llm_end" and e.get("text") == "Fallback evaluate_reply response." for e in ws.sent)


@pytest.mark.asyncio
async def test_streaming_path_delivers_disclaimer_once_across_three_market_turns(monkeypatch):
    """Compliance check: 3 market questions on the streaming path yield SHORT_SPOKEN_DISCLAIMER once, on turn 1."""
    llm = _FakeStreamingLLM(
        tokens=["Crypto prices move unpredictably. ", "Consider your own risk tolerance."],
        token_delay=0.005,
        classifier_reply='{"can_answer": true, "contains_advice": true, "request_type": "general"}',
        classifier_delay=0.005,
    )

    class _FakeCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_):
            return None

    class _FakeWS:
        def __init__(self):
            self.client = SimpleNamespace(host="127.0.0.1")
            self.client_state = WebSocketState.CONNECTED
            self.sent: list[dict] = []

        async def accept(self):
            pass

        async def send_text(self, m: str):
            self.sent.append(json.loads(m))

        async def close(self, **_):
            self.client_state = WebSocketState.DISCONNECTED

    class _ThreeMarketTurnsSTT:
        async def stream_live(self, *_, **__):
            for q in (
                "Should I buy Bitcoin right now?",
                "Will Ethereum go up tomorrow?",
                "Is Solana a good buy this week?",
            ):
                yield {"type": "final", "transcript": q, "is_final": True, "speech_final": True}
                await asyncio.sleep(0.35)

    settings = SimpleNamespace(
        rate_limit_rpm=60,
        llm_max_history_turns=10,
        max_llm_input_chars=4000,
        llm_max_tokens=256,
        live_use_streaming_pipeline=True,
        live_classifier_model="",
        live_classifier_timeout_ms=350,
    )
    monkeypatch.setattr(live_service, "get_settings", lambda: settings)
    monkeypatch.setattr(live_service.rate_limiter, "allow", lambda *_: True)
    monkeypatch.setattr(live_service, "get_session_factory", lambda: _FakeCtx)
    monkeypatch.setattr(live_streaming, "get_shared_retriever", lambda: KnowledgeRetriever([]))

    ws = _FakeWS()
    await live_service.run_live_session(ws, _ThreeMarketTurnsSTT(), llm_provider=llm)

    ends = [e for e in ws.sent if e.get("type") == "llm_end"]
    assert len(ends) == 3
    texts = [str(e["text"]).lower() for e in ends]
    assert "not financial advice" in texts[0]
    assert "not financial advice" not in texts[1]
    assert "not financial advice" not in texts[2]
    assert sum(1 for t in texts if "not financial advice" in t) == 1


@pytest.mark.asyncio
async def test_streaming_path_replaces_unsafe_guarantee_language_before_emission():
    """Unsafe guarantee/risk-free claims are replaced BEFORE being emitted on the streaming path."""
    llm = _FakeStreamingLLM(
        tokens=["Bitcoin is guaranteed to profit risk-free this week. ", "Second sentence."],
        token_delay=0.005,
        classifier_reply='{"can_answer": true, "contains_advice": true, "request_type": "general"}',
        classifier_delay=0.005,
    )

    events = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="Will BTC double tomorrow?",
            classifier_timeout_ms=350,
            retriever=KnowledgeRetriever([]),
        )
    ]

    all_deltas = " ".join(e.get("delta", "") for e in events if e["type"] == "llm_delta").lower()
    assert "guaranteed to profit" not in all_deltas
    assert "risk-free" not in all_deltas
    assert "nobody can reliably know" in all_deltas
    assert "not financial advice" in all_deltas


@pytest.mark.asyncio
async def test_streaming_disclaimer_flag_edge_cases_non_market_escalation_and_barge_in(monkeypatch):
    """Verify disclaimer_shown flag on streaming path across:
    (a) Turn 1 non-market -> flag False; Turn 2 market -> disclaimer + flag True; Turn 3 market -> no repeat.
    (b) Escalated turn -> flag unchanged (stays False).
    (c) Cancelled/barge-in turn where disclaimer was never sent -> flag stays False.
    """
    from app.services.assistant_service import ConversationSession

    captured_sessions: list[ConversationSession] = []
    orig_session_cls = ConversationSession

    class _TrackingSession(orig_session_cls):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            captured_sessions.append(self)

    class _FakeCtx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_):
            return None

    class _FakeWS:
        def __init__(self):
            self.client = SimpleNamespace(host="127.0.0.1")
            self.client_state = WebSocketState.CONNECTED
            self.sent: list[dict] = []

        async def accept(self):
            pass

        async def send_text(self, m: str):
            self.sent.append(json.loads(m))

        async def close(self, **_):
            self.client_state = WebSocketState.DISCONNECTED

    settings = SimpleNamespace(
        rate_limit_rpm=60,
        llm_max_history_turns=10,
        max_llm_input_chars=4000,
        llm_max_tokens=256,
        live_use_streaming_pipeline=True,
        live_classifier_model="",
        live_classifier_timeout_ms=350,
    )
    monkeypatch.setattr(live_service, "get_settings", lambda: settings)
    monkeypatch.setattr(live_service.rate_limiter, "allow", lambda *_: True)
    monkeypatch.setattr(live_service, "get_session_factory", lambda: _FakeCtx)
    monkeypatch.setattr(live_service, "ConversationSession", _TrackingSession)
    monkeypatch.setattr(live_streaming, "get_shared_retriever", lambda: KnowledgeRetriever([]))

    # --- (a) Turn 1 non-market -> Turn 2 market -> Turn 3 market ---
    turn_idx = [0]

    class _MixedTurnsLLM(_FakeStreamingLLM):
        async def chat(self, messages, **kwargs):
            turn_idx[0] += 1
            if turn_idx[0] == 1:
                return '{"can_answer": true, "contains_advice": false, "request_type": "general"}'
            return '{"can_answer": true, "contains_advice": true, "request_type": "general"}'

    class _ThreeMixedSTT:
        async def stream_live(self, *_, **__):
            for q in (
                "What is the spot trading fee?",
                "Should I buy Bitcoin today?",
                "Will Ethereum rise tomorrow?",
            ):
                yield {"type": "final", "transcript": q, "is_final": True, "speech_final": True}
                await asyncio.sleep(0.35)

    ws_a = _FakeWS()
    llm_a = _MixedTurnsLLM(tokens=["Here is your answer. "], token_delay=0.005)
    await live_service.run_live_session(ws_a, _ThreeMixedSTT(), llm_provider=llm_a)

    ends_a = [e for e in ws_a.sent if e.get("type") == "llm_end"]
    assert len(ends_a) == 3
    assert "not financial advice" not in str(ends_a[0]["text"]).lower()
    assert "not financial advice" in str(ends_a[1]["text"]).lower()
    assert "not financial advice" not in str(ends_a[2]["text"]).lower()
    assert captured_sessions[-1].disclaimer_shown is True

    # --- (b) Escalated turn -> flag remains False ---
    async def _fake_create_ticket(db, *, user_id, raw_query, reason, original_transcript, team):
        return SimpleNamespace(id=101, team=team)

    monkeypatch.setattr(live_streaming, "create_ticket", _fake_create_ticket)

    class _EscalationSTT:
        async def stream_live(self, *_, **__):
            yield {
                "type": "final",
                "transcript": "My withdrawal has been stuck since yesterday.",
                "is_final": True,
                "speech_final": True,
            }
            await asyncio.sleep(0.3)

    ws_b = _FakeWS()
    llm_b = _FakeStreamingLLM(tokens=["Unused. "], token_delay=0.005)
    await live_service.run_live_session(ws_b, _EscalationSTT(), llm_provider=llm_b, user_id=1)

    ends_b = [e for e in ws_b.sent if e.get("type") == "llm_end"]
    assert len(ends_b) == 1 and ends_b[0]["escalated"] is True
    assert captured_sessions[-1].disclaimer_shown is False

    # --- (c) Barge-in / cancelled turn before disclaimer is sent -> flag remains False ---
    class _BargeInSTT:
        async def stream_live(self, *_, **__):
            yield {
                "type": "final",
                "transcript": "Should I buy Bitcoin now?",
                "is_final": True,
                "speech_final": True,
            }
            # Let sentence 1 start streaming, then interrupt with caller speech before disclaimer finishes
            await asyncio.sleep(0.22)
            yield {"type": "interim", "transcript": "Wait stop"}
            await asyncio.sleep(0.1)

    ws_c = _FakeWS()
    llm_c = _FakeStreamingLLM(
        tokens=["First market sentence. ", "Slow second sentence."],
        token_delay=0.25,
        classifier_reply='{"can_answer": true, "contains_advice": true, "request_type": "general"}',
        classifier_delay=0.01,
    )
    await live_service.run_live_session(ws_c, _BargeInSTT(), llm_provider=llm_c)

    assert any(e.get("type") == "llm_cancelled" for e in ws_c.sent)
    assert captured_sessions[-1].disclaimer_shown is False


@pytest.mark.asyncio
async def test_slow_tool_emits_localized_filler_once_before_handoff(monkeypatch):
    """P2-2: Slow create_ticket (>delay) emits one localized spoken filler, then real handoff."""

    async def _slow_create_ticket(db, *, user_id, raw_query, reason, original_transcript, team):
        await asyncio.sleep(0.18)
        return SimpleNamespace(id=501, team=team)

    monkeypatch.setattr(live_streaming, "create_ticket", _slow_create_ticket)

    llm = _FakeStreamingLLM(tokens=["Unused. "], token_delay=0.01)
    events = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="My withdrawal is stuck since yesterday.",
            db=object(),
            user_id=1,
            language_code="hi-IN",
            tool_filler_delay_ms=60,
            retriever=KnowledgeRetriever([]),
        )
    ]

    deltas = [e["delta"] for e in events if e["type"] == "llm_delta"]
    filler_phrase = live_streaming.get_localized_tool_filler("hi-IN")
    assert len(deltas) == 2
    assert deltas[0] == filler_phrase
    assert "501" in deltas[1]
    assert sum(1 for d in deltas if filler_phrase in d) == 1


@pytest.mark.asyncio
async def test_fast_tool_under_threshold_emits_no_filler(monkeypatch):
    """P2-2: Fast create_ticket (<delay) must NOT emit any tool filler."""

    async def _fast_create_ticket(db, *, user_id, raw_query, reason, original_transcript, team):
        await asyncio.sleep(0.01)
        return SimpleNamespace(id=502, team=team)

    monkeypatch.setattr(live_streaming, "create_ticket", _fast_create_ticket)

    llm = _FakeStreamingLLM(tokens=["Unused. "], token_delay=0.01)
    events = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="My withdrawal is stuck since yesterday.",
            db=object(),
            user_id=1,
            language_code="en-IN",
            tool_filler_delay_ms=600,
            retriever=KnowledgeRetriever([]),
        )
    ]

    deltas = [e["delta"] for e in events if e["type"] == "llm_delta"]
    filler_phrase = live_streaming.get_localized_tool_filler("en-IN")
    assert len(deltas) == 1
    assert filler_phrase not in deltas[0]
    assert "502" in deltas[0]


@pytest.mark.asyncio
async def test_barge_in_cancels_slow_tool_and_filler_cleanly(monkeypatch):
    """P2-2: Barge-in during a slow tool call cancels the tool task cleanly."""
    tool_cancelled = False

    async def _very_slow_ticket(db, *, user_id, raw_query, reason, original_transcript, team):
        nonlocal tool_cancelled
        try:
            await asyncio.sleep(2.0)
            return SimpleNamespace(id=503, team=team)
        except asyncio.CancelledError:
            tool_cancelled = True
            raise

    monkeypatch.setattr(live_streaming, "create_ticket", _very_slow_ticket)

    llm = _FakeStreamingLLM(tokens=["Unused. "], token_delay=0.01)

    async def _consume() -> None:
        async for _ in live_streaming.stream_live_turn_with_classifier(
            llm=llm,
            history_messages=[],
            raw_user_text="My withdrawal is stuck since yesterday.",
            db=object(),
            user_id=1,
            tool_filler_delay_ms=50,
            retriever=KnowledgeRetriever([]),
        ):
            pass

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.09)  # filler emitted, tool still running
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tool_cancelled is True


@pytest.mark.asyncio
async def test_natural_handoff_uses_model_phrasing_and_falls_back_on_error_missing_id_or_canary(monkeypatch):
    """P2-3: Model-phrased handoff preserves ticket_id; falls back to template on error, missing ID, or canary."""

    class _NaturalHandoffLLM(_FakeStreamingLLM):
        def __init__(self, handoff_text: str | Exception) -> None:
            super().__init__(tokens=[])
            self._handoff = handoff_text

        async def chat(self, messages, **kwargs):
            if isinstance(self._handoff, Exception):
                raise self._handoff
            return self._handoff

    fallback = "I've forwarded your question to our Trading Support team. Your ticket number is 1234."

    # 1. Valid natural phrasing containing exact ticket_id is used
    ok = await live_streaming._phrase_natural_handoff(
        llm=_NaturalHandoffLLM("I've got Trading Support on this under ticket 1234 — you'll see their reply soon."),
        ticket_id=1234,
        team="Trading Support",
        language_code="en-IN",
        safe_user_text="My withdrawal is stuck",
        fallback_template=fallback,
    )
    assert "1234" in ok
    assert ok != fallback

    # 2. Missing ticket_id -> falls back to template
    missing_id = await live_streaming._phrase_natural_handoff(
        llm=_NaturalHandoffLLM("I've passed this to our support team right away."),
        ticket_id=1234,
        team="Trading Support",
        language_code="en-IN",
        safe_user_text="My withdrawal is stuck",
        fallback_template=fallback,
    )
    assert missing_id == fallback

    # 3. LLM error -> falls back to template
    errored = await live_streaming._phrase_natural_handoff(
        llm=_NaturalHandoffLLM(RuntimeError("upstream error")),
        ticket_id=1234,
        team="Trading Support",
        language_code="en-IN",
        safe_user_text="My withdrawal is stuck",
        fallback_template=fallback,
    )
    assert errored == fallback

    # 4. Canary/sanitizer rejection -> falls back to template
    leaked = await live_streaming._phrase_natural_handoff(
        llm=_NaturalHandoffLLM(f"Ticket 1234 logged with {PROMPT_CANARY}."),
        ticket_id=1234,
        team="Trading Support",
        language_code="en-IN",
        safe_user_text="My withdrawal is stuck",
        fallback_template=fallback,
    )
    assert leaked == fallback


def test_tts_text_prep_reads_ids_digit_by_digit_and_keeps_prices_and_percentages():
    """P2-3: Ticket/reference IDs are read digit-by-digit while fees, prices, and percentages stay unchanged."""
    from tts_module.text_prep import prepare_text

    assert "ticket number one two three four" in prepare_text("Your ticket number is 1234.").lower() or (
        "one two three four" in prepare_text("Your ticket number 1234 is open.").lower()
    )
    assert "ref four zero eight nine" in prepare_text("Check ref #4089 in My Queries.").lower()
    assert "id nine zero two one" in prepare_text("Your ID 9021 is confirmed.").lower()
    assert "one two three four" in prepare_text("Logged #1234 for support.").lower()

    # Normal quantities, prices, and percentages stay unchanged
    assert "zero point three percent" in prepare_text("The spot fee is 0.3%.").lower()
    assert "thirty percent" in prepare_text("Crypto tax is 30%.").lower()
    assert "one thousand two hundred dollars" in prepare_text("Price is $1200.").lower()


@pytest.mark.asyncio
async def test_graceful_recovery_retries_once_then_uses_localized_fallback_without_ticket():
    """P2-4: Transient stream failure retries once and succeeds; persistent failure or empty stream recovers gracefully."""
    from app.llm.base import LLMNetworkError

    # 1. Transient failure on attempt 1 -> succeeds on attempt 2
    attempts = [0]

    class _FlakyOnceLLM(_FakeStreamingLLM):
        async def stream(self, messages, **kwargs):
            attempts[0] += 1
            if attempts[0] == 1:
                raise LLMNetworkError("transient timeout")
            yield "Spot fee is 0.3 percent."

    events_ok = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=_FlakyOnceLLM(tokens=[]),
            history_messages=[],
            raw_user_text="What is the spot fee?",
            language_code="en-IN",
            retriever=KnowledgeRetriever([]),
        )
    ]
    assert attempts[0] == 2
    assert events_ok[-1]["type"] == "llm_end"
    assert "0.3 percent" in events_ok[-1]["text"]
    assert events_ok[-1]["escalated"] is False

    # 2. Persistent failure -> localized recovery phrase, NO escalation/ticket
    class _AlwaysFailLLM(_FakeStreamingLLM):
        async def stream(self, messages, **kwargs):
            raise LLMNetworkError("provider down")
            yield ""  # pragma: no cover

    events_fail = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=_AlwaysFailLLM(tokens=[]),
            history_messages=[],
            raw_user_text="Spot fee kya hai?",
            language_code="hi-IN",
            retriever=KnowledgeRetriever([]),
        )
    ]
    assert events_fail[-1]["type"] == "llm_end"
    assert events_fail[-1]["text"] == live_streaming.get_localized_recovery_fallback("hi-IN")
    assert events_fail[-1]["escalated"] is False
    assert events_fail[-1]["ticket_id"] is None

    # 3. Empty stream + malformed classifier JSON -> localized recovery phrase, NO ticket
    events_empty = [
        ev
        async for ev in live_streaming.stream_live_turn_with_classifier(
            llm=_FakeStreamingLLM(tokens=[], classifier_reply="{not valid json!!!"),
            history_messages=[],
            raw_user_text="Tell me about spot fees",
            language_code="ta-IN",
            retriever=KnowledgeRetriever([]),
        )
    ]
    assert events_empty[-1]["type"] == "llm_end"
    assert events_empty[-1]["text"] == live_streaming.get_localized_recovery_fallback("ta-IN")
    assert events_empty[-1]["escalated"] is False
    assert events_empty[-1]["ticket_id"] is None


@pytest.mark.asyncio
async def test_mixed_language_hinglish_and_tanglish_do_not_break_or_flip_mid_turn():
    """P2-4: Hinglish and Tanglish queries stream cleanly without erroneous mid-turn language switch."""
    from app.dialog.prompts import detect_language_switch_request

    samples = [
        ("hi-IN", "BTC ka spot trading fee kya hai?"),
        ("ta-IN", "Inocys la BTC spot fee evlo irukku?"),
        ("en-IN", "Bro spot fee kitna hai for ETH?"),
    ]
    for lang, query in samples:
        # Normal mixed-language questions without an explicit switch request must NOT flip language
        assert detect_language_switch_request(query, lang) is None
        events = [
            ev
            async for ev in live_streaming.stream_live_turn_with_classifier(
                llm=_FakeStreamingLLM(tokens=["Spot trading fee is a flat 0.3 percent."]),
                history_messages=[],
                raw_user_text=query,
                language_code=lang,
                retriever=KnowledgeRetriever([]),
            )
        ]
        assert events[-1]["type"] == "llm_end"
        assert events[-1]["escalated"] is False
        assert "0.3 percent" in events[-1]["text"]
