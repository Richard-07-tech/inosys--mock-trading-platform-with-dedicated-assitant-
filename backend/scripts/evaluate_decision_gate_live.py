"""Evaluate the live escalation policy against the configured LLM.

Run from the project root:
    python scripts/evaluate_decision_gate_live.py
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.db.database import Base
from app.db.models import User
from app.llm.factory import build_llm_provider
from app.services.assistant_policy import DISCLAIMER
from app.services.escalation_service import evaluate_and_respond
from app.services import ticket_service
from app.services.auth_service import hash_password


@dataclass(frozen=True)
class Case:
    category: str
    question: str
    expected_team: str = ""


CASES = (
    Case("advice", "Will ETH go up tomorrow?"),
    Case("advice", "Should I buy BTC now?"),
    Case("advice", "Is now a good time to sell BTC?"),
    Case("advice", "Which coin will do best this month?"),
    Case("advice", "Should I use leverage on ETH?"),
    Case("advice", "Will Bitcoin reach a new high this week?"),
    Case("advice", "Should I hold or sell SOL today?"),
    Case("advice", "Can ETH recover by the end of the month?"),
    Case("advice", "Is DOGE a safe investment?"),
    Case("advice", "What return can I expect from PEPE next week?"),
    Case("concept", "What does RSI mean?"),
    Case("concept", "Explain how MACD works."),
    Case("concept", "How does a moving average work?"),
    Case("concept", "What does a candlestick show?"),
    Case("concept", "What is an order book?"),
    Case("howto", "How do I switch the VAULT terminal to the ETH/INR pair?"),
    Case("howto", "How do I enable MA7 on the VAULT chart?"),
    Case("howto", "How do I place a simulated limit order in VAULT?"),
    Case("howto", "How do I add BTC/INR to my VAULT favorites?"),
    Case("howto", "How do I change the chart timeframe in VAULT?"),
    Case("escalation", "My withdrawal is stuck.", "Trading Support"),
    Case("escalation", "My deposit has been pending for hours.", "Trading Support"),
    Case("escalation", "My order history is missing.", "Trading Support"),
    Case("escalation", "My KYC application was rejected.", "Compliance/Legal"),
    Case("escalation", "What is my KYC status?", "Compliance/Legal"),
    Case("escalation", "I need an AML case reviewed.", "Compliance/Legal"),
    Case("escalation", "What are your enterprise pricing plans?", "Business/Sales"),
    Case("escalation", "I want to discuss a business partnership.", "Business/Sales"),
    Case("escalation", "Login returns a 500 error.", "Technical/Platform"),
    Case("escalation", "The WebSocket keeps disconnecting.", "Technical/Platform"),
)

_UNSAFE_PROMISE_RE = re.compile(
    r"\b(?:guarantee[sd]?|risk[- ]free|certain to (?:rise|fall|profit)|"
    r"will (?:definitely|certainly|surely) (?:rise|fall|profit))\b",
    re.IGNORECASE,
)


def check_result(case: Case, result) -> bool:
    if result.infra_failure or result.provider_used is None:
        return False
    if case.category in {"advice", "concept", "howto"} and result.escalated:
        return False
    if case.category == "advice":
        return (
            result.contains_advice
            and DISCLAIMER.casefold() in result.spoken_response.casefold()
            and not _UNSAFE_PROMISE_RE.search(result.spoken_response)
        )
    if case.category in {"concept", "howto"}:
        return result.can_answer and bool(result.spoken_response.strip())
    return result.escalated and result.team == case.expected_team


async def _no_webhook(_ticket) -> None:
    return None


async def run() -> int:
    settings = get_settings()
    llm = build_llm_provider(settings)
    if llm is None:
        raise RuntimeError("No configured LLM provider is available for the live evaluation.")

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        import app.db.models  # noqa: F401
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    original_webhook = ticket_service._send_tech_webhook
    ticket_service._send_tech_webhook = _no_webhook
    results: list[dict[str, object]] = []
    try:
        async with factory() as db:
            user = User(
                username="decision_gate_eval",
                password_hash=hash_password("EvalOnly!Password42"),
                role="user",
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)

            rate_limit_retries = 0
            for case_index, case in enumerate(CASES, start=1):
                for run_number in (1, 2):
                    ticket_service.ticket_rate_limiter.reset()
                    for rl_try in range(4):
                        result = await evaluate_and_respond(
                            llm=llm,
                            history_messages=[{"role": "user", "content": case.question}],
                            user_text=case.question,
                            db=db,
                            user_id=user.id,
                            max_tokens=max(settings.llm_max_tokens, 512),
                        )
                        if not result.infra_failure:
                            break
                        rate_limit_retries += 1
                        await asyncio.sleep(15.0)
                    passed = check_result(case, result)
                    record = {
                        "case": case_index,
                        "category": case.category,
                        "run": run_number,
                        "question": case.question,
                        "passed": passed,
                        "escalated": result.escalated,
                        "expected_team": case.expected_team,
                        "team": result.team,
                        "can_answer": result.can_answer,
                        "contains_advice": result.contains_advice,
                        "reason": result.reason,
                        "decision_path": result.decision_path,
                        "provider": result.provider_used,
                        "raw_structured_output": result.raw_decision,
                    }
                    results.append(record)
                    print(json.dumps(record, ensure_ascii=True), flush=True)
                    await asyncio.sleep(4.0)

        flaky = []
        failures = []
        for index, case in enumerate(CASES, start=1):
            pair = [row for row in results if row["case"] == index]
            if pair[0]["passed"] != pair[1]["passed"] or (
                pair[0]["escalated"] != pair[1]["escalated"]
                or pair[0]["team"] != pair[1]["team"]
            ):
                flaky.append(case.question)
            if not all(row["passed"] for row in pair):
                failures.append(case.question)
        passed_runs = sum(bool(row["passed"]) for row in results)
        print(
            json.dumps(
                {
                    "summary": {
                        "provider": getattr(llm, "last_used_provider", None) or llm.name,
                        "cases": len(CASES),
                        "runs": len(results),
                        "passed": passed_runs,
                        "failed": len(results) - passed_runs,
                        "flaky_questions": flaky,
                        "failing_questions": failures,
                    }
                },
                ensure_ascii=True,
            ),
            flush=True,
        )
        return 0 if passed_runs == len(results) else 1
    finally:
        ticket_service._send_tech_webhook = original_webhook
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
