"""
app/llm/openrouter_provider.py – OpenRouter OpenAI-compatible fallback provider.
"""

from __future__ import annotations

from app.llm.openai_compat import OpenAICompatibleLLMProvider

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


class OpenRouterProvider(OpenAICompatibleLLMProvider):
    """OpenRouter fallback provider via OpenAI-compatible API."""

    def __init__(
        self,
        api_key: str,
        default_model: str = "openrouter/auto",
        timeout: float = 15.0,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("OPENROUTER_API_KEY is not set.")
        super().__init__(
            provider_name="openrouter",
            api_key=api_key,
            base_url=OPENROUTER_BASE_URL,
            default_model=default_model,
            timeout=timeout,
        )
