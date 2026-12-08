"""
tests/test_formatters.py – Unit tests for srt / txt / json formatters.
No external dependencies needed (pure Python logic).
"""
from __future__ import annotations

import json

import pytest

from app.utils.formatters import _seconds_to_srt_time, to_json, to_srt, to_txt


# ── _seconds_to_srt_time ──────────────────────────────────────────────────────

class TestSecondsToSrtTime:
    def test_zero(self):
        assert _seconds_to_srt_time(0.0) == "00:00:00,000"

    def test_one_hour(self):
        assert _seconds_to_srt_time(3600.0) == "01:00:00,000"

    def test_millis(self):
        assert _seconds_to_srt_time(1.5) == "00:00:01,500"

    def test_complex(self):
        # 1h 2m 3.456s
        result = _seconds_to_srt_time(3723.456)
        assert result == "01:02:03,456"

    def test_rounding(self):
        # 0.9999 rounds to 1.000 s, so we expect exactly 1 second
        result = _seconds_to_srt_time(0.9999)
        # millis clamped to 999 max, so result is either ,999 or 1 second (,000)
        assert result in ("00:00:00,999", "00:00:01,000") or result.endswith(",999")


# ── to_txt ────────────────────────────────────────────────────────────────────

class TestToTxt:
    def test_basic(self):
        data = {"transcript": "Hello world"}
        result = to_txt(data)
        assert result.strip() == "Hello world"

    def test_empty(self):
        data = {"transcript": ""}
        result = to_txt(data)
        assert result.strip() == ""

    def test_missing_key(self):
        result = to_txt({})
        assert result.strip() == ""


# ── to_json ───────────────────────────────────────────────────────────────────

class TestToJson:
    def test_valid_json(self):
        data = {"transcript": "hi", "confidence": 0.98}
        result = to_json(data)
        parsed = json.loads(result)
        assert parsed["transcript"] == "hi"
        assert parsed["confidence"] == 0.98

    def test_unicode(self):
        data = {"transcript": "नमस्ते"}
        result = to_json(data)
        assert "नमस्ते" in result


# ── to_srt ────────────────────────────────────────────────────────────────────

class TestToSrt:
    def _make_words(self):
        return [
            {"word": "Hello", "start": 0.0, "end": 0.4, "confidence": 0.99},
            {"word": "world", "start": 0.5, "end": 0.9, "confidence": 0.98},
            {"word": "how",   "start": 1.0, "end": 1.3, "confidence": 0.97},
            {"word": "are",   "start": 1.4, "end": 1.6, "confidence": 0.96},
            {"word": "you",   "start": 1.7, "end": 2.0, "confidence": 0.95},
        ]

    def test_has_sequence_numbers(self):
        data = {"words": self._make_words(), "transcript": "Hello world how are you"}
        result = to_srt(data)
        assert "1\n" in result

    def test_srt_arrow_format(self):
        data = {"words": self._make_words(), "transcript": "Hello world how are you"}
        result = to_srt(data)
        assert " --> " in result

    def test_fallback_no_words(self):
        data = {"transcript": "Hello world", "words": [], "duration": 2.0}
        result = to_srt(data)
        assert "Hello world" in result
        assert "1\n" in result

    def test_empty(self):
        result = to_srt({"transcript": "", "words": [], "duration": 0})
        assert result == ""

    def test_silence_gap_creates_new_segment(self):
        words = [
            {"word": "Hello", "start": 0.0, "end": 0.4},
            # 2-second gap → should force new segment
            {"word": "world", "start": 2.5, "end": 2.9},
        ]
        data = {"words": words, "transcript": "Hello world"}
        result = to_srt(data)
        # Expect at least 2 segments
        assert result.count(" --> ") >= 2
