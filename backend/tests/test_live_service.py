from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.websockets import WebSocketState

from app.services import live_service


class FakeWebSocket:
    def __init__(self) -> None:
        self.client = SimpleNamespace(host="127.0.0.1")
        self.client_state = WebSocketState.CONNECTED
        self.sent: list[dict[str, object]] = []

    async def accept(self) -> None:
        pass

    async def send_text(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def close(self, **_: object) -> None:
        self.client_state = WebSocketState.DISCONNECTED


class FakeProvider:
    def __init__(self, events: list[dict[str, object]]) -> None:
        self.events = events

    async def stream_live(self, *_: object, **__: object):
        for event in self.events:
            yield event
            await asyncio.sleep(0.01)


class FakeSessionContext:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_: object) -> None:
        return None


class FakeConversationSession:
    calls: list[str] = []

    def __init__(self, *_: object, **__: object) -> None:
        self.calls = []
        FakeConversationSession.calls = self.calls

    async def evaluate_reply(self, text: str, **__: object) -> SimpleNamespace:
        self.calls.append(text)
        return SimpleNamespace(
            spoken_response="A short spoken reply.",
            provider_used="test",
            escalated=False,
            ticket_id=None,
            team="",
        )


def _install_live_test_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        rate_limit_rpm=60,
        llm_max_history_turns=10,
        max_llm_input_chars=4000,
        llm_max_tokens=256,
    )
    monkeypatch.setattr(live_service, "get_settings", lambda: settings)
    monkeypatch.setattr(live_service.rate_limiter, "allow", lambda *_: True)
    monkeypatch.setattr(live_service, "get_session_factory", lambda: FakeSessionContext)
    monkeypatch.setattr(live_service, "ConversationSession", FakeConversationSession)


@pytest.mark.asyncio
async def test_live_session_joins_final_fragments_before_starting_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_live_test_dependencies(monkeypatch)
    FakeConversationSession.calls = []
    ws = FakeWebSocket()
    provider = FakeProvider(
        [
            {"type": "interim", "transcript": "Compare bitcoin"},
            {
                "type": "final",
                "transcript": "Compare bitcoin",
                "is_final": True,
                "speech_final": False,
            },
            {
                "type": "interim",
                "transcript": "Compare bitcoin prices today.",
                "is_final": False,
                "speech_final": True,
            },
        ]
    )

    await live_service.run_live_session(ws, provider, llm_provider=object())

    finals = [event for event in ws.sent if event["type"] == "final"]
    starts = [event for event in ws.sent if event["type"] == "llm_start"]
    assert finals == [
        {
            "type": "final",
            "transcript": "Compare bitcoin prices today.",
            "speech_final": True,
        }
    ]
    assert len(starts) == 1
    assert FakeConversationSession.calls == ["Compare bitcoin prices today."]


@pytest.mark.asyncio
async def test_live_session_debounces_speech_final_during_short_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_live_test_dependencies(monkeypatch)
    FakeConversationSession.calls = []
    ws = FakeWebSocket()
    provider = FakeProvider(
        [
            {
                "type": "final",
                "transcript": "Compare bitcoin",
                "is_final": True,
                "speech_final": True,
            },
            {
                "type": "final",
                "transcript": "prices today.",
                "is_final": True,
                "speech_final": True,
            },
        ]
    )

    await live_service.run_live_session(ws, provider, llm_provider=object())

    finals = [event for event in ws.sent if event["type"] == "final"]
    starts = [event for event in ws.sent if event["type"] == "llm_start"]
    assert finals == [
        {
            "type": "final",
            "transcript": "Compare bitcoin prices today.",
            "speech_final": True,
        }
    ]
    assert len(starts) == 1
    assert FakeConversationSession.calls == ["Compare bitcoin prices today."]


@pytest.mark.asyncio
async def test_live_session_uses_utterance_end_as_fallback_delimiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_live_test_dependencies(monkeypatch)
    FakeConversationSession.calls = []
    ws = FakeWebSocket()
    provider = FakeProvider(
        [
            {
                "type": "final",
                "transcript": "Check bitcoin pricing.",
                "is_final": True,
                "speech_final": False,
            },
            {"type": "utterance_end"},
        ]
    )

    await live_service.run_live_session(ws, provider, llm_provider=object())

    assert FakeConversationSession.calls == ["Check bitcoin pricing."]
    assert len([event for event in ws.sent if event["type"] == "llm_start"]) == 1


@pytest.mark.asyncio
async def test_live_session_ignores_empty_filler_and_single_character_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_live_test_dependencies(monkeypatch)
    FakeConversationSession.calls = []
    ws = FakeWebSocket()
    provider = FakeProvider(
        [
            {
                "type": "final",
                "transcript": "   ",
                "is_final": True,
                "speech_final": True,
            },
            {
                "type": "final",
                "transcript": "um",
                "is_final": True,
                "speech_final": True,
            },
            {
                "type": "final",
                "transcript": "x",
                "is_final": True,
                "speech_final": True,
            },
        ]
    )

    await live_service.run_live_session(ws, provider, llm_provider=object())

    assert not [event for event in ws.sent if event["type"] in {"final", "llm_start"}]
    assert not FakeConversationSession.calls


def test_meaningful_transcript_filter_rejects_non_speech() -> None:
    assert not live_service.is_meaningful_transcript("  ")
    assert not live_service.is_meaningful_transcript("um, uh")
    assert not live_service.is_meaningful_transcript("x")
    assert live_service.is_meaningful_transcript("I need a price update")
    assert live_service.is_meaningful_transcript("BTC/USDT")


def test_default_live_endpointing_is_conversational_300ms() -> None:
    from app.config import Settings

    s = Settings(deepgram_api_key="test_key_for_endpointing_check")
    assert s.live_endpointing_ms == 300


@pytest.mark.asyncio
async def test_live_session_flush_uses_short_debounce_not_full_endpointing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-2 Step 1: flush_after_pause uses LIVE_FLUSH_DEBOUNCE_MS (~150ms), not endpointing/1000."""
    import time

    _install_live_test_dependencies(monkeypatch)
    FakeConversationSession.calls = []
    ws = FakeWebSocket()
    marks: dict[str, float] = {}
    orig_send = ws.send_text

    async def _timed_send(msg: str) -> None:
        ev = json.loads(msg)
        if ev.get("type") == "llm_start" and "llm_start" not in marks:
            marks["llm_start"] = time.perf_counter()
        await orig_send(msg)

    ws.send_text = _timed_send  # type: ignore[method-assign]

    class _OpenStreamProvider:
        def __init__(self) -> None:
            self.t_speech_final = 0.0

        async def stream_live(self, *_: object, **__: object):
            self.t_speech_final = time.perf_counter()
            yield {
                "type": "final",
                "transcript": "Check spot trading fees.",
                "is_final": True,
                "speech_final": True,
            }
            # Keep stream open longer than the old 1200ms wait so flush fires via timer
            await asyncio.sleep(0.5)

    prov = _OpenStreamProvider()
    await live_service.run_live_session(ws, prov, llm_provider=object(), endpointing=1200)

    assert "llm_start" in marks
    elapsed_ms = (marks["llm_start"] - prov.t_speech_final) * 1000
    assert elapsed_ms < 400, f"Expected ~150ms debounce, got {elapsed_ms:.1f}ms (double-wait still present?)"
    assert FakeConversationSession.calls == ["Check spot trading fees."]
