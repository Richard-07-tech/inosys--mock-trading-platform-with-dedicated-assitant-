"""
app/utils/formatters.py – Convert a transcript result dict into .txt / .srt / .json.

The input `transcript_data` is the dict returned by the batch service, e.g.:
{
    "transcript": "Hello world ...",
    "words": [{"word": "Hello", "start": 0.0, "end": 0.4, "confidence": 0.99, "speaker": 0}, ...],
    "confidence": 0.98,
    "language": "en",
    "duration": 12.4,
}
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any


# ── helpers ───────────────────────────────────────────────────────────────────

def _seconds_to_srt_time(seconds: float) -> str:
    """Convert float seconds to SRT timestamp HH:MM:SS,mmm."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = min(999, int(round((seconds - int(seconds)) * 1000)))
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _group_words_into_segments(
    words: list[dict[str, Any]],
    max_chars: int = 80,
    max_gap_seconds: float = 1.5,
) -> list[dict[str, Any]]:
    """Group word-level timestamps into subtitle segments."""
    if not words:
        return []

    segments: list[dict[str, Any]] = []
    current_text: list[str] = []
    seg_start: float = words[0].get("start", 0.0)
    seg_end: float = words[0].get("end", 0.0)
    prev_end: float = seg_end

    for w in words:
        word = w.get("word", "")
        w_start = w.get("start", prev_end)
        w_end = w.get("end", w_start + 0.1)
        gap = w_start - prev_end

        # Flush segment if too long or big silence gap
        line_so_far = " ".join(current_text + [word])
        if current_text and (len(line_so_far) > max_chars or gap > max_gap_seconds):
            segments.append(
                {
                    "start": seg_start,
                    "end": prev_end,
                    "text": " ".join(current_text),
                }
            )
            current_text = [word]
            seg_start = w_start
        else:
            current_text.append(word)

        seg_end = w_end
        prev_end = w_end

    if current_text:
        segments.append(
            {"start": seg_start, "end": seg_end, "text": " ".join(current_text)}
        )

    return segments


# ── public API ────────────────────────────────────────────────────────────────

def to_txt(transcript_data: dict[str, Any]) -> str:
    """Plain text export – just the transcript string."""
    return transcript_data.get("transcript", "").strip() + "\n"


def to_json(transcript_data: dict[str, Any]) -> str:
    """Pretty-printed JSON export of the full result."""
    return json.dumps(transcript_data, indent=2, ensure_ascii=False)


def to_srt(transcript_data: dict[str, Any]) -> str:
    """SRT subtitle export using word-level timestamps."""
    words: list[dict[str, Any]] = transcript_data.get("words", [])

    # Fallback: single segment if no word timestamps
    if not words:
        transcript = transcript_data.get("transcript", "").strip()
        duration = transcript_data.get("duration", 0.0)
        if not transcript:
            return ""
        return (
            f"1\n"
            f"00:00:00,000 --> {_seconds_to_srt_time(duration)}\n"
            f"{transcript}\n\n"
        )

    segments = _group_words_into_segments(words)
    lines: list[str] = []
    for idx, seg in enumerate(segments, start=1):
        start_ts = _seconds_to_srt_time(seg["start"])
        end_ts = _seconds_to_srt_time(seg["end"])
        lines.append(f"{idx}\n{start_ts} --> {end_ts}\n{seg['text']}\n")

    return "\n".join(lines)


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize CSV/Excel formula injection on untrusted cell values."""
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def to_csv(transcript_data: dict[str, Any]) -> str:
    """Export transcript segments as RFC-4180 CSV with formula-injection protection."""
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(["index", "start", "end", "text"])

    words: list[dict[str, Any]] = transcript_data.get("words", [])
    if words:
        segments = _group_words_into_segments(words)
        for idx, seg in enumerate(segments, start=1):
            writer.writerow([
                idx,
                f"{float(seg['start']):.3f}",
                f"{float(seg['end']):.3f}",
                sanitize_csv_cell(seg["text"]),
            ])
    else:
        transcript = str(transcript_data.get("transcript", "")).strip()
        duration = float(transcript_data.get("duration", 0.0) or 0.0)
        if transcript:
            writer.writerow([1, "0.000", f"{duration:.3f}", sanitize_csv_cell(transcript)])

    return output.getvalue()
