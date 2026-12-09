"""Stateless-app session store (Redis when REDIS_URL is set, TTL in-memory fallback)."""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class SessionState:
    session_id: str
    language_code: str = "en-IN"
    history: list[dict[str, str]] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)
    disclaimer_shown: bool = False

    def to_json(self) -> str:
        return json.dumps(
            {
                "session_id": self.session_id,
                "language_code": self.language_code,
                "history": self.history,
                "updated_at": self.updated_at,
                "disclaimer_shown": self.disclaimer_shown,
            }
        )

    @classmethod
    def from_json(cls, raw: str) -> SessionState:
        d = json.loads(raw)
        return cls(
            session_id=d["session_id"],
            language_code=d.get("language_code", "en-IN"),
            history=list(d.get("history", [])),
            updated_at=float(d.get("updated_at", time.time())),
            disclaimer_shown=bool(d.get("disclaimer_shown", False)),
        )


class SessionStore(ABC):
    """Abstract conversation session store."""

    @abstractmethod
    async def get(self, session_id: str) -> SessionState | None: ...

    @abstractmethod
    async def save(self, state: SessionState, *, ttl_seconds: int = 3600) -> None: ...

    @abstractmethod
    async def delete(self, session_id: str) -> None: ...


class InMemorySessionStore(SessionStore):
    """TTL-bound in-memory session store (single-process fallback)."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[SessionState, float]] = {}

    async def get(self, session_id: str) -> SessionState | None:
        entry = self._items.get(session_id)
        if not entry:
            return None
        state, expires_at = entry
        if time.monotonic() > expires_at:
            self._items.pop(session_id, None)
            return None
        return SessionState(
            session_id=state.session_id,
            language_code=state.language_code,
            history=[dict(m) for m in state.history],
            updated_at=state.updated_at,
            disclaimer_shown=state.disclaimer_shown,
        )

    async def save(self, state: SessionState, *, ttl_seconds: int = 3600) -> None:
        state.updated_at = time.time()
        self._items[state.session_id] = (
            SessionState(
                session_id=state.session_id,
                language_code=state.language_code,
                history=[dict(m) for m in state.history],
                updated_at=state.updated_at,
                disclaimer_shown=state.disclaimer_shown,
            ),
            time.monotonic() + max(1, ttl_seconds),
        )

    async def delete(self, session_id: str) -> None:
        self._items.pop(session_id, None)


class RedisSessionStore(SessionStore):
    """Redis-backed session store for multi-replica stateless deployments."""

    def __init__(self, redis_client: Any, prefix: str = "inocys:sess:") -> None:
        self._redis = redis_client
        self._prefix = prefix

    async def get(self, session_id: str) -> SessionState | None:
        raw = await self._redis.get(f"{self._prefix}{session_id}")
        if not raw:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return SessionState.from_json(raw)

    async def save(self, state: SessionState, *, ttl_seconds: int = 3600) -> None:
        state.updated_at = time.time()
        await self._redis.setex(
            f"{self._prefix}{state.session_id}",
            max(1, ttl_seconds),
            state.to_json(),
        )

    async def delete(self, session_id: str) -> None:
        await self._redis.delete(f"{self._prefix}{session_id}")


def build_session_store(redis_url: str = "") -> SessionStore:
    """Return RedisSessionStore when REDIS_URL is configured and redis is installed."""
    if redis_url.strip():
        try:
            import redis.asyncio as aioredis  # type: ignore[import-not-found]

            client = aioredis.from_url(redis_url.strip(), decode_responses=True)
            logger.info("SessionStore configured with Redis")
            return RedisSessionStore(client)
        except Exception as exc:
            logger.warning("Redis unavailable (%s); falling back to InMemorySessionStore", type(exc).__name__)
    return InMemorySessionStore()
