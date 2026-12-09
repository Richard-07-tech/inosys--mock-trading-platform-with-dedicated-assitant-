"""Tests for the Pragmatic Hybrid architecture (config/app.yaml, RAG, DialogEngine, VoiceTurnPipeline, v1 routes)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_app_behavior
from app.core.sessions import InMemorySessionStore, SessionState
from app.dialog.actions.base import ActionRegistry
from app.dialog.actions.knowledge_query import KnowledgeQueryAction
from app.dialog.engine import DialogEngine
from app.llm.base import LLMProvider
from app.providers.base import AudioSTTProvider, STTResult, TTSProvider
from app.rag.chunker import DocumentChunk
from app.rag.retriever import KnowledgeRetriever
from app.services.voice_pipeline import SentenceChunker, VoiceTurnPipeline
from main import create_app


class _FakeLLM(LLMProvider):
    def __init__(self, deltas: list[str]) -> None:
        self._deltas = deltas
        self.seen_messages: list[list[dict[str, str]]] = []

    @property
    def name(self) -> str:
        return "fake-llm"

    @property
    def default_model(self) -> str:
        return "fake-model"

    async def chat(self, messages, *, model=None, temperature=0.6, max_tokens=512) -> str:
        self.seen_messages.append(messages)
        return "".join(self._deltas)

    async def stream(self, messages, *, model=None, temperature=0.6, max_tokens=512):
        self.seen_messages.append(messages)
        for d in self._deltas:
            yield d


class _FakeSTT(AudioSTTProvider):
    @property
    def name(self) -> str:
        return "fake-stt"

    async def transcribe(
        self, audio_bytes: bytes, *, mime_type: str = "audio/wav", language_code: str = "unknown"
    ) -> STTResult:
        return STTResult(transcript="What is the trading fee?", language_code="en-IN")


class _FakeTTS(TTSProvider):
    def __init__(self) -> None:
        self.synthesized: list[str] = []

    @property
    def name(self) -> str:
        return "fake-tts"

    async def synthesize(self, text: str, *, language_code: str = "en-IN") -> bytes:
        self.synthesized.append(text)
        return b"RIFFfakewav"


def test_app_behavior_loads_all_configured_corpora():
    from app.rag.chunker import load_corpus

    behavior = get_app_behavior()
    assert len(behavior.rag.corpus_paths) >= 3
    base_dir = Path(__file__).resolve().parent.parent

    # Actually load EVERY configured corpus individually and assert it yields > 0 chunks
    for corpus_path in behavior.rag.corpus_paths:
        chunks = load_corpus([corpus_path], base_dir=base_dir, max_chars=behavior.rag.chunk_chars)
        assert len(chunks) > 0, f"Configured corpus {corpus_path!r} produced 0 chunks"

    retriever = KnowledgeRetriever.from_paths(
        behavior.rag.corpus_paths,
        base_dir=base_dir,
        top_k=4,
        min_score=0.10,
    )
    assert len(retriever._chunks) > 10
    ctx = retriever.format_context("What is the refund policy for crypto transactions?")
    assert "POLICY" in ctx


def test_load_corpus_raises_on_missing_path(tmp_path):
    from app.rag.chunker import load_corpus

    with pytest.raises(FileNotFoundError, match="nonexistent_corpus"):
        load_corpus(["nonexistent_corpus"], base_dir=tmp_path)


def test_load_corpus_raises_on_zero_chunks_and_blocks_startup(tmp_path):
    from app.rag.chunker import load_corpus
    from app.rag.qdrant_store import build_knowledge_retriever

    empty_dir = tmp_path / "empty_corpus"
    empty_dir.mkdir()
    with pytest.raises(RuntimeError, match="0 chunks"):
        load_corpus(["empty_corpus"], base_dir=tmp_path)

    with pytest.raises(RuntimeError, match="0 chunks"):
        build_knowledge_retriever(["empty_corpus"], base_dir=tmp_path, embedding_backend="local")


def test_rag_policy_first_and_refusal_threshold():
    chunks = [
        DocumentChunk("g1", "faq.md", "general_support", "Refunds", "Crypto refunds may be reviewed."),
        DocumentChunk(
            "p1", "refund_policy.md", "policy", "Refund Policy", "Completed crypto refunds are not permitted."
        ),
    ]
    retriever = KnowledgeRetriever(chunks, top_k=2, min_score=0.15, policy_priority_boost=1.35)
    res = retriever.retrieve("crypto refunds")
    assert len(res) == 2
    assert res[0].chunk.category == "policy"

    # Below threshold -> empty refusal context
    empty = retriever.retrieve("quantum banana spaceship")
    assert empty == []


@pytest.mark.asyncio
async def test_session_store_ttl_and_dialog_engine():
    store = InMemorySessionStore()
    await store.save(SessionState(session_id="s1", language_code="hi-IN"), ttl_seconds=60)
    loaded = await store.get("s1")
    assert loaded is not None
    assert loaded.language_code == "hi-IN"

    retriever = KnowledgeRetriever(
        [DocumentChunk("p1", "fees.md", "general_support", "Fees", "Trading fee is 0.3 percent.")],
        min_score=0.05,
    )
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(retriever))
    assert registry.to_llm_tools()[0]["function"]["name"] == "knowledge_query"

    llm = _FakeLLM(["The trading fee is ", "zero point three percent."])
    engine = DialogEngine(llm=llm, actions=registry, sessions=store, behavior=get_app_behavior())
    out = [d async for d in engine.stream_turn(session_id="s2", user_text="trading fee")]
    assert "".join(out) == "The trading fee is zero point three percent."
    assert "CONTEXT:" in llm.seen_messages[0][0]["content"]
    saved = await store.get("s2")
    assert saved is not None and len(saved.history) == 2


@pytest.mark.asyncio
async def test_sentence_chunker_and_overlapping_voice_pipeline():
    chunker = SentenceChunker(max_chars=200)
    assert chunker.feed("Hello ") == []
    assert chunker.feed("world. How ") == ["Hello world."]
    assert chunker.flush() == "How"

    store = InMemorySessionStore()
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(KnowledgeRetriever([])))
    llm = _FakeLLM(["First sentence. ", "Second sentence."])
    engine = DialogEngine(llm=llm, actions=registry, sessions=store, behavior=get_app_behavior())
    tts = _FakeTTS()
    pipeline = VoiceTurnPipeline(stt=_FakeSTT(), tts=tts, engine=engine)

    events = [
        ev
        async for ev in pipeline.run_text_turn(
            session_id="v1",
            user_text="hi",
            include_tts=True,
        )
    ]
    types = [e["type"] for e in events]
    assert "llm_delta" in types
    assert "tts_audio" in types
    assert types[-1] == "done"
    assert tts.synthesized == ["First sentence.", "Second sentence."]


def test_v1_architecture_health_and_respond_auth():
    app = create_app()
    client = TestClient(app)
    health = client.get("/v1/architecture/health")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "ok"
    assert "knowledge_query" in data["actions"]
    assert data["rag_chunks"] > 0

    unauth = client.post("/v1/respond", json={"session_id": "s1", "text": "hello"})
    assert unauth.status_code == 401
    assert set(data["actions"]) >= {
        "knowledge_query",
        "create_ticket",
        "get_user_data",
        "get_order_status",
        "handoff_to_human",
    }


def test_six_language_prompt_renderer_and_switch_detector():
    from app.dialog.prompts import detect_language_switch_request, render_system_prompt

    prompt = render_system_prompt("ta-IN", context_block="[POLICY] Test rule.")
    assert "Tamil" in prompt
    assert "{{" not in prompt
    assert "CONTEXT:\n[POLICY] Test rule." in prompt

    assert detect_language_switch_request("Please speak in Hindi", "en-IN") == "hi-IN"
    assert detect_language_switch_request("Can we switch to Telugu?", "en-IN") == "te-IN"
    assert detect_language_switch_request("What is the trading fee?", "en-IN") is None


def test_hashing_embedding_provider_and_qdrant_fallback():
    import math
    from app.rag.qdrant_store import HashingEmbeddingProvider, build_knowledge_retriever

    emb = HashingEmbeddingProvider(dim=256)
    vecs = emb.embed(["crypto refund policy", "trading fee 0.3 percent"])
    assert len(vecs) == 2
    assert len(vecs[0]) == 256
    norm = math.sqrt(sum(v * v for v in vecs[0]))
    assert norm == pytest.approx(1.0, rel=1e-4)

    # Empty qdrant_url cleanly builds local KnowledgeRetriever
    base_dir = Path(__file__).resolve().parent.parent
    ret = build_knowledge_retriever(["knowledge/policy"], base_dir=base_dir, qdrant_url="", embedding_backend="local")
    assert len(ret._chunks) > 0


def test_dense_in_memory_retriever_policy_priority():
    from app.rag.qdrant_store import DenseInMemoryRetriever, HashingEmbeddingProvider

    chunks = [
        DocumentChunk("g1", "faq.md", "general_support", "Refunds", "Crypto refunds may be reviewed."),
        DocumentChunk(
            "p1", "refund_policy.md", "policy", "Refund Policy", "Completed crypto refunds are not permitted."
        ),
    ]
    ret = DenseInMemoryRetriever(
        embedder=HashingEmbeddingProvider(dim=256),
        chunks=chunks,
        top_k=2,
        min_score=0.1,
        policy_priority_boost=1.15,
    )
    res = ret.retrieve("crypto refunds")
    assert len(res) == 2
    assert res[0].chunk.category == "policy"


@pytest.mark.asyncio
async def test_phase2_actions_and_tool_dispatch():
    from app.dialog.actions.phase2_actions import (
        GetOrderStatusAction,
        GetUserDataAction,
        HandoffToHumanAction,
    )

    store = InMemorySessionStore()
    registry = ActionRegistry()
    registry.register(GetUserDataAction())
    registry.register(GetOrderStatusAction())
    registry.register(HandoffToHumanAction())
    assert len(registry.to_llm_tools()) == 3

    engine = DialogEngine(
        llm=_FakeLLM(["ok"]),
        actions=registry,
        sessions=store,
        behavior=get_app_behavior(),
    )
    r_user = await engine.dispatch_tool_call(name="get_user_data", arguments={}, session_id="s1", user_id=7)
    assert r_user.ok and r_user.data["user_id"] == 7

    r_ord = await engine.dispatch_tool_call(
        name="get_order_status", arguments={"order_id": "ORD-1"}, session_id="s1", user_id=7
    )
    assert r_ord.ok and r_ord.data["status"] == "simulated_demo"

    r_hand = await engine.dispatch_tool_call(
        name="handoff_to_human",
        arguments={"reason": "KYC stuck", "team": "Trading Support"},
        session_id="s1",
        user_id=7,
    )
    assert r_hand.ok and r_hand.data["handoff_queued"] is True

    new_lang = await engine.set_language(session_id="s1", language_code="ta-IN")
    assert new_lang == "ta-IN"
    saved = await store.get("s1")
    assert saved is not None and saved.language_code == "ta-IN"


@pytest.mark.asyncio
async def test_phase2_pipeline_escalation_emits_ticket_created():
    from app.dialog.actions.base import Action, ActionContext, ActionResult
    from app.dialog.actions.phase2_actions import HandoffToHumanAction

    class _FakeCreateTicket(Action):
        name = "create_ticket"
        description = "fake ticket"
        parameters_schema = {"type": "object", "properties": {}}

        async def run(self, ctx: ActionContext, **params) -> ActionResult:
            return ActionResult(ok=True, data={"ticket_id": 42, "team": params.get("team", "Trading Support")})

    store = InMemorySessionStore()
    registry = ActionRegistry()
    registry.register(_FakeCreateTicket())
    registry.register(HandoffToHumanAction())

    engine = DialogEngine(
        llm=_FakeLLM(["unused"]),
        actions=registry,
        sessions=store,
        behavior=get_app_behavior(),
    )
    tts = _FakeTTS()
    pipeline = VoiceTurnPipeline(stt=_FakeSTT(), tts=tts, engine=engine)

    events = [
        ev
        async for ev in pipeline.run_text_turn(
            session_id="esc1",
            user_text="My withdrawal is stuck withdrawal and I have missing funds",
            user_id=9,
            include_tts=True,
            db=object(),
        )
    ]
    types = [e["type"] for e in events]
    assert types[0] == "ticket_created"
    assert events[0]["ticket_id"] == 42
    assert events[0]["team"] == "Trading Support"
    assert "tts_audio" in types
    assert types[-1] == "done"


@pytest.mark.asyncio
async def test_hybrid_tts_routes_en_hi_to_elevenlabs_and_tamil_to_sarvam():
    from app.providers.elevenlabs_provider import HybridTTSProvider

    class _MockEL(TTSProvider):
        @property
        def name(self) -> str:
            return "elevenlabs"

        @property
        def mime_type(self) -> str:
            return "audio/mpeg"

        async def synthesize(self, text: str, *, language_code: str = "en-IN") -> bytes:
            return b"ID3fakemp3"

    class _MockSarvam(TTSProvider):
        @property
        def name(self) -> str:
            return "sarvam"

        async def synthesize(self, text: str, *, language_code: str = "en-IN") -> bytes:
            return b"RIFFfakewav"

    hybrid = HybridTTSProvider(primary=_MockEL(), fallback=_MockSarvam())
    en_audio = await hybrid.synthesize("Hello", language_code="en-IN")
    assert en_audio == b"ID3fakemp3"
    assert hybrid.mime_type == "audio/mpeg"

    ta_audio = await hybrid.synthesize("வணக்கம்", language_code="ta-IN")
    assert ta_audio == b"RIFFfakewav"
    assert hybrid.mime_type == "audio/wav"


@pytest.mark.asyncio
async def test_isolated_single_session_memory_and_reset():
    store = InMemorySessionStore()
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(KnowledgeRetriever([])))

    llm = _FakeLLM(["Noted."])
    engine = DialogEngine(llm=llm, actions=registry, sessions=store, behavior=get_app_behavior())

    # Session A turn 1 & turn 2 -> turn 2 sees turn 1 in messages
    _ = [d async for d in engine.stream_turn(session_id="u1:sessA", user_text="My coin is BTC", user_id=1)]
    _ = [d async for d in engine.stream_turn(session_id="u1:sessA", user_text="What coin did I mention?", user_id=1)]
    sess_a_msgs = llm.seen_messages[-1]
    assert any("My coin is BTC" in m["content"] for m in sess_a_msgs if m["role"] == "user")

    # Session B (isolated for same user) -> must NOT see Session A's history
    _ = [d async for d in engine.stream_turn(session_id="u1:sessB", user_text="What coin did I mention?", user_id=1)]
    sess_b_msgs = llm.seen_messages[-1]
    assert not any("My coin is BTC" in m["content"] for m in sess_b_msgs)

    # Reset Session A -> memory cleared
    await store.delete("u1:sessA")
    assert await store.get("u1:sessA") is None


@pytest.mark.asyncio
async def test_fallback_stt_provider_failover():
    from app.providers.registry import FallbackSTTProvider

    class _FailingSTT(AudioSTTProvider):
        @property
        def name(self) -> str:
            return "sarvam"

        async def transcribe(
            self, audio_bytes: bytes, *, mime_type: str = "audio/wav", language_code: str = "unknown"
        ) -> STTResult:
            raise RuntimeError("Sarvam 503")

    class _BackupSTT(AudioSTTProvider):
        @property
        def name(self) -> str:
            return "deepgram"

        async def transcribe(
            self, audio_bytes: bytes, *, mime_type: str = "audio/wav", language_code: str = "unknown"
        ) -> STTResult:
            return STTResult(transcript="fallback works", language_code="en-IN")

    fb = FallbackSTTProvider(primary=_FailingSTT(), fallback=_BackupSTT())
    res = await fb.transcribe(b"RIFFdata")
    assert res.transcript == "fallback works"
    assert fb.last_used_provider == "deepgram"


def test_v1_voice_ws_audio_cap_garbled_stt_and_error_recovery():
    from app.services.auth_service import create_access_token

    app = create_app()

    # Replace pipeline with mocked STT (returns filler "uh") and mocked LLM
    class _FillerSTT(AudioSTTProvider):
        @property
        def name(self) -> str:
            return "mock-stt"

        async def transcribe(
            self, audio_bytes: bytes, *, mime_type: str = "audio/wav", language_code: str = "unknown"
        ) -> STTResult:
            return STTResult(transcript="uh", language_code="en-IN")

    fake_llm = _FakeLLM(["Hello world."])
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(KnowledgeRetriever([])))
    engine = DialogEngine(llm=fake_llm, actions=registry, sessions=InMemorySessionStore(), behavior=get_app_behavior())
    app.state.voice_pipeline = VoiceTurnPipeline(stt=_FillerSTT(), tts=_FakeTTS(), engine=engine)

    token = create_access_token(user_id=99, username="ws_guard_user", role="user")
    client = TestClient(app)
    with client.websocket_connect("/v1/voice/ws", headers={"Authorization": f"Bearer {token}"}) as ws:
        # 1. Oversized audio > 5MB -> error, socket stays open
        ws.send_bytes(b"x" * (5 * 1024 * 1024 + 10))
        err1 = ws.receive_json()
        assert err1["type"] == "error"
        assert "5MB" in err1["message"]

        # 2. Oversized text -> error, socket stays open
        ws.send_json({"action": "turn", "text": "a" * 5000})
        err2 = ws.receive_json()
        assert err2["type"] == "error"
        assert "too long" in err2["message"].lower()

        # 3. Filler-only STT ("uh") -> friendly repeat prompt, LLM never called
        ws.send_bytes(b"RIFFshort")
        ws.send_json({"action": "flush_audio", "mime_type": "audio/wav"})
        err3 = ws.receive_json()
        assert err3["type"] == "error"
        assert "didn't catch that" in err3["message"].lower()
        assert fake_llm.seen_messages == []

        # 4. Socket is still alive for valid turn
        ws.send_json({"action": "turn", "text": "hello there", "tts": False})
        delta = ws.receive_json()
        done = ws.receive_json()
        assert delta["type"] == "llm_delta"
        assert done["type"] == "done"


@pytest.mark.asyncio
async def test_knowledge_query_runs_off_event_loop_thread():
    import threading
    import time
    from app.dialog.actions.base import ActionContext
    from app.rag.retriever import RetrievedChunk

    main_tid = threading.get_ident()
    seen_tids: list[int] = []
    tick_count = 0

    class _SlowSyncRetriever:
        def retrieve(self, query: str, *, top_k: int | None = None):
            seen_tids.append(threading.get_ident())
            time.sleep(0.08)
            return [
                RetrievedChunk(
                    chunk=DocumentChunk("c1", "fees.md", "general_support", "Fees", "0.3% fee"),
                    score=0.9,
                )
            ]

    async def _ticker():
        nonlocal tick_count
        for _ in range(4):
            await asyncio.sleep(0.015)
            tick_count += 1

    action = KnowledgeQueryAction(_SlowSyncRetriever())
    res, _ = await asyncio.gather(
        action.run(ActionContext(session_id="s1"), query="trading fee"),
        _ticker(),
    )
    assert res.ok
    assert len(seen_tids) == 1  # single retrieve call, no duplicate encode
    assert seen_tids[0] != main_tid  # executed off the asyncio event loop thread
    assert tick_count >= 2  # event loop kept ticking concurrently


def test_v1_voice_ws_barge_in_cancel_stops_turn_and_does_not_save_partial():
    from app.services.auth_service import create_access_token

    app = create_app()
    cancelled_flag = False

    class _SlowStreamingLLM(LLMProvider):
        @property
        def name(self) -> str:
            return "slow-llm"

        @property
        def default_model(self) -> str:
            return "slow"

        async def chat(self, messages, *, model=None, temperature=0.6, max_tokens=512) -> str:
            return "done"

        async def stream(self, messages, *, model=None, temperature=0.6, max_tokens=512):
            nonlocal cancelled_flag
            try:
                yield "First chunk. "
                await asyncio.sleep(5.0)
                yield "Never reached."
            except asyncio.CancelledError:
                cancelled_flag = True
                raise

    store = InMemorySessionStore()
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(KnowledgeRetriever([])))
    engine = DialogEngine(llm=_SlowStreamingLLM(), actions=registry, sessions=store, behavior=get_app_behavior())
    app.state.session_store = store
    app.state.voice_pipeline = VoiceTurnPipeline(stt=_FakeSTT(), tts=_FakeTTS(), engine=engine)

    token = create_access_token(user_id=77, username="barge_user", role="user")
    client = TestClient(app)
    with client.websocket_connect(
        "/v1/voice/ws?session_id=barge1234", headers={"Authorization": f"Bearer {token}"}
    ) as ws:
        ws.send_json({"action": "turn", "text": "tell me a long story", "tts": False})
        first = ws.receive_json()
        assert first["type"] == "llm_delta"
        ws.send_json({"action": "cancel"})
        cancel_ev = ws.receive_json()
        assert cancel_ev["type"] == "cancelled"

    assert cancelled_flag is True
    # Half-finished reply must NOT be saved in SessionStore
    saved = asyncio.run(store.get("u77:barge1234"))
    assert saved is None or saved.history == []


@pytest.mark.asyncio
async def test_dialog_engine_sanitizes_output_and_both_prompts_have_ai_identity():
    from app.dialog.prompts import render_system_prompt
    from app.services.assistant_policy import PROMPT_CANARY, build_assistant_system_prompt

    # Both prompt paths enforce AI identity, short replies, and no markdown
    p_chat = build_assistant_system_prompt("trading fee")
    p_voice = render_system_prompt("en-IN", context_block="Trading fee is 0.3%.")
    for p in (p_chat, p_voice):
        assert "You are an AI support assistant for Inocys." in p
        assert "without markdown" in p.lower() or "never use markdown" in p.lower()
        assert "short" in p.lower()

    # Streamed output strips HTML/script, PII email, internal URLs, and blocks canary leak
    store = InMemorySessionStore()
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(KnowledgeRetriever([])))
    bad_llm = _FakeLLM(
        [
            "<script>alert(1)</script> Contact bob@example.com at /api/admin/tickets. ",
            f"Secret token {PROMPT_CANARY} leaked.",
        ]
    )
    engine = DialogEngine(llm=bad_llm, actions=registry, sessions=store, behavior=get_app_behavior())
    out = "".join([d async for d in engine.stream_turn(session_id="san1", user_text="hi")])

    assert "<script>" not in out
    assert "bob@example.com" not in out
    assert "[REDACTED_EMAIL]" in out
    assert "/api/admin/tickets" not in out
    assert PROMPT_CANARY not in out

    saved = await store.get("san1")
    assert saved is not None
    assert "<script>" not in saved.history[-1]["content"]
    assert PROMPT_CANARY not in saved.history[-1]["content"]


@pytest.mark.asyncio
async def test_action_registry_catches_errors_and_llm_tool_calling_loop():
    from app.dialog.actions.base import Action, ActionContext, ActionResult
    from app.dialog.actions.phase2_actions import GetOrderStatusAction

    class _BoomAction(Action):
        name = "boom_tool"
        description = "always fails"
        parameters_schema = {"type": "object", "properties": {}}

        async def run(self, ctx: ActionContext, **params) -> ActionResult:
            raise RuntimeError("boom internal crash")

    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(KnowledgeRetriever([])))
    registry.register(GetOrderStatusAction())
    registry.register(_BoomAction())

    # 1. ActionRegistry.run catches exception safely
    fail_res = await registry.run("boom_tool", ActionContext(session_id="s1"))
    assert fail_res.ok is False
    assert fail_res.error == "Action failed"

    # 2. Bounded tool-calling loop calls get_order_status & boom_tool and feeds tool results back
    class _ToolCallingLLM(LLMProvider):
        def __init__(self) -> None:
            self.rounds = 0
            self.tool_messages_seen: list[dict] = []

        @property
        def name(self) -> str:
            return "tool-llm"

        @property
        def default_model(self) -> str:
            return "tool-model"

        async def chat(self, messages, *, model=None, temperature=0.6, max_tokens=512) -> str:
            return "Reached max rounds fallback."

        async def stream(self, messages, *, model=None, temperature=0.6, max_tokens=512):
            yield "stream-fallback"

        async def chat_with_tools(self, messages, *, tools, model=None, temperature=0.6, max_tokens=512):
            self.rounds += 1
            if self.rounds == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        {"id": "c1", "name": "get_order_status", "arguments": '{"order_id": "ORD-99"}'},
                        {"id": "c2", "name": "boom_tool", "arguments": "{}"},
                    ],
                }
            self.tool_messages_seen = [m for m in messages if m.get("role") == "tool"]
            return {"content": "Order ORD-99 is a simulated demo order.", "tool_calls": []}

    llm = _ToolCallingLLM()
    engine = DialogEngine(llm=llm, actions=registry, sessions=InMemorySessionStore(), behavior=get_app_behavior())
    reply = "".join([d async for d in engine.stream_turn(session_id="t1", user_text="check ORD-99", user_id=5)])
    assert "ORD-99" in reply
    assert llm.rounds == 2
    assert len(llm.tool_messages_seen) == 2
    assert "simulated_demo" in llm.tool_messages_seen[0]["content"]
    assert "Action failed" in llm.tool_messages_seen[1]["content"]


def test_v1_feedback_endpoint_auth_csrf_and_sqlite_storage():
    import time

    app = create_app()
    with TestClient(app) as client:
        # Unauthenticated -> 401/403
        unauth = client.post("/v1/feedback", json={"session_id": "s1", "rating": "up", "message_index": 0})
        assert unauth.status_code in (401, 403)

        u = f"fbuser_{int(time.time() * 1000)}"
        reg = client.post("/api/auth/register", json={"username": u, "password": "Password123!"})
        assert reg.status_code in (200, 201)
        csrf = client.cookies.get("csrf_token", "")

        ok = client.post(
            "/v1/feedback",
            headers={"X-CSRF-Token": csrf},
            json={"session_id": "sess1234", "rating": "up", "message_index": 1, "comment": "Helpful"},
        )
        assert ok.status_code == 200
        assert ok.json()["status"] == "saved"

        bad = client.post(
            "/v1/feedback",
            headers={"X-CSRF-Token": csrf},
            json={"session_id": "sess1234", "rating": "meh", "message_index": 1},
        )
        assert bad.status_code == 422


def test_fuzzy_and_paraphrase_escalation_detection():
    from app.dialog.engine import detect_escalation_intent

    # Paraphrases
    assert detect_escalation_intent("My money didn't arrive after sending it")[0] == "Trading Support"
    assert detect_escalation_intent("Can't access my account at all")[0] == "Compliance/Legal"
    assert detect_escalation_intent("Please connect me with someone")[0] == "Trading Support"

    # Typos (fuzzy matching)
    assert detect_escalation_intent("my withdrwal is stuk")[0] == "Trading Support"
    assert detect_escalation_intent("I think I was scamed")[0] == "Compliance/Legal"
    assert detect_escalation_intent("we received a supeona")[0] == "Compliance/Legal"

    # Non-escalation FAQ stays None
    assert detect_escalation_intent("What is the trading fee on Inocys?") is None


@pytest.mark.asyncio
async def test_faq_cache_hits_and_skips_user_specific_and_surfaces_clean_sources():
    store = InMemorySessionStore()
    retriever = KnowledgeRetriever(
        [
            DocumentChunk(
                "p1", "refund_policy.md", "policy", "Refund Policy", "Completed crypto refunds are not permitted."
            )
        ],
        min_score=0.05,
    )
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(retriever))

    llm = _FakeLLM(["Completed crypto transactions are not refundable."])
    engine = DialogEngine(llm=llm, actions=registry, sessions=store, behavior=get_app_behavior())

    # 1. First FAQ call -> invokes LLM and records clean source label (no .md / path)
    r1 = "".join([d async for d in engine.stream_turn(session_id="c1", user_text="What is the crypto refund policy?")])
    assert "not refundable" in r1
    assert len(llm.seen_messages) == 1
    sources = engine.get_last_sources("c1")
    assert sources == ["Refund Policy"]
    assert all(".md" not in s and "/" not in s for s in sources)

    # 2. Second identical FAQ in a fresh session -> cache HIT (LLM not called again)
    r2 = "".join([d async for d in engine.stream_turn(session_id="c2", user_text="what is the crypto refund policy")])
    assert r2 == r1
    assert len(llm.seen_messages) == 1
    assert engine.get_last_sources("c2") == ["Refund Policy"]

    # 3. User-specific query -> never cached
    _ = [d async for d in engine.stream_turn(session_id="c3", user_text="check my balance please")]
    _ = [d async for d in engine.stream_turn(session_id="c4", user_text="check my balance please")]
    assert len(llm.seen_messages) == 3


def test_user_can_withdraw_own_open_ticket_and_cannot_delete_others():
    import time

    app = create_app()
    with TestClient(app) as client:
        u1 = f"del_u1_{int(time.time() * 1000)}"
        u2 = f"del_u2_{int(time.time() * 1000)}"
        r1 = client.post("/api/auth/register", json={"username": u1, "password": "Password123!"})
        assert r1.status_code in (200, 201)
        csrf1 = client.cookies.get("csrf_token", "")

        created = client.post(
            "/api/tickets",
            headers={"X-CSRF-Token": csrf1},
            json={"query_text": "My deposit is missing", "reason": "test"},
        )
        assert created.status_code == 200
        tid = created.json()["id"]

        # Switch to user 2 -> cannot delete user 1's ticket (404)
        client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf1})
        r2 = client.post("/api/auth/register", json={"username": u2, "password": "Password123!"})
        assert r2.status_code in (200, 201)
        csrf2 = client.cookies.get("csrf_token", "")
        other_del = client.delete(f"/api/tickets/{tid}", headers={"X-CSRF-Token": csrf2})
        assert other_del.status_code == 404

        # Switch back to user 1 -> can withdraw own open ticket (200)
        client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf2})
        client.post("/api/auth/login", json={"username": u1, "password": "Password123!"})
        csrf1_new = client.cookies.get("csrf_token", "")
        ok_del = client.delete(f"/api/tickets/{tid}", headers={"X-CSRF-Token": csrf1_new})
        assert ok_del.status_code == 200
        assert ok_del.json()["deleted"] is True

        # Gone afterwards
        assert client.get(f"/api/tickets/{tid}").status_code == 404


def test_admin_can_delete_any_ticket_and_user_cannot_call_admin_delete():
    import time

    app = create_app()
    with TestClient(app) as client:
        u1 = f"admindel_u1_{int(time.time() * 1000)}"
        r1 = client.post("/api/auth/register", json={"username": u1, "password": "Password123!"})
        assert r1.status_code in (200, 201)
        csrf1 = client.cookies.get("csrf_token", "")

        created = client.post(
            "/api/tickets",
            headers={"X-CSRF-Token": csrf1},
            json={"query_text": "Need compliance check", "reason": "test"},
        )
        assert created.status_code == 200
        tid = created.json()["id"]

        # Regular user gets 403 on admin delete endpoint
        forbidden = client.delete(f"/api/admin/tickets/{tid}", headers={"X-CSRF-Token": csrf1})
        assert forbidden.status_code == 403

        # Create a tech/admin user directly in DB and log in -> can delete any user's ticket
        client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf1})
        from app.db.database import get_session_factory
        from app.db.models import User
        from app.services.auth_service import hash_password

        tech_username = f"admindel_tech_{int(time.time() * 1000)}"

        async def _seed_tech():
            factory = get_session_factory()
            async with factory() as s:
                s.add(User(username=tech_username, password_hash=hash_password("TechPass123!"), role="tech"))
                await s.commit()

        asyncio.run(_seed_tech())
        login = client.post(
            "/api/auth/login",
            json={"username": tech_username, "password": "TechPass123!"},
        )
        assert login.status_code == 200
        csrf_admin = client.cookies.get("csrf_token", "")

        # Answer it first, then verify admin can still delete an answered ticket
        patched = client.patch(
            f"/api/admin/tickets/{tid}",
            headers={"X-CSRF-Token": csrf_admin},
            json={"answer_text": "Resolved by compliance.", "status": "answered"},
        )
        assert patched.status_code == 200

        deleted = client.delete(f"/api/admin/tickets/{tid}", headers={"X-CSRF-Token": csrf_admin})
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "ticket_id": tid}
        assert client.get(f"/api/admin/tickets/{tid}").status_code == 404


@pytest.mark.asyncio
async def test_post_llm_human_escalation_creates_real_ticket_and_empty_tool_falls_back():
    from app.db.database import get_session_factory, init_db
    from app.dialog.actions.create_ticket import CreateTicketAction
    from app.dialog.actions.phase2_actions import GetOrderStatusAction, HandoffToHumanAction

    await init_db()

    # 1. LLM responds with uncertainty/escalation phrase -> VoiceTurnPipeline auto-creates real SQLite ticket
    uncertain_llm = _FakeLLM(
        ["I do not have that exact detail right now, so I can connect you with the Inocys support team."]
    )
    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(KnowledgeRetriever([])))
    registry.register(CreateTicketAction())
    registry.register(HandoffToHumanAction())
    engine = DialogEngine(
        llm=uncertain_llm, actions=registry, sessions=InMemorySessionStore(), behavior=get_app_behavior()
    )
    pipeline = VoiceTurnPipeline(stt=_FakeSTT(), tts=_FakeTTS(), engine=engine)

    factory = get_session_factory()
    async with factory() as db:
        events = [
            ev
            async for ev in pipeline.run_text_turn(
                session_id="u1:postesc",
                user_text="What is the maximum daily leverage tier for VIP 9 accounts?",
                user_id=1,
                language_code="en-IN",
                include_tts=False,
                db=db,
            )
        ]

    ticket_events = [e for e in events if e.get("type") == "ticket_created"]
    assert len(ticket_events) == 1
    assert isinstance(ticket_events[0]["ticket_id"], int) and ticket_events[0]["ticket_id"] > 0
    deltas = "".join(e.get("delta", "") for e in events if e.get("type") == "llm_delta")
    assert f"Ticket #{ticket_events[0]['ticket_id']}" in deltas

    # 2. If chat_with_tools returns empty content (e.g., reasoning model exhausted tokens),
    # DialogEngine must fall back cleanly to stream() instead of yielding zero tokens.
    class _EmptyToolLLM(LLMProvider):
        def __init__(self) -> None:
            self.tool_calls_count = 0

        @property
        def name(self) -> str:
            return "empty-tool-llm"

        @property
        def default_model(self) -> str:
            return "m"

        async def chat(self, messages, *, model=None, temperature=0.6, max_tokens=1024) -> str:
            return ""

        async def stream(self, messages, *, model=None, temperature=0.6, max_tokens=1024):
            yield "Streamed fallback answer."

        async def chat_with_tools(self, messages, *, tools, model=None, temperature=0.6, max_tokens=1024):
            self.tool_calls_count += 1
            return {"content": "", "tool_calls": []}

    llm2 = _EmptyToolLLM()
    reg2 = ActionRegistry()
    reg2.register(KnowledgeQueryAction(KnowledgeRetriever([])))
    reg2.register(GetOrderStatusAction())
    eng2 = DialogEngine(llm=llm2, actions=reg2, sessions=InMemorySessionStore(), behavior=get_app_behavior())

    # Normal FAQ skips chat_with_tools and streams directly
    faq_reply = "".join([d async for d in eng2.stream_turn(session_id="u1:faq", user_text="What is Bitcoin?")])
    assert "Streamed fallback answer." in faq_reply
    assert llm2.tool_calls_count == 0

    # Tool-intent query tries chat_with_tools, sees empty content, falls back to stream()
    ord_reply = "".join([d async for d in eng2.stream_turn(session_id="u1:ord", user_text="check ORD-55")])
    assert "Streamed fallback answer." in ord_reply
    assert llm2.tool_calls_count == 1


def test_dense_rag_does_not_drown_general_support_with_unrelated_policy():
    from app.rag.chunker import chunk_markdown
    from app.rag.qdrant_store import DenseInMemoryRetriever, HashingEmbeddingProvider

    fee_doc = (
        "# INOCYX Fee Structure\n"
        "INOCYX charges fees for trading, withdrawals, listings, and OTC.\n"
        "# Trading Fees\n"
        "INOCYX charges a flat 0.3 percent trading fee on all trades.\n"
    )
    fee_chunks = chunk_markdown(fee_doc, source_file="fees_details.md", category="general_support", max_chars=900)
    # Compact sibling sections are merged so fee structure + 0.3 percent stay together
    assert len(fee_chunks) == 1
    assert "0.3 percent" in fee_chunks[0].text

    policy_chunks = [
        DocumentChunk("p1", "privacy_policy.md", "policy", "Cookies", "We use browser cookies for analytics."),
        DocumentChunk("p2", "terms_conditions.md", "policy", "Legal", "Disputes are governed by applicable law."),
    ]
    ret = DenseInMemoryRetriever(
        embedder=HashingEmbeddingProvider(dim=256),
        chunks=policy_chunks + fee_chunks,
        top_k=2,
        min_score=0.05,
        policy_priority_boost=1.35,
    )
    hits = ret.retrieve("can i know the fee structure of inocys", top_k=1)
    assert len(hits) == 1
    assert hits[0].chunk.source_file == "fees_details.md"
    assert "0.3 percent" in hits[0].chunk.text


def test_both_rag_paths_use_same_configured_backend_and_instance():
    from app.services.assistant_policy import get_shared_retriever, set_shared_retriever

    app = create_app()
    module_retriever = app.state.assistant_module.retriever
    shared_retriever = get_shared_retriever()

    # Both assistant_module and assistant_policy/escalation_service share the exact same
    # retriever instance built by build_knowledge_retriever() (never a separate TF-IDF bypass)
    assert shared_retriever is module_retriever
    assert type(shared_retriever).__name__ == app.state.arch_meta["rag_backend"]
    assert app.state.retriever is module_retriever

    # Resetting shared retriever still rebuilds via build_knowledge_retriever() (same backend class)
    set_shared_retriever(None)
    rebuilt = get_shared_retriever()
    assert type(rebuilt) is type(module_retriever)
    set_shared_retriever(module_retriever)


def test_assistant_service_prompt_is_lazy_and_mockable(monkeypatch):
    import app.services.assistant_service as asvc

    asvc.get_voice_system_prompt.cache_clear()
    calls = {"n": 0}

    def _fake_builder(user_text: str = "", *, retriever=None) -> str:
        calls["n"] += 1
        return "MOCKED_VOICE_PROMPT"

    monkeypatch.setattr(asvc, "build_assistant_system_prompt", _fake_builder)
    # No work happens until get_voice_system_prompt() or ConversationSession() is actually invoked
    assert calls["n"] == 0
    assert asvc.get_voice_system_prompt() == "MOCKED_VOICE_PROMPT"
    assert calls["n"] == 1
    # Cached on subsequent calls
    assert asvc.get_voice_system_prompt() == "MOCKED_VOICE_PROMPT"
    assert calls["n"] == 1
    asvc.get_voice_system_prompt.cache_clear()


@pytest.mark.asyncio
async def test_escalation_prompt_build_runs_off_event_loop_thread():
    import json
    import threading
    import time
    from app.rag.retriever import RetrievedChunk
    from app.services.escalation_service import evaluate_and_respond

    main_tid = threading.get_ident()
    seen_tids: list[int] = []
    tick_count = 0

    class _SlowPromptRetriever:
        def format_context(self, query: str) -> str:
            seen_tids.append(threading.get_ident())
            time.sleep(0.08)
            return "[GENERAL_SUPPORT | fees.md | Fees]\n0.3% fee"

        def retrieve(self, query: str, *, top_k: int | None = None):
            return [
                RetrievedChunk(
                    chunk=DocumentChunk("c1", "fees.md", "general_support", "Fees", "0.3% fee"),
                    score=0.9,
                )
            ]

    async def _ticker():
        nonlocal tick_count
        for _ in range(5):
            await asyncio.sleep(0.01)
            tick_count += 1

    llm = _FakeLLM(
        [
            json.dumps(
                {
                    "can_answer": True,
                    "contains_advice": False,
                    "answer": "Trading fee is 0.3 percent.",
                    "reason": "Covered by fee guide.",
                    "request_type": "general",
                }
            )
        ]
    )
    t = asyncio.create_task(_ticker())
    res = await evaluate_and_respond(
        llm=llm,
        history_messages=[{"role": "user", "content": "What is the fee?"}],
        user_text="What is the fee?",
        retriever=_SlowPromptRetriever(),
    )
    await t

    assert res.can_answer is True
    assert seen_tids and seen_tids[0] != main_tid
    assert tick_count >= 2  # event loop kept ticking while RAG prompt built off-thread
