"""Provider contracts and domain errors for text-to-speech."""

from abc import ABC, abstractmethod


class TTSError(Exception):
    """Base class for expected text-to-speech failures."""


class ConfigurationError(TTSError):
    """Required provider configuration is missing or invalid."""


class AuthenticationError(TTSError):
    """The speech provider rejected its credentials."""


class RateLimitError(TTSError):
    """The speech provider rejected a request due to rate limiting."""


class ProviderTimeoutError(TTSError):
    """A speech provider request timed out."""


class ProviderNetworkError(TTSError):
    """A speech provider request failed or returned an unusable response."""


class InvalidInputError(TTSError):
    """The text input is missing, invalid, or too large."""


class TTSProvider(ABC):
    """Interface implemented by asynchronous text-to-speech providers."""

    @abstractmethod
    async def synthesize(self, text: str) -> bytes:
        """Return synthesized WAV audio bytes for text."""

    async def stream(self, text: str):
        """Optional streaming interface; providers may override this method."""
        raise NotImplementedError("This provider does not support audio streaming.")
