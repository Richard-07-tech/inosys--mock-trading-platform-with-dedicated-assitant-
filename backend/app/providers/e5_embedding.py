"""Local multilingual E5 dense embedding provider (`intfloat/multilingual-e5-small`)."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from app.providers.base import EmbeddingProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)


@lru_cache(maxsize=2)
def _load_st_model(model_name: str) -> Any:
    from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]

    logger.info("Loading local E5 embedding model (%s)...", model_name)
    return SentenceTransformer(model_name)


class E5EmbeddingProvider(EmbeddingProvider):
    """Wraps SentenceTransformer multilingual E5 with official query:/passage: prefixes."""

    def __init__(self, model_name: str = "intfloat/multilingual-e5-small") -> None:
        self._model_name = model_name
        self._model: Any = None
        self._dim: int = 384

    @property
    def name(self) -> str:
        return f"e5:{self._model_name}"

    @property
    def dim(self) -> int:
        if self._model is not None:
            fn = getattr(self._model, "get_embedding_dimension", None) or self._model.get_sentence_embedding_dimension
            return int(fn())
        return self._dim

    def _ensure_loaded(self) -> Any:
        if self._model is None:
            self._model = _load_st_model(self._model_name)
            fn = getattr(self._model, "get_embedding_dimension", None) or self._model.get_sentence_embedding_dimension
            self._dim = int(fn())
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed document passages using the E5 `passage:` prefix."""
        if not texts:
            return []
        model = self._ensure_loaded()
        prefixed = [f"passage: {t}" for t in texts]
        vecs = model.encode(prefixed, normalize_embeddings=True, show_progress_bar=False)
        return [v.tolist() for v in vecs]

    def embed_query(self, query: str) -> list[float]:
        """Embed a search query using the E5 `query:` prefix."""
        model = self._ensure_loaded()
        vec = model.encode([f"query: {query}"], normalize_embeddings=True, show_progress_bar=False)[0]
        return vec.tolist()
