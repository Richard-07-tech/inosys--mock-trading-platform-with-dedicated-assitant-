"""
app/llm/factory.py – Build the configured LLM provider chain from Settings.
"""

from __future__ import annotations

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.cerebras_provider import CerebrasProvider
from app.llm.fallback import FallbackLLMProvider
from app.llm.groq_provider import GroqProvider
from app.llm.ollama_provider import OllamaProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)


def build_llm_provider(settings: Settings) -> LLMProvider | None:
    """
    Construct the ordered LLM provider chain:
      1. Groq (primary)
      2. Sarvam (fallback 1, if SARVAM_API_KEY is set)
      3. Cerebras (fallback 2, if CEREBRAS_API_KEY is set)
      4. Ollama (fallback 3, if OLLAMA_ENABLED=true)
    Returns None if no LLM provider is configured.
    """
    providers: list[LLMProvider] = []

    if settings.groq_api_key and not settings.groq_api_key.lower().startswith("your_"):
        providers.append(
            GroqProvider(
                api_key=settings.groq_api_key,
                default_model=settings.groq_model,
                timeout=settings.llm_timeout_seconds,
            )
        )

    if settings.sarvam_api_key and not settings.sarvam_api_key.lower().startswith("your_"):
        from app.providers.sarvam_provider import SarvamLLMProvider

        providers.append(
            SarvamLLMProvider(
                api_key=settings.sarvam_api_key,
                timeout=settings.llm_timeout_seconds,
            )
        )

    if settings.cerebras_api_key and not settings.cerebras_api_key.lower().startswith("your_"):
        providers.append(
            CerebrasProvider(
                api_key=settings.cerebras_api_key,
                default_model=settings.cerebras_model,
                timeout=settings.llm_timeout_seconds,
            )
        )

    if settings.ollama_enabled:
        providers.append(
            OllamaProvider(
                base_url=settings.ollama_base_url,
                default_model=settings.ollama_model,
                timeout=max(settings.llm_timeout_seconds, 30.0),
            )
        )

    if not providers:
        logger.warning("No LLM providers configured (GROQ_API_KEY missing)")
        return None

    if len(providers) == 1:
        return providers[0]

    return FallbackLLMProvider(providers)
