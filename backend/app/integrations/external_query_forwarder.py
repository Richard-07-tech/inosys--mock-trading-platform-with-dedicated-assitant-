"""
app/integrations/external_query_forwarder.py
--------------------------------------------
Pluggable backend framework for forwarding customer query information
(name, contact details, query asked, routing team, metadata) to external APIs
(CRM, ticketing, webhook receivers, or partner backends).

Features:
- Strongly typed Pydantic v2 payload schema (`ExternalQueryPayload`)
- Pluggable adapter interface (`ExternalQueryAdapter`) + customizable payload mapper
- Production HTTP adapter (`HttpExternalQueryAdapter`) with:
  * Bearer token, custom API key header, or unauthenticated modes
  * Optional HMAC-SHA256 request signing (`X-Inocys-Signature`)
  * `Idempotency-Key` header for safe deduplication on retries
  * Exponential backoff retries on network failures, HTTP 429, and HTTP 5xx
- Multi-adapter `ExternalQueryDispatcher` supporting sync await & background dispatch
- Safe no-op when disabled or when `EXTERNAL_QUERY_API_URL` is blank
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.utils.logger import get_logger

logger = get_logger(__name__)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_hmac_signature(body_bytes: bytes, secret: str) -> str:
    """Compute hex HMAC-SHA256 signature for webhook/API payload verification."""
    digest = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class CustomerInfo(BaseModel):
    """Contact and identity details of the user submitting the query."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=32)
    user_id: int | None = None
    username: str | None = Field(default=None, max_length=64)


class QueryDetails(BaseModel):
    """Details of the query asked and how it was classified/routed."""

    model_config = ConfigDict(extra="forbid")

    query_text: str = Field(..., min_length=1, max_length=4000)
    reason: str = Field(default="", max_length=500)
    team: str = Field(default="Trading Support", max_length=64)
    category: str = Field(default="general", max_length=64)
    language: str = Field(default="en-IN", max_length=16)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"


class ExternalQueryPayload(BaseModel):
    """Canonical outbound envelope sent to external query APIs."""

    model_config = ConfigDict(extra="forbid")

    event: str = Field(default="query.submitted", max_length=64)
    idempotency_key: str = Field(default_factory=lambda: uuid.uuid4().hex, max_length=128)
    timestamp: str = Field(default_factory=_utcnow_iso)
    source: str = Field(default="inocys_assistant", max_length=64)
    ticket_id: int | None = None
    customer: CustomerInfo = Field(default_factory=CustomerInfo)
    query: QueryDetails
    metadata: dict[str, Any] = Field(default_factory=dict)


class ForwardResult(BaseModel):
    """Structured delivery outcome returned by an adapter."""

    adapter: str
    delivered: bool
    skipped: bool = False
    status_code: int | None = None
    attempts: int = 0
    idempotency_key: str = ""
    error: str | None = None


PayloadMapper = Callable[[ExternalQueryPayload], dict[str, Any]]


class ExternalQueryAdapter(ABC):
    """Base interface for any external query destination (HTTP API, CRM, Queue, etc.)."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable adapter name (used in logs and ForwardResult)."""

    @abstractmethod
    async def send(self, payload: ExternalQueryPayload) -> ForwardResult:
        """Deliver the query payload to the external system."""


class HttpExternalQueryAdapter(ExternalQueryAdapter):
    """Resilient HTTP POST adapter with auth, HMAC signing, idempotency, and retries."""

    def __init__(
        self,
        *,
        url: str,
        enabled: bool = True,
        auth_mode: Literal["bearer", "api_key", "none"] = "bearer",
        api_key: str = "",
        api_key_header: str = "X-API-Key",
        signing_secret: str = "",
        timeout_seconds: float = 10.0,
        max_retries: int = 3,
        backoff_base_seconds: float = 0.5,
        payload_mapper: PayloadMapper | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = (url or "").strip()
        self._enabled = enabled
        self._auth_mode = auth_mode
        self._api_key = (api_key or "").strip()
        self._api_key_header = (api_key_header or "X-API-Key").strip()
        self._signing_secret = (signing_secret or "").strip()
        self._timeout = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._backoff_base = max(0.0, backoff_base_seconds)
        self._payload_mapper = payload_mapper
        self._transport = transport

    @property
    def name(self) -> str:
        return "http-external-query"

    def _build_body(self, payload: ExternalQueryPayload) -> bytes:
        data = (
            self._payload_mapper(payload)
            if self._payload_mapper is not None
            else payload.model_dump(mode="json")
        )
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def _build_headers(self, payload: ExternalQueryPayload, body_bytes: bytes) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Inocys-ExternalQueryForwarder/1.0",
            "Idempotency-Key": payload.idempotency_key,
            "X-Inocys-Event": payload.event,
        }
        if self._api_key:
            if self._auth_mode == "bearer":
                headers["Authorization"] = f"Bearer {self._api_key}"
            elif self._auth_mode == "api_key":
                headers[self._api_key_header] = self._api_key
        if self._signing_secret:
            headers["X-Inocys-Signature"] = compute_hmac_signature(
                body_bytes, self._signing_secret
            )
        return headers

    @staticmethod
    def _is_retryable_status(code: int) -> bool:
        return code == 429 or 500 <= code <= 599

    async def send(self, payload: ExternalQueryPayload) -> ForwardResult:
        if not self._enabled or not self._url:
            return ForwardResult(
                adapter=self.name,
                delivered=False,
                skipped=True,
                idempotency_key=payload.idempotency_key,
                error="External query API is disabled or URL not configured.",
            )

        body_bytes = self._build_body(payload)
        headers = self._build_headers(payload, body_bytes)
        total_attempts = self._max_retries + 1
        attempts_made = 0
        last_status: int | None = None
        last_error: str | None = None

        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            for attempt in range(1, total_attempts + 1):
                attempts_made = attempt
                try:
                    res = await client.post(self._url, content=body_bytes, headers=headers)
                    last_status = res.status_code
                    if 200 <= res.status_code < 300:
                        return ForwardResult(
                            adapter=self.name,
                            delivered=True,
                            status_code=res.status_code,
                            attempts=attempts_made,
                            idempotency_key=payload.idempotency_key,
                        )
                    last_error = f"HTTP {res.status_code}: {res.text[:200]}"
                    if not self._is_retryable_status(res.status_code):
                        break
                except httpx.HTTPError as exc:
                    last_error = f"{type(exc).__name__}: {exc}"

                if attempt < total_attempts and self._backoff_base > 0:
                    await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))

        logger.warning(
            "External query forward failed after %d attempt(s) [key=%s]: %s",
            attempts_made,
            payload.idempotency_key,
            last_error,
        )
        return ForwardResult(
            adapter=self.name,
            delivered=False,
            status_code=last_status,
            attempts=attempts_made,
            idempotency_key=payload.idempotency_key,
            error=last_error,
        )


class ExternalQueryDispatcher:
    """Dispatches query payloads to one or more registered ExternalQueryAdapters."""

    def __init__(self, adapters: list[ExternalQueryAdapter] | None = None) -> None:
        self._adapters: list[ExternalQueryAdapter] = list(adapters or [])

    def register(self, adapter: ExternalQueryAdapter) -> None:
        self._adapters.append(adapter)

    async def dispatch(self, payload: ExternalQueryPayload) -> list[ForwardResult]:
        if not self._adapters:
            return [
                ForwardResult(
                    adapter="none",
                    delivered=False,
                    skipped=True,
                    idempotency_key=payload.idempotency_key,
                    error="No external query adapters registered.",
                )
            ]
        results = await asyncio.gather(
            *(adapter.send(payload) for adapter in self._adapters),
            return_exceptions=True,
        )
        out: list[ForwardResult] = []
        for adapter, res in zip(self._adapters, results):
            if isinstance(res, Exception):
                logger.warning("Adapter %s raised unexpected error: %s", adapter.name, res)
                out.append(
                    ForwardResult(
                        adapter=adapter.name,
                        delivered=False,
                        idempotency_key=payload.idempotency_key,
                        error=f"{type(res).__name__}: {res}",
                    )
                )
            else:
                out.append(res)
        return out

    def dispatch_background(self, payload: ExternalQueryPayload) -> asyncio.Task[list[ForwardResult]]:
        """Schedule non-blocking delivery on the active event loop."""
        return asyncio.create_task(self.dispatch(payload))


def get_external_query_dispatcher() -> ExternalQueryDispatcher:
    """Build the default dispatcher from application settings."""
    s = get_settings()
    adapter = HttpExternalQueryAdapter(
        url=getattr(s, "external_query_api_url", ""),
        enabled=bool(getattr(s, "external_query_api_enabled", False)),
        auth_mode=getattr(s, "external_query_api_auth_mode", "bearer"),
        api_key=getattr(s, "external_query_api_key", ""),
        api_key_header=getattr(s, "external_query_api_header", "X-API-Key"),
        signing_secret=getattr(s, "external_query_api_signing_secret", ""),
        timeout_seconds=float(getattr(s, "external_query_api_timeout_seconds", 10.0)),
        max_retries=int(getattr(s, "external_query_api_max_retries", 3)),
    )
    return ExternalQueryDispatcher([adapter])
