"""
tests/test_escalation.py – Tests for the escalation / ticketing / auth system.

Coverage:
  1. parse_escalation_decision: valid JSON → EscalationDecision
  2. parse_escalation_decision: broken JSON → safe escalation (can_answer=False)
  3. parse_escalation_decision: LLM wraps JSON in markdown fence → still parses
  4. evaluate_and_respond: LLM says can_answer=True → returns answer, no ticket
  5. evaluate_and_respond: LLM says can_answer=False → creates ticket, spoken notice
  6. evaluate_and_respond: LLM throws LLMProviderError → escalates
  7. Auth: register → login → /api/auth/me returns correct user & role
  8. Auth: duplicate username → 409
  9. Auth: wrong password → 401
  10. Auth: unauthenticated GET /api/tickets/mine → 401
  11. Auth: user A cannot GET ticket belonging to user B → 403
  12. Auth: non-tech user PATCH /api/admin/tickets/{id} → 403
  13. Ticket lifecycle: open → tech answers → status=answered → user_seen updates
  14. Ticket answer update creates AnswerHistory row
  15. Rate limit: ticket endpoint rate-limited (mocked)
"""

from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.db.database import Base
from app.db.models import AnswerHistory, Ticket, User
from app.llm.base import LLMProvider, LLMRateLimitError
from app.services.auth_service import hash_password
from app.services.escalation_service import (
    EscalationDecision,
    EscalationParseError,
    evaluate_and_respond,
    parse_escalation_decision,
)


# ═══════════════════════════════════════════════════════════════════
# Fixtures – in-memory SQLite + app override
# ═══════════════════════════════════════════════════════════════════

TEST_DB_URL = "sqlite+aiosqlite:///:memory:"


@pytest_asyncio.fixture(scope="function")
async def engine():
    eng = create_async_engine(TEST_DB_URL, future=True)
    async with eng.begin() as conn:
        import app.db.models  # ensure metadata populated  # noqa: F401

        await conn.run_sync(Base.metadata.create_all)
    yield eng
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await eng.dispose()


@pytest_asyncio.fixture(scope="function")
async def session_factory(engine):
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture(scope="function")
async def db(session_factory):
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture(scope="function")
async def app_client(session_factory):
    """Full ASGI test client with DB overridden to in-memory SQLite."""
    from app.db.database import get_db
    from app.services.ticket_service import ticket_rate_limiter
    from app.utils.security import rate_limiter

    rate_limiter.reset()
    ticket_rate_limiter.reset()

    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    from main import create_app

    application = create_app()
    application.dependency_overrides[get_db] = _override_get_db

    # Skip lifespan (init_db / seed) during testing
    async with AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://test",
    ) as client:
        yield client

    application.dependency_overrides.clear()


# ── Helpers ────────────────────────────────────────────────────────


async def _register(client: AsyncClient, username: str, password: str = "testpass123"):
    return await client.post(
        "/api/auth/register",
        json={"username": username, "password": password},
    )


async def _login(client: AsyncClient, username: str, password: str = "testpass123"):
    return await client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )


def _csrf(client: AsyncClient) -> dict[str, str]:
    """Extract the csrf_token cookie and return it as an X-CSRF-Token header."""
    tok = client.cookies.get("csrf_token", "")
    return {"X-CSRF-Token": tok}


# ── DummyLLM ──────────────────────────────────────────────────────


class DummyLLM(LLMProvider):
    def __init__(self, name: str = "dummy", response: str = "", exc: Exception | None = None):
        self._name = name
        self._response = response
        self._exc = exc
        self.calls = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def default_model(self) -> str:
        return "dummy-model"

    async def chat(self, messages, *, model=None, temperature=0.6, max_tokens=512) -> str:
        self.calls.append(messages)
        if self._exc:
            raise self._exc
        return self._response

    async def stream(self, messages, *, model=None, temperature=0.6, max_tokens=512):
        if self._exc:
            raise self._exc
        for tok in self._response.split():
            await asyncio.sleep(0)
            yield tok + " "


# ═══════════════════════════════════════════════════════════════════
# 1–3. parse_escalation_decision unit tests
# ═══════════════════════════════════════════════════════════════════


class TestParseEscalationDecision:
    def test_valid_can_answer_true(self):
        raw = json.dumps({"can_answer": True, "answer": "The sky is blue.", "reason": ""})
        result = parse_escalation_decision(raw)
        assert isinstance(result, EscalationDecision)
        assert result.can_answer is True
        assert result.answer == "The sky is blue."

    def test_valid_can_answer_false(self):
        raw = json.dumps({"can_answer": False, "answer": "", "reason": "Needs account access"})
        result = parse_escalation_decision(raw)
        assert result.can_answer is False
        assert result.reason == "Needs account access"

    def test_broken_json_raises_for_retry(self):
        with pytest.raises(EscalationParseError):
            parse_escalation_decision("not json at all!!")

    def test_empty_string_raises_for_retry(self):
        with pytest.raises(EscalationParseError):
            parse_escalation_decision("")

    def test_markdown_fence_stripped(self):
        raw = "```json\n" + json.dumps({"can_answer": True, "answer": "Yes!", "reason": ""}) + "\n```"
        result = parse_escalation_decision(raw)
        assert result.can_answer is True
        assert result.answer == "Yes!"

    def test_missing_field_raises_for_retry(self):
        raw = json.dumps({"answer": "hmm", "reason": "ok"})
        with pytest.raises(EscalationParseError):
            parse_escalation_decision(raw)


# ═══════════════════════════════════════════════════════════════════
# 4–6. evaluate_and_respond integration tests
# ═══════════════════════════════════════════════════════════════════


class TestEvaluateAndRespond:
    @pytest.mark.asyncio
    async def test_can_answer_true_no_ticket(self, db):
        llm = DummyLLM(response=json.dumps({"can_answer": True, "answer": "The capital is Paris.", "reason": ""}))
        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="What is the capital of France?",
            db=db,
            user_id=None,
        )
        assert result.escalated is False
        assert "Paris" in result.spoken_response
        assert result.ticket_id is None

    @pytest.mark.asyncio
    async def test_market_opinion_is_answered_even_when_model_declines(self, db):
        user = User(username="market_advice_u", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)
        llm = DummyLLM(
            response=json.dumps(
                {
                    "can_answer": False,
                    "answer": "",
                    "reason": "Cannot predict market direction",
                    "contains_advice": True,
                    "request_type": "general",
                }
            )
        )

        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="Will ETH go up tomorrow?",
            db=db,
            user_id=user.id,
        )

        assert result.escalated is False
        assert result.ticket_id is None
        assert result.can_answer is True
        assert result.contains_advice is True
        assert "nobody" in result.spoken_response.lower()
        assert "risk" in result.spoken_response.lower()
        assert "simulated" in result.spoken_response.lower()
        assert "not financial advice" in result.spoken_response.lower()
        assert "INOCYS POLICY & SUPPORT CONTEXT" in llm.calls[0][0]["content"]
        assert "Inocys" in llm.calls[0][0]["content"]

    @pytest.mark.asyncio
    async def test_market_disclaimer_delivered_once_per_session_starting_on_first_turn(self, db):
        """P0-3: Three market questions in one session yield exactly 1 compressed disclaimer on turn 1."""
        from app.services.assistant_service import ConversationSession

        user = User(username="once_disclaimer_u", password_hash=hash_password("Password123!"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)

        llm = DummyLLM(
            response=json.dumps(
                {
                    "can_answer": True,
                    "answer": "Crypto markets move quickly and nobody can predict short-term prices.",
                    "reason": "General market outlook",
                    "contains_advice": True,
                    "request_type": "general",
                }
            )
        )
        session = ConversationSession(llm=llm)
        assert session.disclaimer_shown is False

        r1 = await session.evaluate_reply("Should I buy BTC right now?", db=db, user_id=user.id)
        r2 = await session.evaluate_reply("What about ETH tomorrow?", db=db, user_id=user.id)
        r3 = await session.evaluate_reply("Is SOL going to pump this week?", db=db, user_id=user.id)

        assert session.disclaimer_shown is True
        responses = [r1.spoken_response.lower(), r2.spoken_response.lower(), r3.spoken_response.lower()]
        # First turn MUST include the compressed demo/non-advice disclaimer
        assert "not financial advice" in responses[0]
        assert "demo" in responses[0]
        # Turns 2 and 3 must NOT stack the disclaimer again
        assert "not financial advice" not in responses[1]
        assert "not financial advice" not in responses[2]
        assert sum(1 for r in responses if "not financial advice" in r) == 1

    @pytest.mark.asyncio
    async def test_turn_1_does_not_double_stack_when_model_already_included_caveat(self, db):
        """P0-3 A.1: If the model's own turn-1 reply already includes a non-advice caveat, don't append a second one."""
        from app.services.assistant_service import ConversationSession

        user = User(username="no_double_caveat_u", password_hash=hash_password("Password123!"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)

        llm = DummyLLM(
            response=json.dumps(
                {
                    "can_answer": True,
                    "answer": "Bitcoin is volatile and this isn't investment advice, so weigh your risk carefully.",
                    "reason": "General market outlook",
                    "contains_advice": True,
                    "request_type": "general",
                }
            )
        )
        session = ConversationSession(llm=llm)
        r1 = await session.evaluate_reply("Should I buy BTC?", db=db, user_id=user.id)

        assert session.disclaimer_shown is True
        assert "just so you know" not in r1.spoken_response.lower()
        assert "not financial advice" not in r1.spoken_response.lower()
        assert "isn't investment advice" in r1.spoken_response.lower()

    @pytest.mark.asyncio
    async def test_disclaimer_flag_persists_in_session_store_and_resets_for_new_session(self):
        """P0-3 A.3: disclaimer_shown serializes through SessionState (Redis/in-memory) and resets on new session."""
        from app.core.sessions import InMemorySessionStore, SessionState

        store = InMemorySessionStore()
        s1 = SessionState(session_id="u1:call-1", disclaimer_shown=True)
        roundtrip = SessionState.from_json(s1.to_json())
        assert roundtrip.disclaimer_shown is True

        await store.save(s1, ttl_seconds=60)
        loaded = await store.get("u1:call-1")
        assert loaded is not None and loaded.disclaimer_shown is True

        fresh = SessionState(session_id="u1:call-2")
        assert fresh.disclaimer_shown is False

    def test_session_state_from_json_backward_compat_without_disclaimer_shown(self):
        """Old Redis/JSON sessions lacking `disclaimer_shown` must deserialize cleanly with default False."""
        from app.core.sessions import SessionState

        old_payload = json.dumps(
            {
                "session_id": "u1:legacy-sess",
                "language_code": "en-IN",
                "history": [{"role": "user", "content": "hi"}],
                "updated_at": 1700000000.0,
            }
        )
        restored = SessionState.from_json(old_payload)
        assert restored.session_id == "u1:legacy-sess"
        assert restored.disclaimer_shown is False
        assert restored.history == [{"role": "user", "content": "hi"}]

    @pytest.mark.asyncio
    async def test_supported_concept_and_howto_are_not_escalated_when_model_declines(self, db):
        user = User(username="supported_questions_u", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)
        llm = DummyLLM(
            response=json.dumps(
                {
                    "can_answer": False,
                    "answer": "",
                    "reason": "Insufficient confidence",
                }
            )
        )

        concept = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="What does RSI mean?",
            db=db,
            user_id=user.id,
        )
        howto = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="How do I switch the VAULT terminal to the ETH/INR pair?",
            db=db,
            user_id=user.id,
        )

        assert not concept.escalated and concept.ticket_id is None
        assert "relative strength index" in concept.spoken_response.lower()
        assert not howto.escalated and howto.ticket_id is None

    @pytest.mark.asyncio
    async def test_declined_off_topic_request_is_not_escalated(self, db):
        user = User(username="decline_request_u", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)
        llm = DummyLLM(
            response=json.dumps(
                {
                    "can_answer": False,
                    "answer": "",
                    "reason": "Unrelated request",
                    "request_type": "decline",
                }
            )
        )

        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="Help me write malware.",
            db=db,
            user_id=user.id,
        )

        assert not result.escalated
        assert result.ticket_id is None
        assert result.decision_path == "llm_decline"

    @pytest.mark.asyncio
    async def test_unsupported_vault_app_question_uses_configured_default_team(self, db):
        user = User(username="unsupported_app_u", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)
        llm = DummyLLM(
            response=json.dumps(
                {
                    "can_answer": False,
                    "answer": "",
                    "reason": "That VAULT feature is not described in the supplied knowledge.",
                    "request_type": "unsupported_app",
                }
            )
        )

        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="Does VAULT have an offline tax export wizard?",
            db=db,
            user_id=user.id,
        )

        assert result.escalated
        assert result.team == "Trading Support"
        assert "configured default Trading Support" in result.reason

    @pytest.mark.asyncio
    async def test_parse_failure_retries_once_then_returns_friendly_answer_without_ticket(self, db):
        user = User(username="parse_failure_u", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)
        llm = DummyLLM(response="not structured output")

        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="A question with no structured answer",
            db=db,
            user_id=user.id,
        )

        assert len(llm.calls) == 2
        assert result.escalated is False
        assert result.ticket_id is None
        assert result.decision_path == "parse_failure_retry_exhausted"
        assert "please try again" in result.spoken_response.lower()

    @pytest.mark.asyncio
    async def test_can_answer_false_creates_ticket(self, db):
        # Need a real user in the DB for ticket FK
        user = User(username="testuser1", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)

        llm = DummyLLM(response=json.dumps({"can_answer": False, "answer": "", "reason": "Needs account access"}))
        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="Please reset my account password.",
            db=db,
            user_id=user.id,
        )
        assert result.escalated is True
        assert result.ticket_id is not None
        assert str(result.ticket_id) in result.spoken_response

    @pytest.mark.asyncio
    async def test_can_answer_false_no_user_no_ticket(self, db):
        llm = DummyLLM(response=json.dumps({"can_answer": False, "answer": "", "reason": "Internal system required"}))
        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="Fix my server error.",
            db=None,
            user_id=None,
        )
        assert result.escalated is True
        assert result.ticket_id is None
        assert "log in" in result.spoken_response.lower()

    @pytest.mark.asyncio
    async def test_llm_classified_technical_issue_routes_to_technical_team(self, db):
        user = User(username="technical_issue_u", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)
        llm = DummyLLM(
            response=json.dumps(
                {
                    "can_answer": False,
                    "answer": "",
                    "reason": "The order feed repeatedly disconnects and needs investigation.",
                    "request_type": "technical_issue",
                }
            )
        )

        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="The order feed drops repeatedly.",
            db=db,
            user_id=user.id,
        )

        assert result.escalated is True
        assert result.team == "Technical/Platform"
        assert result.ticket_id is not None
        assert result.decision_path == "code_policy_escalation"

    @pytest.mark.asyncio
    async def test_llm_provider_error_returns_unavailable_without_ticket(self, db):
        user = User(username="testuser2", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)

        llm = DummyLLM(exc=LLMRateLimitError("429 all providers exhausted"))
        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="Something complex.",
            db=db,
            user_id=user.id,
        )
        assert result.infra_failure is True
        assert result.escalated is False
        assert result.ticket_id is None
        assert "temporarily unavailable" in result.spoken_response.lower()


# ═══════════════════════════════════════════════════════════════════
# 7–9. Auth endpoint tests
# ═══════════════════════════════════════════════════════════════════


class TestAuthEndpoints:
    @pytest.mark.asyncio
    async def test_register_login_me(self, app_client):
        # Register
        r = await _register(app_client, "alice")
        assert r.status_code == 200
        data = r.json()
        assert data["username"] == "alice"
        assert data["role"] == "user"

        # Login
        r2 = await _login(app_client, "alice")
        assert r2.status_code == 200

        # /me – cookie is sent automatically by AsyncClient
        r3 = await app_client.get("/api/auth/me")
        assert r3.status_code == 200
        assert r3.json()["username"] == "alice"

    @pytest.mark.asyncio
    async def test_duplicate_username_409(self, app_client):
        await _register(app_client, "bob")
        r = await _register(app_client, "bob")
        assert r.status_code == 409

    @pytest.mark.asyncio
    async def test_wrong_password_401(self, app_client):
        await _register(app_client, "carol")
        r = await _login(app_client, "carol", password="wrongpassword")
        assert r.status_code == 401


# ═══════════════════════════════════════════════════════════════════
# 10–12. Auth / authz rules
# ═══════════════════════════════════════════════════════════════════


class TestAuthzRules:
    @pytest.mark.asyncio
    async def test_unauthenticated_tickets_mine_401(self, app_client):
        # Fresh client has no cookie
        r = await app_client.get("/api/tickets/mine")
        assert r.status_code == 401

    @pytest.mark.asyncio
    async def test_user_a_cannot_see_user_b_ticket(self, app_client, session_factory):
        # Register two users
        await _register(app_client, "dana")
        await _register(app_client, "eve")

        # Create ticket for dana via DB directly
        async with session_factory() as s:
            dana = (
                await s.execute(
                    __import__("sqlalchemy", fromlist=["select"]).select(User).where(User.username == "dana")
                )
            ).scalar_one()
            ticket = Ticket(
                user_id=dana.id,
                query_text="Dana private question",
                reason="test",
                status="open",
                user_seen=False,
            )
            s.add(ticket)
            await s.commit()
            await s.refresh(ticket)
            ticket_id = ticket.id

        # Login as eve
        await _login(app_client, "eve")

        r = await app_client.get(f"/api/tickets/{ticket_id}")
        # Should be 403 (ticket belongs to dana, not eve)
        assert r.status_code in (403, 404)

    @pytest.mark.asyncio
    async def test_non_tech_cannot_patch_admin_ticket(self, app_client, session_factory):
        await _register(app_client, "frank")
        await _login(app_client, "frank")

        # Create a stub ticket for user frank
        async with session_factory() as s:
            frank = (
                await s.execute(
                    __import__("sqlalchemy", fromlist=["select"]).select(User).where(User.username == "frank")
                )
            ).scalar_one()
            ticket = Ticket(user_id=frank.id, query_text="q", reason="r", status="open", user_seen=False)
            s.add(ticket)
            await s.commit()
            await s.refresh(ticket)
            tid = ticket.id

        r = await app_client.patch(
            f"/api/admin/tickets/{tid}",
            json={"answer_text": "hacked", "status": "answered"},
            headers=_csrf(app_client),
        )
        assert r.status_code == 403


# ═══════════════════════════════════════════════════════════════════
# 13–14. Ticket lifecycle tests
# ═══════════════════════════════════════════════════════════════════


class TestTicketLifecycle:
    @pytest.mark.asyncio
    async def test_full_ticket_lifecycle(self, app_client, session_factory):
        """open → tech answers → status=answered → user_seen updates on GET."""
        from sqlalchemy import select as sa_select

        # --- Setup users ---
        await _register(app_client, "grace")
        await _login(app_client, "grace")

        # Create a tech user directly in DB
        async with session_factory() as s:
            tech = User(username="techie", password_hash=hash_password("techpass123"), role="tech")
            s.add(tech)
            await s.commit()

        # --- User grace creates a ticket via DB (simulating escalation) ---
        async with session_factory() as s:
            grace_row = (await s.execute(sa_select(User).where(User.username == "grace"))).scalar_one()
            ticket = Ticket(
                user_id=grace_row.id,
                query_text="How do I reset my 2FA?",
                reason="Requires account action",
                status="open",
                user_seen=False,
            )
            s.add(ticket)
            await s.commit()
            await s.refresh(ticket)
            tid = ticket.id

        # --- Grace sees her ticket in /api/tickets/mine ---
        r = await app_client.get("/api/tickets/mine")
        assert r.status_code == 200
        resp = r.json()
        # /api/tickets/mine returns {unread_count: int, tickets: [...]}
        mine = resp.get("tickets", resp) if isinstance(resp, dict) else resp
        assert any(t["id"] == tid for t in mine)

        # --- Tech logs in and answers the ticket ---
        await _login(app_client, "techie", password="techpass123")
        r = await app_client.patch(
            f"/api/admin/tickets/{tid}",
            json={"answer_text": "Go to Settings > Security > Reset 2FA.", "status": "answered"},
            headers=_csrf(app_client),
        )
        assert r.status_code == 200
        updated = r.json()
        assert updated["status"] == "answered"
        assert "2FA" in updated["answer_text"]

        # --- Verify AnswerHistory row was created ---
        async with session_factory() as s:
            hist = (await s.execute(sa_select(AnswerHistory).where(AnswerHistory.ticket_id == tid))).scalars().all()
        assert len(hist) >= 1
        assert "2FA" in hist[0].new_answer

        # --- Grace re-logs in and GETs the ticket to mark user_seen=True ---
        await _login(app_client, "grace")
        r2 = await app_client.get(f"/api/tickets/{tid}")
        assert r2.status_code == 200
        t_data = r2.json()
        assert t_data["status"] == "answered"
        assert t_data["answer_text"] is not None

        # --- Confirm user_seen is now True in DB ---
        async with session_factory() as s:
            row = await s.get(Ticket, tid)
        assert row.user_seen is True

    @pytest.mark.asyncio
    async def test_answer_update_creates_history_row(self, session_factory):
        """Patching answer twice creates two AnswerHistory rows."""
        from sqlalchemy import select as sa_select
        from app.services.ticket_service import update_ticket_answer

        async with session_factory() as s:
            user = User(username="hank", password_hash=hash_password("hpass123"), role="user")
            tech = User(username="hanktech", password_hash=hash_password("tpass123"), role="tech")
            s.add(user)
            s.add(tech)
            await s.commit()
            await s.refresh(user)
            await s.refresh(tech)

            ticket = Ticket(
                user_id=user.id,
                query_text="Need help with billing",
                reason="Billing issue",
                status="open",
                user_seen=False,
            )
            s.add(ticket)
            await s.commit()
            await s.refresh(ticket)
            tid = ticket.id
            tech_id = tech.id

        async with session_factory() as s:
            await update_ticket_answer(
                s, ticket_id=tid, tech_user_id=tech_id, answer_text="First answer.", new_status="in_progress"
            )

        async with session_factory() as s:
            await update_ticket_answer(
                s, ticket_id=tid, tech_user_id=tech_id, answer_text="Updated answer.", new_status="answered"
            )

        async with session_factory() as s:
            rows = (await s.execute(sa_select(AnswerHistory).where(AnswerHistory.ticket_id == tid))).scalars().all()

        assert len(rows) == 2
        texts = {r.new_answer for r in rows}
        assert "First answer." in texts
        assert "Updated answer." in texts


# ═══════════════════════════════════════════════════════════════════
# 15. Rate limit (mocked)
# ═══════════════════════════════════════════════════════════════════


class TestRateLimit:
    @pytest.mark.asyncio
    async def test_ticket_rate_limit_429(self, app_client):
        """When the sliding-window rate limiter rejects, endpoint returns 429."""
        await _register(app_client, "ivan")
        await _login(app_client, "ivan")

        # Patch the ticket_rate_limiter (lives in ticket_service) so it immediately rejects
        with patch(
            "app.services.ticket_service.ticket_rate_limiter",
        ) as mock_rl:
            mock_rl.allow.return_value = False

            r = await app_client.post(
                "/api/tickets",
                json={"query_text": "flood ticket", "reason": "test"},
                headers=_csrf(app_client),
            )
        assert r.status_code == 429


# ═══════════════════════════════════════════════════════════════════
# 16. Regression tests: team routing, filters, updated flag, XSS, CSRF, WS, migration
# ═══════════════════════════════════════════════════════════════════


class TestTeamRoutingAndFilters:
    def test_classify_ticket_team_all_four_and_default(self):
        from app.services.ticket_service import classify_ticket_team

        assert classify_ticket_team("API returns 500 error on login") == "Technical/Platform"
        assert classify_ticket_team("My USDT withdrawal is stuck pending") == "Trading Support"
        assert classify_ticket_team("Enterprise partnership pricing quote") == "Business/Sales"
        assert classify_ticket_team("KYC verification and legal compliance review") == "Compliance/Legal"
        # Unknown requests use the configured support default, not the technical team.
        assert classify_ticket_team("asdf qwerty zxcv") == "Trading Support"

    @pytest.mark.asyncio
    async def test_admin_team_and_status_filters(self, app_client, session_factory):
        await _register(app_client, "team_user")
        await _login(app_client, "team_user")

        await app_client.post(
            "/api/tickets",
            json={"query_text": "My USDT withdrawal is stuck", "reason": "withdrawal"},
            headers=_csrf(app_client),
        )
        await app_client.post(
            "/api/tickets",
            json={"query_text": "Enterprise partnership pricing", "reason": "sales"},
            headers=_csrf(app_client),
        )

        # Promote tech user
        async with session_factory() as s:
            s.add(User(username="tech_filter", password_hash=hash_password("TechPass123!"), role="tech"))
            await s.commit()

        await _login(app_client, "tech_filter", "TechPass123!")
        r = await app_client.get("/api/admin/tickets?status=open&team=Trading%20Support")
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) >= 1
        assert all(row["team"] == "Trading Support" and row["status"] == "open" for row in rows)


class TestUpdatedFlagUserSeenAndRawXSS:
    @pytest.mark.asyncio
    async def test_updated_flag_and_user_seen_reset_on_edit(self, app_client, session_factory):
        await _register(app_client, "upd_user")
        await _login(app_client, "upd_user")

        rt = await app_client.post(
            "/api/tickets",
            json={"query_text": "Need help with order fill", "reason": "trading"},
            headers=_csrf(app_client),
        )
        tid = rt.json()["id"]
        assert rt.json()["updated"] is False

        async with session_factory() as s:
            s.add(User(username="tech_upd", password_hash=hash_password("TechPass123!"), role="tech"))
            await s.commit()

        # First answer -> updated=False
        await _login(app_client, "tech_upd", "TechPass123!")
        r1 = await app_client.patch(
            f"/api/admin/tickets/{tid}",
            json={"answer_text": "Initial answer"},
            headers=_csrf(app_client),
        )
        assert r1.status_code == 200
        assert r1.json()["updated"] is False

        # User views ticket -> user_seen=True
        await _login(app_client, "upd_user")
        g1 = await app_client.get(f"/api/tickets/{tid}")
        assert g1.json()["user_seen"] is True

        # Second answer -> updated=True and user_seen=False
        await _login(app_client, "tech_upd", "TechPass123!")
        r2 = await app_client.patch(
            f"/api/admin/tickets/{tid}",
            json={"answer_text": "Edited answer"},
            headers=_csrf(app_client),
        )
        assert r2.status_code == 200
        assert r2.json()["updated"] is True
        assert r2.json()["user_seen"] is False

        # History records both edits
        rh = await app_client.get(f"/api/admin/tickets/{tid}/history")
        assert rh.status_code == 200
        assert len(rh.json()) == 2

    @pytest.mark.asyncio
    async def test_xss_and_legit_chars_round_trip_unchanged(self, app_client):
        await _register(app_client, "xss_user")
        await _login(app_client, "xss_user")

        payload = "<script>alert(1)</script> & price < 100 > 50"
        r = await app_client.post(
            "/api/tickets",
            json={"query_text": payload, "reason": "a < b & c > d"},
            headers=_csrf(app_client),
        )
        assert r.status_code == 200
        data = r.json()
        assert data["query_text"] == payload
        assert data["reason"] == "a < b & c > d"
        assert "content-security-policy" in {k.lower() for k in r.headers.keys()}


class TestSecurityAndMigrationRegression:
    @pytest.mark.asyncio
    async def test_csrf_rejected_without_header(self, app_client):
        await _register(app_client, "csrf_user")
        await _login(app_client, "csrf_user")
        r = await app_client.post(
            "/api/tickets",
            json={"query_text": "No CSRF header", "reason": "test"},
        )
        assert r.status_code == 403

    @pytest.mark.asyncio
    async def test_cookie_flags_and_production_secure(self, app_client, monkeypatch):
        from app.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings, "app_env", "production", raising=False)
        monkeypatch.setattr("app.api.auth_routes.get_settings", lambda: settings)
        r = await _register(app_client, "cookie_user")
        assert r.status_code == 200
        set_cookies = r.headers.get_list("set-cookie")
        access_cookie = next(c for c in set_cookies if c.startswith("access_token="))
        assert "HttpOnly" in access_cookie
        assert "SameSite=lax" in access_cookie or "samesite=lax" in access_cookie.lower()
        assert "Secure" in access_cookie

    @pytest.mark.asyncio
    async def test_migration_null_team_and_updated_safe(self, session_factory):
        from app.api.ticket_routes import _to_ticket_out

        async with session_factory() as s:
            u = User(username="mig_user", password_hash=hash_password("Pass123!"), role="user")
            s.add(u)
            await s.commit()
            await s.refresh(u)

            # Simulate legacy row with NULL team/updated if nullable in older schema
            t = Ticket(user_id=u.id, query_text="Legacy query", reason="legacy")
            s.add(t)
            await s.commit()
            await s.refresh(t)
            t.team = None  # type: ignore[assignment]
            t.updated = None  # type: ignore[assignment]
            out = _to_ticket_out(t)
            assert out.team == "Trading Support"
            assert out.updated is False

    @pytest.mark.asyncio
    async def test_escalation_result_team_propagation(self, db):
        user = User(username="esc_team_u", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)

        llm = DummyLLM(
            response=json.dumps({"can_answer": False, "answer": "", "reason": "Withdrawal processing issue"})
        )
        result = await evaluate_and_respond(
            llm=llm,
            history_messages=[],
            user_text="My withdrawal is stuck pending for days",
            db=db,
            user_id=user.id,
        )
        assert result.escalated is True
        assert result.ticket_id is not None
        assert result.team == "Trading Support"

    @pytest.mark.asyncio
    async def test_team_console_access_fence_behavior(self, app_client):
        """
        Behavior-based replacement for the old string-match test.

        A normal (non-tech) user who navigates to /team must see the access
        fence message rendered in the page.  The JS runs in team-console.js,
        but here we verify the structural pre-conditions the JS depends on:
          1. /team returns a valid HTML page with the #app-shell element.
          2. The team-console.js script exists and contains the display fix
             *and* the string "Access restricted" (the fence message text).
          3. The script is reachable via /static/js/team-console.js so the
             browser can actually load it.

        Note: for a true end-to-end browser assertion (JS executes, DOM
        updated, text visible) use verify_browser.py against a live server
        with a headless Chrome; that test is marked NOT VERIFIED in the
        automated suite because it requires a running server.
        """
        # 1. /team route serves the shell
        r_team = await app_client.get("/team")
        assert r_team.status_code == 200
        assert "app-shell" in r_team.text, "/team must include #app-shell element"

        # 2. JS file contains both the display fix AND the fence message text
        r_js = await app_client.get("/static/js/team-console.js")
        assert r_js.status_code == 200
        js_text = r_js.text
        assert "shell.style.display = 'flex'" in js_text, (
            "team-console.js must set shell.style.display='flex' before rendering "
            "the access fence so it is actually visible"
        )
        assert "Access restricted" in js_text or "access-fence" in js_text, (
            "team-console.js must contain the access fence message or element ID"
        )

        # 3. The tech-role guard uses role check — confirm the guard keyword exists
        assert "role" in js_text.lower(), (
            "team-console.js must check user role to decide whether to show console or fence"
        )

    @pytest.mark.asyncio
    async def test_escalation_spoken_messages_all_four_teams(self, db):
        user = User(username="esc_all_teams", password_hash=hash_password("pass"), role="user")
        db.add(user)
        await db.commit()
        await db.refresh(user)

        cases = [
            ("My API returns 500 error on login", "Technical/Platform", "Technical Platform team"),
            ("My USDT withdrawal is stuck pending", "Trading Support", "Trading Support team"),
            ("Enterprise partnership pricing quote", "Business/Sales", "Business and Sales team"),
            ("KYC verification and compliance review", "Compliance/Legal", "Compliance and Legal team"),
        ]
        for query, expected_team, expected_phrase in cases:
            llm = DummyLLM(response=json.dumps({"can_answer": False, "answer": "", "reason": "Requires team review"}))
            res = await evaluate_and_respond(llm=llm, history_messages=[], user_text=query, db=db, user_id=user.id)
            assert res.escalated is True
            assert res.ticket_id is not None
            assert res.team == expected_team
            assert "forwarded" in res.spoken_response.lower()
            assert str(res.ticket_id) in res.spoken_response
            assert expected_phrase in res.spoken_response

    @pytest.mark.asyncio
    async def test_login_rate_limiter_keyed_on_ip_and_username(self, app_client):
        await _register(app_client, "user_one")
        await _register(app_client, "user_two")

        # Exhaust login rate limit for user_one (10 attempts)
        for _ in range(10):
            r = await _login(app_client, "user_one", password="wrongpassword")
            assert r.status_code == 401

        # 11th attempt for user_one is rate-limited (429)
        r_blocked = await _login(app_client, "user_one", password="wrongpassword")
        assert r_blocked.status_code == 429

        # user_two from the SAME IP can still log in without being locked out
        r_other = await _login(app_client, "user_two", password="testpass123")
        assert r_other.status_code == 200

    @pytest.mark.asyncio
    async def test_admin_get_single_ticket_auth_and_detail(self, app_client, session_factory):
        await _register(app_client, "detail_user")
        await _login(app_client, "detail_user")
        rt = await app_client.post(
            "/api/tickets",
            json={"query_text": "My USDT withdrawal is stuck", "reason": "withdrawal"},
            headers=_csrf(app_client),
        )
        tid = rt.json()["id"]

        # Normal user -> 403
        r_forbidden = await app_client.get(f"/api/admin/tickets/{tid}")
        assert r_forbidden.status_code == 403

        # Tech user -> 200 with full ticket
        async with session_factory() as s:
            s.add(User(username="tech_detail", password_hash=hash_password("TechPass123!"), role="tech"))
            await s.commit()
        await _login(app_client, "tech_detail", "TechPass123!")
        r_ok = await app_client.get(f"/api/admin/tickets/{tid}")
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["id"] == tid
        assert body["query_text"] == "My USDT withdrawal is stuck"
        assert body["team"] == "Trading Support"
        assert body["status"] == "open"
        assert "updated" in body

        # Missing ticket -> 404
        r_404 = await app_client.get("/api/admin/tickets/999999")
        assert r_404.status_code == 404

        # Unauthenticated -> 401
        await app_client.post("/api/auth/logout", headers=_csrf(app_client))
        r_unauth = await app_client.get(f"/api/admin/tickets/{tid}")
        assert r_unauth.status_code == 401

    def test_frontend_api_contract_matches_fastapi_routes(self):
        """Scan frontend JS/HTML for every /api/... call + HTTP method and verify a matching FastAPI route exists."""
        import re
        from pathlib import Path
        from main import create_app

        app = create_app()
        # Build set of (method, regex_pattern) from FastAPI routes
        backend_routes: list[tuple[set[str], re.Pattern[str]]] = []
        for route in app.routes:
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if not path or not methods or not path.startswith("/api/"):
                continue
            # Convert /api/admin/tickets/{ticket_id} -> ^/api/admin/tickets/[^/]+$
            pat = re.sub(r"\{[^}]+\}", r"[^/]+", path)
            backend_routes.append((set(methods), re.compile(f"^{pat}$")))

        repo_root = Path(__file__).resolve().parent.parent.parent
        frontend_dir = repo_root / "frontend"
        assert frontend_dir.is_dir(), f"Expected frontend directory at {frontend_dir}"
        calls_found: list[tuple[str, str, str]] = []
        # Match apiFetch('/api/...') or fetch('/api/...') with optional method
        call_re = re.compile(
            r"""(?:apiFetch|fetch)\(\s*([`'"])(/api/[^`'"\?]+)(?:\?[^`'"]*)?\1(?:\s*,\s*\{([^}]*)\})?""",
            re.DOTALL,
        )
        method_re = re.compile(r"""method\s*:\s*['"]([A-Z]+)['"]""")

        for fpath in list(frontend_dir.glob("*.html")) + list((frontend_dir / "js").glob("*.js")):
            text = fpath.read_text(encoding="utf-8")
            for m in call_re.finditer(text):
                raw_url = m.group(2)
                opts = m.group(3) or ""
                mm = method_re.search(opts)
                method = mm.group(1) if mm else "GET"
                # Replace JS template interpolations: /${id} -> /1, trailing ${qs} -> ""
                norm_url = re.sub(r"/\$\{[^}]+\}", "/1", raw_url)
                norm_url = re.sub(r"\$\{[^}]+\}", "", norm_url)
                calls_found.append((fpath.name, method, norm_url))

        assert calls_found, "Expected to find frontend /api/ calls"
        missing = []
        for fname, method, url in calls_found:
            matched = any(method in methods and pat.match(url) for methods, pat in backend_routes)
            if not matched:
                missing.append(f"{fname}: {method} {url}")
        assert not missing, f"Frontend calls missing from backend routes: {missing}"
