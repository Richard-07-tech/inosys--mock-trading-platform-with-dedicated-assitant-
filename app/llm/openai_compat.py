"""
app/llm/openai_compat.py – Shared async OpenAI-compatible LLMProvider base.

Used by Groq, Cerebras, and local Ollama providers without duplicating logic.
"""
from __future__ import annotations

from typing import Any, AsyncIterator

import openai
from openai import AsyncOpenAI

from app.llm.base import (
    LLMAuthError,
    LLMNetworkError,
    LLMProvider,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
)
from app.utils.logger import get_logger

logger = get_logger(__name__)


def _translate_openai_error(provider_name: str, exc: Exception) -> LLMProviderError:
    """Map openai SDK exceptions to clean domain errors (never leaking keys)."""
    if isinstance(exc, openai.AuthenticationError):
        return LLMAuthError(f"[{provider_name}] Invalid or unauthorized API key.")
    if isinstance(exc, openai.RateLimitError):
        return LLMRateLimitError(f"[{provider_name}] Rate limit exceeded (429).")
    if isinstance(exc, openai.APITimeoutError):
        return LLMTimeoutError(f"[{provider_name}] Request timed out.")
    if isinstance(exc, openai.APIConnectionError):
        return LLMNetworkError(f"[{provider_name}] Network connection error.")
    if isinstance(exc, openai.APIStatusError):
        return LLMProviderError(
            f"[{provider_name}] HTTP {exc.status_code}: {exc.message}"
        )
    return LLMProviderError(f"[{provider_name}] Unexpected error: {exc}")


class OpenAICompatibleLLMProvider(LLMProvider):
    """Async LLM provider backed by openai.AsyncOpenAI with custom base_url."""

    def __init__(
        self,
        *,
        provider_name: str,
        api_key: str,
        base_url: str,
        default_model: str,
        timeout: float = 15.0,
    ) -> None:
        self._provider_name = provider_name
        self._default_model = default_model
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=0,  # Fail fast so fallback layer can switch immediately
        )
        logger.info(
            "%s LLM provider initialised (model=%s, base_url=%s)",
            provider_name,
            default_model,
            base_url,
        )

    @property
    def name(self) -> str:
        return self._provider_name

    @property
    def default_model(self) -> str:
        return self._default_model

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 512,
    ) -> str:
        chosen_model = model or self._default_model
        try:
            resp: Any = await self._client.chat.completions.create(
                model=chosen_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                max_tokens=max_tokens,
                stream=False,
            )
            return resp.choices[0].message.content or ""
        except Exception as exc:
            translated = _translate_openai_error(self._provider_name, exc)
            logger.warning("%s chat failed: %s", self._provider_name, translated)
            raise translated from exc

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        chosen_model = model or self._default_model
        try:
            stream_resp: Any = await self._client.chat.completions.create(
                model=chosen_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
            )
            async for chunk in stream_resp:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                content = getattr(delta, "content", None)
                if content:
                    yield content
        except Exception as exc:
            translated = _translate_openai_error(self._provider_name, exc)
            logger.warning("%s stream failed: %s", self._provider_name, translated)
            raise translated from exc
