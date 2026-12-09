"""Tests for P0-1: repo-local system prompt loading, loud fallback logging, and placeholder rendering."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.dialog import prompts as prompts_mod
from app.services.assistant_policy import AI_IDENTITY_RULE, contains_prompt_leak


def test_system_prompt_file_loads_and_fallback_is_not_used():
    """backend/prompts/system_prompt.md must exist, load cleanly, and never use the 3-line fallback."""
    prompts_mod._load_raw_prompt_template.cache_clear()
    assert prompts_mod._PROMPT_TEMPLATE_PATH.is_file(), (
        f"Expected system prompt file at {prompts_mod._PROMPT_TEMPLATE_PATH}"
    )

    raw = prompts_mod._load_raw_prompt_template()
    assert raw != prompts_mod._FALLBACK_PROMPT_TEMPLATE
    assert "Ina" in raw
    assert "## EXAMPLES" in raw
    assert "digit by digit" in raw.lower()


def test_missing_system_prompt_logs_error_and_falls_back(monkeypatch, tmp_path: Path, caplog):
    """If the prompt file goes missing, _load_raw_prompt_template must log at ERROR level."""
    missing = tmp_path / "does_not_exist.md"
    monkeypatch.setattr(prompts_mod, "_PROMPT_TEMPLATE_PATH", missing)
    prompts_mod._load_raw_prompt_template.cache_clear()

    try:
        with caplog.at_level(logging.ERROR, logger="app.dialog.prompts"):
            raw = prompts_mod._load_raw_prompt_template()
        assert raw == prompts_mod._FALLBACK_PROMPT_TEMPLATE
        assert any(rec.levelno == logging.ERROR and "missing" in rec.getMessage().lower() for rec in caplog.records)
    finally:
        prompts_mod._load_raw_prompt_template.cache_clear()


@pytest.mark.parametrize("lang_code", list(prompts_mod.SUPPORTED_VOICE_LANGUAGES.keys()))
def test_rendered_system_prompt_has_no_unsubstituted_placeholders(lang_code: str):
    """Every {{PLACEHOLDER}} in system_prompt.md must be substituted by render_system_prompt."""
    prompts_mod._load_raw_prompt_template.cache_clear()
    rendered = prompts_mod.render_system_prompt(lang_code, context_block="[POLICY] Flat 0.3% fee.")

    assert "{{" not in rendered, f"Unsubstituted placeholder left in rendered prompt for {lang_code}"
    assert "}}" not in rendered, f"Unsubstituted placeholder left in rendered prompt for {lang_code}"
    assert AI_IDENTITY_RULE in rendered
    assert prompts_mod.SUPPORTED_VOICE_LANGUAGES[lang_code] in rendered


def test_examples_section_stripped_for_prompt_leak_detection():
    """Normal replies mirroring ## EXAMPLES must not false-trigger contains_prompt_leak()."""
    prompts_mod._load_raw_prompt_template.cache_clear()
    rendered = prompts_mod.render_system_prompt("en-IN", context_block="[POLICY] Flat 0.3% fee.")

    # Example reply from ## EXAMPLES (>80 chars) should NOT trigger a prompt leak
    example_reply = (
        "Spot trades on Inocys have a flat 0.3 percent trading fee with no hidden charges, "
        "and you can see the estimated fee in the order panel before placing a demo trade."
    )
    assert contains_prompt_leak(example_reply, system_prompt=rendered) is False
