"""Markdown chunker for RAG knowledge bases."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ChunkCategory = Literal["policy", "general_support", "app_knowledge"]


@dataclass(frozen=True)
class DocumentChunk:
    chunk_id: str
    source_file: str
    category: ChunkCategory
    heading: str
    text: str


def _infer_category(path: Path) -> ChunkCategory:
    parts = {p.lower() for p in path.parts}
    name = path.name.lower()
    if "policy" in parts or "policy" in name or "trading-guidance" in name:
        return "policy"
    if "general_support" in parts:
        return "general_support"
    return "app_knowledge"


def chunk_markdown(
    text: str,
    *,
    source_file: str,
    category: ChunkCategory,
    max_chars: int = 700,
) -> list[DocumentChunk]:
    """Split markdown by headings into bounded chunks preserving section context.

    Adjacent short sections are merged up to ``max_chars`` so compact multi-heading
    documents (e.g. fee tables or short FAQs) keep related facts together.
    """
    sections = re.split(r"(?m)^(?=#{1,3}\s+)", (text or "").strip())
    chunks: list[DocumentChunk] = []
    idx = 0
    pending_heading = ""
    pending_text = ""

    def _flush_pending() -> None:
        nonlocal idx, pending_heading, pending_text
        if pending_text:
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{source_file}#{idx}",
                    source_file=source_file,
                    category=category,
                    heading=pending_heading or "Overview",
                    text=pending_text.strip(),
                )
            )
            idx += 1
            pending_heading = ""
            pending_text = ""

    for sec in sections:
        sec = sec.strip()
        if not sec:
            continue
        lines = sec.splitlines()
        heading = lines[0].lstrip("#").strip() if lines[0].startswith("#") else "Overview"
        body = "\n".join(lines[1:]).strip() if lines[0].startswith("#") else sec
        if not body:
            continue

        if len(sec) <= max_chars:
            if pending_text and len(pending_text) + len(sec) + 2 <= max_chars:
                pending_text = f"{pending_text}\n\n{sec}"
            else:
                _flush_pending()
                pending_heading = heading
                pending_text = sec
            continue

        _flush_pending()
        # Split oversized sections on paragraph boundaries
        buf = f"## {heading}\n"
        for para in re.split(r"\n{2,}", body):
            para = para.strip()
            if not para:
                continue
            if len(buf) + len(para) + 2 > max_chars and len(buf) > len(heading) + 6:
                chunks.append(
                    DocumentChunk(
                        chunk_id=f"{source_file}#{idx}",
                        source_file=source_file,
                        category=category,
                        heading=heading,
                        text=buf.strip(),
                    )
                )
                idx += 1
                buf = f"## {heading}\n{para}\n"
            else:
                buf += f"{para}\n\n"
        if buf.strip() and buf.strip() != f"## {heading}":
            chunks.append(
                DocumentChunk(
                    chunk_id=f"{source_file}#{idx}",
                    source_file=source_file,
                    category=category,
                    heading=heading,
                    text=buf.strip(),
                )
            )
            idx += 1

    _flush_pending()
    return chunks


def load_corpus(
    corpus_paths: list[str],
    *,
    base_dir: Path,
    max_chars: int = 700,
) -> list[DocumentChunk]:
    """Load and chunk all markdown docs from configured corpus directories."""
    all_chunks: list[DocumentChunk] = []
    for rel in corpus_paths:
        target = Path(rel)
        if not target.is_absolute():
            target = base_dir / target
        if not target.exists():
            continue
        md_files = [target] if target.is_file() else sorted(target.rglob("*.md"))
        for md in md_files:
            if md.name.startswith("_"):
                continue
            raw = md.read_text(encoding="utf-8")
            cat = _infer_category(md)
            all_chunks.extend(
                chunk_markdown(
                    raw,
                    source_file=md.name,
                    category=cat,
                    max_chars=max_chars,
                )
            )
    return all_chunks
