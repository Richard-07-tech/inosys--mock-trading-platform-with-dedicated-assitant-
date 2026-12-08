"""
app/utils/logger.py – Structured logging with automatic PII and secrets redaction filter.
"""
from __future__ import annotations

import logging
import sys


class PIISecretRedactingFilter(logging.Filter):
    """Safety-net filter that redacts secrets and PII from all log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        from app.utils.security import redact_pii

        if isinstance(record.msg, str):
            record.msg = redact_pii(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_pii(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_pii(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


def setup_logging(level: str = "INFO") -> None:
    """Configure root logger with structured format and PII/secret redaction filter."""
    fmt = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format=fmt,
        datefmt="%Y-%m-%dT%H:%M:%S",
        stream=sys.stdout,
        force=True,
    )
    redacting_filter = PIISecretRedactingFilter()
    root_logger = logging.getLogger()
    for handler in root_logger.handlers:
        handler.addFilter(redacting_filter)

    # Silence noisy third-party loggers
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
