"""Dense EmbeddingProvider + optional Qdrant vector retriever with local TF-IDF fallback."""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any

from app.providers.base import EmbeddingProvider
from app.rag.chunker import DocumentChunk, load_corpus
from app.rag.retriever import KnowledgeRetriever, RetrievedChunk
from app.utils.logger import get_logger

logger = get_logger(__name__)
_TOK_RE = re.compile(r"[a-z0-9\u0900-\u0d7f]+")


def _chunk_embed_text(chunk: DocumentChunk) -> str:
    """Format chunk with its document title and section heading for semantic embedding."""
    doc_title = chunk.source_file.rsplit(".", 1)[0].replace("_", " ").replace("-", " ")
    return f"{doc_title} | {chunk.heading}\n{chunk.text}"


def _dense_policy_tie_break(policy_priority_boost: float) -> float:
    """Convert multiplicative boost into a subtle additive tie-breaker for dense cosine scores.

    Dense cosine models (e.g. E5) cluster similarities into a narrow ~0.72-0.90 band; a large
    multiplicative boost (like 1.15x-1.35x) swamps semantic relevance and causes unrelated
    policy chunks to displace exact-match support chunks. A small additive margin lets policy
    win on genuine conflicts without hurting semantic ranking.
    """
    return min(max(policy_priority_boost - 1.0, 0.0), 0.02)


class HashingEmbeddingProvider(EmbeddingProvider):
    """Lightweight deterministic dense vector embedder (zero external model download).

    Produces L2-normalized fixed-dimension vectors usable by Qdrant or in-memory search.
    Swap in a SentenceTransformer (`intfloat/multilingual-e5-small`) subclass when GPU/RAM allows.
    """

    def __init__(self, dim: int = 256) -> None:
        self._dim = dim

    @property
    def name(self) -> str:
        return f"local-hash-{self._dim}"

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self._dim
            toks = _TOK_RE.findall((text or "").casefold())
            for tok in toks:
                if len(tok) <= 1:
                    continue
                digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], "little") % self._dim
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[idx] += sign
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        return vectors


class QdrantKnowledgeRetriever:
    """Qdrant-backed retriever implementing the same interface as KnowledgeRetriever."""

    def __init__(
        self,
        *,
        client: Any,
        collection_name: str,
        embedder: EmbeddingProvider,
        chunks: list[DocumentChunk],
        top_k: int = 4,
        min_score: float = 0.12,
        policy_priority_boost: float = 1.35,
    ) -> None:
        self._client = client
        self._collection = collection_name
        self._embedder = embedder
        self._chunks = chunks
        self._top_k = top_k
        self._min_score = min_score
        self._policy_boost = policy_priority_boost
        self._chunk_by_id = {c.chunk_id: c for c in chunks}

    def retrieve(self, query: str, *, top_k: int | None = None) -> list[RetrievedChunk]:
        if not query or not self._chunks:
            return []
        q_vec = (
            self._embedder.embed_query(query)
            if hasattr(self._embedder, "embed_query")
            else self._embedder.embed([query])[0]
        )
        k = top_k or self._top_k
        hits = self._client.search(
            collection_name=self._collection,
            query_vector=q_vec,
            limit=max(k * 2, 8),
        )
        policy_tie_break = _dense_policy_tie_break(self._policy_boost)
        scored: list[RetrievedChunk] = []
        for hit in hits:
            score = float(getattr(hit, "score", 0.0))
            if score < self._min_score:
                continue
            payload = getattr(hit, "payload", {}) or {}
            cid = payload.get("chunk_id")
            ch = self._chunk_by_id.get(cid)
            if ch is None:
                continue
            eff = score + (policy_tie_break if ch.category == "policy" else 0.0)
            scored.append(RetrievedChunk(chunk=ch, score=eff))
        scored.sort(key=lambda r: r.score, reverse=True)
        top = scored[:k]
        top.sort(key=lambda r: (0 if r.chunk.category == "policy" else 1, -r.score))
        return top

    def format_context(self, query: str, *, top_k: int | None = None) -> str:
        results = self.retrieve(query, top_k=top_k)
        if not results:
            return ""
        return "\n\n---\n\n".join(
            f"[{r.chunk.category.upper()} | {r.chunk.source_file} | {r.chunk.heading}]\n{r.chunk.text}"
            for r in results
        )


class DenseInMemoryRetriever:
    """In-memory dense cosine retriever (supports E5 multilingual search without Qdrant)."""

    def __init__(
        self,
        *,
        embedder: EmbeddingProvider,
        chunks: list[DocumentChunk],
        top_k: int = 4,
        min_score: float = 0.55,
        policy_priority_boost: float = 1.15,
    ) -> None:
        self._embedder = embedder
        self._chunks = chunks
        self._top_k = top_k
        self._min_score = min_score
        self._policy_boost = policy_priority_boost
        self._doc_vecs: list[list[float]] = (
            embedder.embed([_chunk_embed_text(c) for c in chunks]) if chunks else []
        )

    def retrieve(self, query: str, *, top_k: int | None = None) -> list[RetrievedChunk]:
        if not query or not self._chunks:
            return []
        q_vec = (
            self._embedder.embed_query(query)
            if hasattr(self._embedder, "embed_query")
            else self._embedder.embed([query])[0]
        )
        k = top_k or self._top_k
        policy_tie_break = _dense_policy_tie_break(self._policy_boost)
        scored: list[RetrievedChunk] = []
        for ch, d_vec in zip(self._chunks, self._doc_vecs):
            raw = sum(a * b for a, b in zip(q_vec, d_vec))
            if raw < self._min_score:
                continue
            eff = raw + (policy_tie_break if ch.category == "policy" else 0.0)
            scored.append(RetrievedChunk(chunk=ch, score=eff))
        scored.sort(key=lambda r: r.score, reverse=True)
        top = scored[:k]
        top.sort(key=lambda r: (0 if r.chunk.category == "policy" else 1, -r.score))
        return top

    def format_context(self, query: str, *, top_k: int | None = None) -> str:
        results = self.retrieve(query, top_k=top_k)
        if not results:
            return ""
        return "\n\n---\n\n".join(
            f"[{r.chunk.category.upper()} | {r.chunk.source_file} | {r.chunk.heading}]\n{r.chunk.text}"
            for r in results
        )


def build_knowledge_retriever(
    corpus_paths: list[str],
    *,
    base_dir: Path,
    qdrant_url: str = "",
    embedding_backend: str = "local",
    e5_model: str = "intfloat/multilingual-e5-small",
    top_k: int = 4,
    min_score: float = 0.12,
    chunk_chars: int = 700,
    policy_priority_boost: float = 1.35,
) -> KnowledgeRetriever | QdrantKnowledgeRetriever | DenseInMemoryRetriever:
    """Build Qdrant or in-memory retriever using E5 dense embeddings (when enabled) or local TF-IDF."""
    chunks = load_corpus(corpus_paths, base_dir=base_dir, max_chars=chunk_chars)

    embedder: EmbeddingProvider | None = None
    e5_fallback_reason: str | None = None
    if embedding_backend == "e5":
        try:
            from app.providers.e5_embedding import E5EmbeddingProvider

            candidate = E5EmbeddingProvider(model_name=e5_model)
            # Trigger lazy load to verify model availability before indexing
            candidate._ensure_loaded()
            embedder = candidate
        except Exception as exc:
            e5_fallback_reason = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "RAG fallback: configured embedding_backend='e5' (%s) failed (%s); falling back",
                e5_model,
                e5_fallback_reason,
            )

    if qdrant_url.strip():
        try:
            from qdrant_client import QdrantClient  # type: ignore[import-not-found]
            from qdrant_client.models import Distance, PointStruct, VectorParams  # type: ignore[import-not-found]

            q_embedder = embedder or HashingEmbeddingProvider(dim=256)
            client = QdrantClient(url=qdrant_url.strip(), timeout=5.0)
            coll = "inocys_knowledge"
            client.recreate_collection(
                collection_name=coll,
                vectors_config=VectorParams(size=q_embedder.dim, distance=Distance.COSINE),
            )
            vecs = q_embedder.embed([_chunk_embed_text(c) for c in chunks])
            points = [
                PointStruct(
                    id=idx,
                    vector=vec,
                    payload={"chunk_id": ch.chunk_id, "category": ch.category, "source": ch.source_file},
                )
                for idx, (ch, vec) in enumerate(zip(chunks, vecs))
            ]
            if points:
                client.upsert(collection_name=coll, points=points)
            logger.info(
                "RAG retriever selected: backend=qdrant embedder=%s chunks=%d (reason=QDRANT_URL configured)",
                q_embedder.name,
                len(chunks),
            )
            return QdrantKnowledgeRetriever(
                client=client,
                collection_name=coll,
                embedder=q_embedder,
                chunks=chunks,
                top_k=top_k,
                min_score=min_score,
                policy_priority_boost=policy_priority_boost,
            )
        except Exception as exc:
            logger.warning(
                "RAG fallback: configured Qdrant (%s) unavailable (%s: %s); falling back to in-memory retriever",
                qdrant_url.strip(),
                type(exc).__name__,
                exc,
            )

    if embedder is not None:
        logger.info(
            "RAG retriever selected: backend=e5 embedder=%s chunks=%d (reason=embedding_backend=e5, QDRANT_URL unset/unavailable)",
            embedder.name,
            len(chunks),
        )
        return DenseInMemoryRetriever(
            embedder=embedder,
            chunks=chunks,
            top_k=top_k,
            min_score=max(min_score, 0.55),
            policy_priority_boost=min(policy_priority_boost, 1.15),
        )

    if embedding_backend != "local":
        logger.warning(
            "RAG retriever selected: backend=lexical (TF-IDF) chunks=%d — FALLBACK from configured embedding_backend=%r (%s)",
            len(chunks),
            embedding_backend,
            e5_fallback_reason or "dense backend unavailable",
        )
    else:
        logger.info(
            "RAG retriever selected: backend=lexical (TF-IDF) chunks=%d (reason=embedding_backend=local)",
            len(chunks),
        )

    return KnowledgeRetriever(
        chunks,
        top_k=top_k,
        min_score=min_score,
        policy_priority_boost=policy_priority_boost,
    )
