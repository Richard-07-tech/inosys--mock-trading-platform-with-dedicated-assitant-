"""TTS service orchestration, limits, and audio assembly."""

import asyncio
from io import BytesIO
import wave

from tts_module.providers.base import InvalidInputError, ProviderTimeoutError, TTSProvider
from tts_module.text_prep import prepare_text, split_into_chunks


class TTSService:
    """Validate, clean, chunk, and synthesize user-provided text."""

    media_type = "audio/wav"

    def __init__(
        self,
        provider: TTSProvider,
        *,
        max_chars: int = 5000,
        chunk_chars: int = 1200,
        timeout_seconds: float = 30.0,
    ) -> None:
        if max_chars < 1 or chunk_chars < 1 or timeout_seconds <= 0:
            raise ValueError("TTS limits and timeout must be positive.")
        self.provider = provider
        self.max_chars = max_chars
        self.chunk_chars = chunk_chars
        self.timeout_seconds = timeout_seconds

    async def synthesize(self, text: str) -> bytes:
        if not isinstance(text, str) or not text.strip():
            raise InvalidInputError("Text input is required.")
        if len(text) > self.max_chars:
            raise InvalidInputError("Text input exceeds the configured character limit.")

        prepared = prepare_text(text)
        if not prepared:
            raise InvalidInputError("Text input contains no speakable content.")
        chunks = split_into_chunks(prepared, self.chunk_chars)

        try:
            audio_parts = await asyncio.wait_for(
                self._synthesize_chunks(chunks),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise ProviderTimeoutError("TTS synthesis timed out.") from exc

        if len(audio_parts) == 1:
            return audio_parts[0]
        return self._combine_wav(audio_parts)

    async def _synthesize_chunks(self, chunks: list[str]) -> list[bytes]:
        return [await self.provider.synthesize(chunk) for chunk in chunks]

    @staticmethod
    def _combine_wav(audio_parts: list[bytes]) -> bytes:
        output = BytesIO()
        expected_params: tuple[int, int, int, str, str] | None = None

        try:
            with wave.open(output, "wb") as writer:
                for audio in audio_parts:
                    with wave.open(BytesIO(audio), "rb") as reader:
                        params = reader.getparams()
                        current_params = (
                            params.nchannels,
                            params.sampwidth,
                            params.framerate,
                            params.comptype,
                            params.compname,
                        )
                        if expected_params is None:
                            expected_params = current_params
                            writer.setparams(params)
                        elif current_params != expected_params:
                            raise InvalidInputError(
                                "The provider returned incompatible audio chunks."
                            )
                        writer.writeframes(reader.readframes(reader.getnframes()))
        except (wave.Error, EOFError) as exc:
            raise InvalidInputError("The provider returned invalid WAV audio.") from exc
        return output.getvalue()
