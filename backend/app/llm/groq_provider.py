"""
app/llm/groq_provider.py – Groq OpenAI-compatible LLM provider.
"""

from __future__ import annotations

from app.llm.openai_compat import OpenAICompatibleLLMProvider

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class GroqProvider(OpenAICompatibleLLMProvider):
    """Groq fast-inference provider via OpenAI-compatible API."""

    def __init__(
        self,
        api_key: str,
        default_model: str = "llama-3.3-70b-versatile",
        timeout: float = 15.0,
    ) -> None:
        if not api_key or api_key.lower().startswith("your_"):
            raise ValueError("GROQ_API_KEY is not set.")
        super().__init__(
            provider_name="groq",
            api_key=api_key,
            base_url=GROQ_BASE_URL,
            default_model=default_model,
            timeout=timeout,
        )
