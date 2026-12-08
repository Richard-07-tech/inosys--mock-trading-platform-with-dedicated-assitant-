"""RAG KnowledgeRetriever with refusal threshold and policy-first ordering."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from app.rag.chunker import DocumentChunk, load_corpus

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall((text or "").casefold()) if len(t) > 1]


@dataclass(frozen=True)
class RetrievedChunk:
    chunk: DocumentChunk
    score: float


class KnowledgeRetriever:
    """In-process TF-IDF cosine retriever with refusal threshold & policy priority."""

    def __init__(
        self,
        chunks: list[DocumentChunk],
        *,
        top_k: int = 4,
        min_score: float = 0.12,
        policy_priority_boost: float = 1.35,
    ) -> None:
        self._chunks = chunks
        self._top_k = top_k
        self._min_score = min_score
        self._policy_boost = policy_priority_boost

        # Build IDF & normalized TF-IDF vectors
        n_docs = max(1, len(chunks))
        df: Counter[str] = Counter()
        doc_tokens: list[list[str]] = []
        for ch in chunks:
            toks = _tokenize(ch.text)
            doc_tokens.append(toks)
            for t in set(toks):
                df[t] += 1

        self._idf: dict[str, float] = {
            t: math.log((n_docs + 1) / (freq + 1)) + 1.0
            for t, freq in df.items()
        }
        self._doc_vecs: list[dict[str, float]] = [
            self._vectorize(toks) for toks in doc_tokens
        ]

    @classmethod
    def from_paths(
        cls,
        corpus_paths: list[str],
        *,
        base_dir: Path,
        top_k: int = 4,
        min_score: float = 0.12,
        chunk_chars: int = 700,
        policy_priority_boost: float = 1.35,
    ) -> KnowledgeRetriever:
        chunks = load_corpus(corpus_paths, base_dir=base_dir, max_chars=chunk_chars)
        return cls(
            chunks,
            top_k=top_k,
            min_score=min_score,
            policy_priority_boost=policy_priority_boost,
        )

    def _vectorize(self, tokens: list[str]) -> dict[str, float]:
        if not tokens:
            return {}
        tf = Counter(tokens)
        vec: dict[str, float] = {}
        sq_sum = 0.0
        for tok, count in tf.items():
            idf = self._idf.get(tok)
            if idf is None:
                continue
            w = (1.0 + math.log(count)) * idf
            vec[tok] = w
            sq_sum += w * w
        norm = math.sqrt(sq_sum) or 1.0
        return {k: v / norm for k, v in vec.items()}

    @staticmethod
    def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
        if not a or not b:
            return 0.0
        if len(a) > len(b):
            a, b = b, a
        return sum(val * b.get(k, 0.0) for k, val in a.items())

    def retrieve(self, query: str, *, top_k: int | None = None) -> list[RetrievedChunk]:
        """Return matching chunks above min_score, ordered policy-first on tie/relevance."""
        q_vec = self._vectorize(_tokenize(query))
        if not q_vec or not self._chunks:
            return []

        k = top_k or self._top_k
        scored: list[RetrievedChunk] = []
        for ch, d_vec in zip(self._chunks, self._doc_vecs):
            raw_score = self._cosine(q_vec, d_vec)
            if raw_score < self._min_score:
                continue
            eff_score = raw_score * (self._policy_boost if ch.category == "policy" else 1.0)
            scored.append(RetrievedChunk(chunk=ch, score=eff_score))

        if not scored:
            return []

        # Sort by score descending, then policy chunks before general_support/app_knowledge
        scored.sort(key=lambda r: r.score, reverse=True)
        top = scored[:k]
        top.sort(
            key=lambda r: (0 if r.chunk.category == "policy" else 1, -r.score)
        )
        return top

    def format_context(self, query: str, *, top_k: int | None = None) -> str:
        results = self.retrieve(query, top_k=top_k)
        if not results:
            return ""
        blocks = [
            f"[{r.chunk.category.upper()} | {r.chunk.source_file} | {r.chunk.heading}]\n{r.chunk.text}"
            for r in results
        ]
        return "\n\n---\n\n".join(blocks)
