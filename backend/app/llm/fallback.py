"""
app/llm/fallback.py – Auto-switching fallback wrapper over ordered LLMProviders.

On 429 (rate limit), timeout, or network error, automatically switches to the
next provider in the chain and logs which provider answered.
"""
from __future__ import annotations

from typing import Any, AsyncIterator

from app.llm.base import (
    LLMNetworkError,
    LLMProvider,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.utils.logger import get_logger

logger = get_logger(__name__)

_RETRYABLE_ERRORS = (LLMRateLimitError, LLMTimeoutError, LLMNetworkError)


class FallbackLLMProvider(LLMProvider):
    """Tries providers in order; fails over on rate-limit, timeout, or network drop."""

    def __init__(self, providers: list[LLMProvider]) -> None:
        if not providers:
            raise ValueError("FallbackLLMProvider requires at least one provider.")
        self._providers = providers
        self.last_used_provider: str | None = None

    @property
    def name(self) -> str:
        return "->".join(p.name for p in self._providers)

    @property
    def default_model(self) -> str:
        return self._providers[0].default_model

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 1024,
    ) -> str:
        last_exc: Exception | None = None
        for idx, provider in enumerate(self._providers):
            try:
                # Only pass explicit model override to primary; fallbacks use their own default
                use_model = model if idx == 0 else None
                reply = await provider.chat(
                    messages,
                    model=use_model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                self.last_used_provider = provider.name
                logger.info(
                    "LLM answered | provider=%s model=%s",
                    provider.name,
                    use_model or provider.default_model,
                )
                return reply
            except _RETRYABLE_ERRORS as exc:
                last_exc = exc
                logger.warning(
                    "LLM failover triggered | failed=%s reason=%s",
                    provider.name,
                    exc,
                )
                continue

        assert last_exc is not None
        raise last_exc

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        last_exc: Exception | None = None
        for idx, provider in enumerate(self._providers):
            use_model = model if idx == 0 else None
            yielded_any = False
            try:
                async for token in provider.stream(
                    messages,
                    model=use_model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                ):
                    if not yielded_any:
                        yielded_any = True
                        self.last_used_provider = provider.name
                        logger.info(
                            "LLM streaming | provider=%s model=%s",
                            provider.name,
                            use_model or provider.default_model,
                        )
                    yield token
                if not yielded_any:
                    self.last_used_provider = provider.name
                    logger.info(
                        "LLM stream completed (empty) | provider=%s model=%s",
                        provider.name,
                        use_model or provider.default_model,
                    )
                return
            except _RETRYABLE_ERRORS as exc:
                last_exc = exc
                if yielded_any:
                    # Already started streaming tokens to caller; cannot replay cleanly
                    logger.error(
                        "LLM stream interrupted mid-response | provider=%s reason=%s",
                        provider.name,
                        exc,
                    )
                    raise
                logger.warning(
                    "LLM failover triggered | failed=%s reason=%s",
                    provider.name,
                    exc,
                )
                continue

        assert last_exc is not None
        raise last_exc

    async def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 1024,
    ) -> dict[str, Any] | None:
        last_exc: Exception | None = None
        for idx, provider in enumerate(self._providers):
            try:
                use_model = model if idx == 0 else None
                res = await provider.chat_with_tools(
                    messages,
                    tools=tools,
                    model=use_model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                if res is not None:
                    self.last_used_provider = provider.name
                    return res
            except _RETRYABLE_ERRORS as exc:
                last_exc = exc
                logger.warning(
                    "LLM tool failover triggered | failed=%s reason=%s",
                    provider.name,
                    exc,
                )
                continue
        if last_exc is not None:
            raise last_exc
        return None
