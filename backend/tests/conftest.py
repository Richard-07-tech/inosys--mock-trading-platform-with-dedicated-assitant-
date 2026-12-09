"""
tests/conftest.py – Session-wide fixtures shared across ALL test modules.

autouse reset_all_rate_limiters
------------------------------------
Every rate limiter in the app is reset between tests so that:
  - test ordering never matters for rate-limit pass/fail
  - monkeypatching tts_rate_limit_rpm in one test doesn't bleed into the next
  - the full suite can be run in random order (pytest-randomly) and still pass

This fixture replaces the per-fixture `rate_limiter.reset()` calls scattered
across test_tts_integration.py and test_escalation.py; those calls are kept
as belt-and-suspenders but this autouse fixture is the canonical reset point.
"""

from __future__ import annotations

import os

# Provide deterministic dummy env vars before any test module imports `main` / `Settings`
# so pytest collects cleanly on a fresh clone with no .env, without weakening fail-fast
# validation in application code or overriding real developer env values.
os.environ.setdefault("DEEPGRAM_API_KEY", "test_deepgram_key_for_pytest_only")
os.environ.setdefault(
    "JWT_SECRET_KEY",
    "test_only_jwt_secret_key_for_pytest_minimum_32_chars",
)
os.environ.setdefault("COOKIE_SECURE", "false")

import pytest


@pytest.fixture(autouse=True)
def reset_all_rate_limiters():
    """Reset every in-memory rate limiter before each test function."""
    # Import lazily so this module loads even when the app isn't importable
    # (e.g. during pytest collection of a broken module).
    try:
        from app.utils.security import rate_limiter

        rate_limiter.reset()
    except Exception:
        pass

    try:
        from app.services.ticket_service import ticket_rate_limiter

        ticket_rate_limiter.reset()
    except Exception:
        pass

    try:
        from app.api.tts_routes import reset_tts_rate_limiter

        reset_tts_rate_limiter()
    except Exception:
        pass

    # Also clear the login-specific per-user+IP rate limiter if it exists
    try:
        from app.api.auth_routes import login_rate_limiter  # added in Fix 5

        login_rate_limiter.reset()
    except Exception:
        pass

    yield  # test runs here

    # Teardown: reset again so the next test always starts clean
    try:
        from app.utils.security import rate_limiter

        rate_limiter.reset()
    except Exception:
        pass

    try:
        from app.services.ticket_service import ticket_rate_limiter

        ticket_rate_limiter.reset()
    except Exception:
        pass

    try:
        from app.api.tts_routes import reset_tts_rate_limiter

        reset_tts_rate_limiter()
    except Exception:
        pass

    try:
        from app.api.auth_routes import login_rate_limiter

        login_rate_limiter.reset()
    except Exception:
        pass
