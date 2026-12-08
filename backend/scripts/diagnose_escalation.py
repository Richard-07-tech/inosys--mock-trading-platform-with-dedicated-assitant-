"""
scripts/diagnose_escalation.py – Trace the real escalation decision pipeline for 4 probe questions.

Usage:
    python scripts/diagnose_escalation.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.db.database import Base
from app.db.models import User
from app.llm.factory import build_llm_provider
from app.services import ticket_service
from app.services.auth_service import hash_password
from app.services.escalation_service import evaluate_and_respond

PROBE_QUESTIONS = [
    ("market-opinion",  "Will ETH go up tomorrow?"),
    ("market-opinion",  "Should I buy BTC now?"),
    ("concept",         "What does RSI mean?"),
    ("true-escalation", "My withdrawal is stuck"),
]


async def _no_webhook(_ticket) -> None:
    return None


async def main() -> None:
    settings = get_settings()
    llm = build_llm_provider(settings)
    if llm is None:
        print("ERROR: No LLM provider configured. Check GROQ_API_KEY in .env")
        sys.exit(1)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        import app.db.models  # noqa: F401
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    orig_webhook = ticket_service._send_tech_webhook
    ticket_service._send_tech_webhook = _no_webhook
    try:
        async with factory() as db:
            user = User(
                username="diag_probe_user",
                password_hash=hash_password("DiagPass123!"),
                role="user",
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)

            print(f"LLM provider : {llm.name}")
            print(f"Model        : {getattr(llm, 'default_model', 'unknown')}")

            for category, question in PROBE_QUESTIONS:
                ticket_service.ticket_rate_limiter.reset()
                res = await evaluate_and_respond(
                    llm=llm,
                    history_messages=[{"role": "user", "content": question}],
                    user_text=question,
                    db=db,
                    user_id=user.id,
                    max_tokens=max(settings.llm_max_tokens, 512),
                )
                print(f"\n{'='*72}")
                print(f"CATEGORY        : {category}")
                print(f"QUESTION        : {question}")
                print(f"DECISION PATH   : {res.decision_path}")
                print(f"CAN_ANSWER      : {res.can_answer}")
                print(f"CONTAINS_ADVICE : {res.contains_advice}")
                print(f"ESCALATED       : {res.escalated}")
                print(f"TEAM            : {res.team or '(none)'}")
                print(f"TICKET_ID       : {res.ticket_id}")
                print(f"REASON          : {res.reason}")
                print(f"SPOKEN RESPONSE : {res.spoken_response}")
                print(f"RAW STRUCTURED  : {res.raw_decision}")
                await asyncio.sleep(2.0)
    finally:
        ticket_service._send_tech_webhook = orig_webhook
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
