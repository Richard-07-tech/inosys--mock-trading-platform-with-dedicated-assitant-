FROM python:3.11-slim

# ── System deps ───────────────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# ── Working directory ─────────────────────────────────────────────────────────
WORKDIR /app

# ── Install Python dependencies first (layer cache) ──────────────────────────
# Use uv for resilient parallel wheel downloads; install CPU-only PyTorch in its
# own cached layer first so sentence-transformers does not pull ~2.5 GB of CUDA wheels.
# Pinned to uv 0.13.13 on 2026-12-09
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=10 UV_CONCURRENT_DOWNLOADS=4 \
    uv pip install --system --index-url https://download.pytorch.org/whl/cpu torch

COPY backend/requirements.txt ./backend/requirements.txt
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=10 UV_CONCURRENT_DOWNLOADS=4 \
    uv pip install --system -r backend/requirements.txt

# ── Copy backend, frontend, and migration entrypoint ──────────────────────────
COPY backend/ ./backend/
COPY frontend/ ./frontend/
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh

# ── Non-root user for security ────────────────────────────────────────────────
RUN useradd -m -u 1001 sttuser \
    && mkdir -p /home/sttuser/.cache/huggingface /app/backend/data \
    && chown -R sttuser:sttuser /app /home/sttuser/.cache
USER sttuser

WORKDIR /app/backend

# ── Port ──────────────────────────────────────────────────────────────────────
EXPOSE 8000

# ── Health check ──────────────────────────────────────────────────────────────
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import httpx; httpx.get('http://localhost:8000/api/health').raise_for_status()"

# ── Start (run Alembic migrations once before Uvicorn workers fork) ───────────
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
