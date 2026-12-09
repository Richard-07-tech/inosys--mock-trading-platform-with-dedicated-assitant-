"""
app/llm/base.py – Abstract LLMProvider interface and unified LLM exceptions.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, AsyncIterator


class LLMProviderError(Exception):
    """Base error for all LLM provider failures."""


class LLMAuthError(LLMProviderError):
    """Invalid or missing API key (HTTP 401/403)."""


class LLMRateLimitError(LLMProviderError):
    """Provider rate limit exceeded (HTTP 429)."""


class LLMTimeoutError(LLMProviderError):
    """Request to provider timed out."""


class LLMNetworkError(LLMProviderError):
    """Network drop or unreachable provider endpoint."""


class LLMProvider(ABC):
    """Abstract interface for chat & streaming LLMs."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable provider name (for logging, never contains secrets)."""
        ...

    @property
    @abstractmethod
    def default_model(self) -> str:
        """Default model identifier for this provider."""
        ...

    @abstractmethod
    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 512,
    ) -> str:
        """Send chat messages and return the full assistant response."""
        ...

    @abstractmethod
    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        """Send chat messages and yield text delta tokens as they arrive."""
        ...

    async def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.6,
        max_tokens: int = 512,
    ) -> dict[str, Any] | None:
        """Optional tool-calling chat turn. Return None if provider does not support tools."""
        return None
