"""
app/services/batch_service.py – Business logic for batch transcription.

Validates file extension, MIME type, magic bytes, and size cap (streaming),
uses randomized server-side filenames, calls the STT provider, and caches
results in memory only when STORE_TRANSCRIPTS=true.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException, UploadFile, status

from app.config import ALLOWED_EXTENSIONS, ALLOWED_MIME_TYPES, get_settings
from app.providers.base import STTProvider
from app.utils.logger import get_logger

logger = get_logger(__name__)

# In-memory result store: job_id → result dict (production would use Redis/DB)
_results: dict[str, dict[str, Any]] = {}


def _check_audio_magic_bytes(data: bytes, suffix: str) -> bool:
    """Verify the uploaded file header matches its claimed audio/video extension."""
    if len(data) < 4:
        return False
    if suffix == ".wav":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    if suffix == ".mp3":
        if data[:3] == b"ID3":
            return True
        return data[0] == 0xFF and (data[1] & 0xE0) == 0xE0
    if suffix in {".mp4", ".m4a"}:
        return len(data) >= 8 and data[4:8] == b"ftyp"
    if suffix == ".webm":
        return data[:4] == b"\x1a\x45\xdf\xa3"
    if suffix == ".ogg":
        return data[:4] == b"OggS"
    return False


def _validate_file(file: UploadFile, audio_bytes: bytes) -> str:
    settings = get_settings()

    if len(audio_bytes) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File too large. Max allowed: {settings.max_upload_mb} MB.",
        )

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported extension '{suffix}'. Allowed: {sorted(ALLOWED_EXTENSIONS)}",
        )

    ct = (file.content_type or "").split(";")[0].strip().lower()
    if ct and ct not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported media content type.",
        )

    if not _check_audio_magic_bytes(audio_bytes, suffix):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Uploaded file contents do not match the declared audio/video format.",
        )

    return suffix


async def run_batch_transcription(
    file: UploadFile,
    provider: STTProvider,
    *,
    language: str = "en",
    smart_format: bool = True,
    punctuate: bool = True,
    diarize: bool = False,
) -> dict[str, Any]:
    """Read the upload with a hard byte cap, validate it, call the provider, cache & return result."""
    settings = get_settings()
    max_bytes = settings.max_upload_bytes
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File too large. Max allowed: {settings.max_upload_mb} MB.",
            )
        chunks.append(chunk)
    audio_bytes = b"".join(chunks)

    suffix = _validate_file(file, audio_bytes)
    job_id = str(uuid.uuid4())
    safe_stored_name = f"{job_id}{suffix}"

    model = settings.stt_model
    mimetype = (file.content_type or "audio/mpeg").split(";")[0].strip().lower()

    logger.info(
        "batch job start | job=%s size=%d lang=%s model=%s",
        safe_stored_name,
        len(audio_bytes),
        language,
        model,
    )
    t0 = time.perf_counter()

    result = await provider.transcribe_file(
        audio_bytes,
        mimetype,
        language=language,
        model=model,
        smart_format=smart_format,
        punctuate=punctuate,
        diarize=diarize,
        utterances=diarize,
    )

    elapsed = time.perf_counter() - t0
    logger.info("batch job done in %.2fs | words=%d", elapsed, len(result.get("words", [])))

    response_payload = {
        **result,
        "job_id": job_id,
        "filename": safe_stored_name,
        "created_at": time.time(),
    }
    if settings.store_transcripts:
        _results[job_id] = response_payload
    return response_payload


def get_cached_result(job_id: str) -> dict[str, Any]:
    settings = get_settings()
    result = _results.get(job_id)
    if result is None:
        if not settings.store_transcripts:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Transcript storage is disabled (STORE_TRANSCRIPTS=false).",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found. Results are cached in memory only.",
        )
    return result
