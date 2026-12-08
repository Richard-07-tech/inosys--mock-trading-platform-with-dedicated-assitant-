"""FastAPI routes and injectable access-control dependencies."""

import asyncio
from collections import OrderedDict, deque
import hmac
import json
import os
import time
from typing import Any, Callable, AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from app.utils.security import normalize_text

from tts_module.providers.base import (
    AuthenticationError,
    ConfigurationError,
    InvalidInputError,
    ProviderNetworkError,
    ProviderTimeoutError,
    RateLimitError,
)
from tts_module.service import TTSService


class _ProcessRateLimiter:
    def __init__(self, *, max_requests: int = 30, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._requests: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def check(self, key: str) -> bool:
        now = time.monotonic()
        async with self._lock:
            cutoff = now - self.window_seconds
            requests = self._requests.get(key, deque())
            while requests and requests[0] <= cutoff:
                requests.popleft()
            if len(requests) >= self.max_requests:
                self._requests[key] = requests
                self._requests.move_to_end(key)
                return False
            requests.append(now)
            self._requests[key] = requests
            self._requests.move_to_end(key)
            while len(self._requests) > 2048:
                self._requests.popitem(last=False)
            return True


_default_limiter = _ProcessRateLimiter()


async def require_tts_auth(request: Request) -> None:
    """Default fail-closed auth; set TTS_API_TOKEN or inject app auth."""
    expected = os.getenv("TTS_API_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="TTS authentication is not configured.",
        )
    authorization = request.headers.get("authorization", "")
    scheme, separator, supplied = authorization.partition(" ")
    if (
        not separator
        or scheme.lower() != "bearer"
        or not hmac.compare_digest(supplied.strip(), expected)
    ):
        raise HTTPException(status_code=401, detail="Authentication required.")


async def default_tts_rate_limit(request: Request) -> None:
    """Limit each client to 30 synthesis requests per minute by default."""
    client_key = request.client.host if request.client else "unknown"
    if not await _default_limiter.check(client_key):
        raise HTTPException(status_code=429, detail="Too many TTS requests.")


async def _read_json(request: Request, body_limit: int) -> Any:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > body_limit:
            raise HTTPException(status_code=413, detail="Request body is too large.")
        body.extend(chunk)
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid request body.") from None


def create_tts_router(
    service: TTSService,
    *,
    auth_dependency: Callable[..., Any] = require_tts_auth,
    rate_limit_dependency: Callable[..., Any] = default_tts_rate_limit,
    csrf_dependency: Callable[..., Any] | None = None,
) -> APIRouter:
    """Create the TTS API router with application-provided dependency hooks."""
    router = APIRouter()
    synthesis_dependencies = [
        Depends(auth_dependency),
        Depends(rate_limit_dependency),
    ]
    if csrf_dependency is not None:
        synthesis_dependencies.append(Depends(csrf_dependency))

    @router.post(
        "/api/tts",
        dependencies=synthesis_dependencies,
    )
    async def synthesize(request: Request) -> Response:
        payload = await _read_json(request, min(64 * 1024, service.max_chars * 12 + 1024))
        if not isinstance(payload, dict) or set(payload) != {"text"}:
            raise HTTPException(status_code=400, detail="Expected a JSON body with text.")
        text = payload["text"]
        if not isinstance(text, str):
            raise HTTPException(status_code=400, detail="Text must be a string.")
        try:
            text = normalize_text(text, max_chars=service.max_chars, allow_newlines=True)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid text input.") from None

        try:
            # Pull the first chunk inside the try/except so validation errors
            # (400) and provider auth/network errors (502/503/504) are mapped
            # to proper HTTP status codes before StreamingResponse starts.
            stream_iter = service.stream_sentences(text)
            first_chunk = await anext(stream_iter, None)

            async def _audio_stream() -> AsyncIterator[bytes]:
                if first_chunk is not None:
                    yield first_chunk
                async for chunk in stream_iter:
                    yield chunk

            return StreamingResponse(
                _audio_stream(),
                media_type=service.media_type,
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        except InvalidInputError:
            raise HTTPException(status_code=400, detail="Invalid text input.") from None
        except AuthenticationError:
            raise HTTPException(status_code=502, detail="Speech provider unavailable.") from None
        except RateLimitError:
            raise HTTPException(status_code=503, detail="Speech service is busy.") from None
        except ProviderTimeoutError:
            raise HTTPException(status_code=504, detail="Speech synthesis timed out.") from None
        except ProviderNetworkError:
            raise HTTPException(status_code=502, detail="Speech provider unavailable.") from None
        except ConfigurationError:
            raise HTTPException(status_code=503, detail="Speech service is not configured.") from None

    @router.get("/api/tts/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return router
