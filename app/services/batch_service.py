"""
app/services/batch_service.py – Business logic for batch transcription.

Validates file, enforces size/MIME limits, calls the STT provider,
stores results in an in-memory cache for export.
"""
from __future__ import annotations

import hashlib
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


def _validate_file(file: UploadFile, size: int) -> None:
    settings = get_settings()

    if size > settings.max_upload_bytes:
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

    ct = (file.content_type or "").lower()
    if ct and ct not in ALLOWED_MIME_TYPES:
        logger.warning("Unusual content-type '%s' – proceeding anyway", ct)


async def run_batch_transcription(
    file: UploadFile,
    provider: STTProvider,
    *,
    language: str = "en",
    smart_format: bool = True,
    punctuate: bool = True,
    diarize: bool = False,
) -> dict[str, Any]:
    """Read the upload, validate it, call the provider, cache & return result."""
    audio_bytes = await file.read()
    _validate_file(file, len(audio_bytes))

    settings = get_settings()
    model = settings.stt_model
    mimetype = file.content_type or "audio/mpeg"

    logger.info(
        "batch job start | file=%s size=%d lang=%s model=%s",
        file.filename,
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

    job_id = str(uuid.uuid4())
    response_payload = {
        **result,
        "job_id": job_id,
        "filename": file.filename,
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
            detail=f"Job '{job_id}' not found. Results are cached in memory only.",
        )
    return result
