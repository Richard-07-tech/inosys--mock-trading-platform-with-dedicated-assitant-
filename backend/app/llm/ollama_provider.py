"""
app/llm/ollama_provider.py – Local Ollama OpenAI-compatible fallback provider.
"""

from __future__ import annotations

from app.llm.openai_compat import OpenAICompatibleLLMProvider


class OllamaProvider(OpenAICompatibleLLMProvider):
    """Local Ollama provider via its OpenAI-compatible /v1 endpoint."""

    def __init__(
        self,
        base_url: str = "http://localhost:11434/v1",
        default_model: str = "llama3.2",
        timeout: float = 30.0,
    ) -> None:
        super().__init__(
            provider_name="ollama",
            api_key="ollama",  # Ollama does not require a real key
            base_url=base_url,
            default_model=default_model,
            timeout=timeout,
        )
