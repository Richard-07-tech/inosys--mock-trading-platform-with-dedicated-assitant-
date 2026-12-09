"""
app/llm/cerebras_provider.py – Cerebras OpenAI-compatible fallback provider.
"""

from __future__ import annotations

from app.llm.openai_compat import OpenAICompatibleLLMProvider

CEREBRAS_BASE_URL = "https://api.cerebras.ai/v1"


class CerebrasProvider(OpenAICompatibleLLMProvider):
    """Cerebras fast-inference provider via OpenAI-compatible API."""

    def __init__(
        self,
        api_key: str,
        default_model: str = "llama3.1-8b",
        timeout: float = 15.0,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("CEREBRAS_API_KEY is not set.")
        super().__init__(
            provider_name="cerebras",
            api_key=api_key,
            base_url=CEREBRAS_BASE_URL,
            default_model=default_model,
            timeout=timeout,
        )
