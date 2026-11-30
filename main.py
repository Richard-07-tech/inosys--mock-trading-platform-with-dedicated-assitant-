"""
main.py – FastAPI application factory and entry point.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth_routes import router as auth_router
from app.api.batch_routes import router as batch_router
from app.api.live_routes import router as live_router
from app.api.ticket_routes import router as ticket_router
from app.api.tts_routes import build_tts_router
from app.config import get_settings
from app.db.database import init_db
from app.db.seed_tech import seed_tech_from_env
from app.utils.logger import get_logger, setup_logging

logger = get_logger(__name__)


_INSECURE_JWT_DEFAULT = "dev_only_insecure_fallback_set_JWT_SECRET_KEY_in_env"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_level)
    jwt_secret = (settings.jwt_secret_key or "").strip()
    if not jwt_secret or jwt_secret == _INSECURE_JWT_DEFAULT or len(jwt_secret) < 32:
        raise RuntimeError(
            "JWT_SECRET_KEY must be set to a strong secret (>= 32 chars) in .env"
        )
    await init_db()
    await seed_tech_from_env()
    logger.info("Starting Deepgram STT Framework (model=%s)", settings.stt_model)
    yield
    logger.info("Shutdown complete")


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)

    app = FastAPI(
        title="Deepgram STT Framework",
        description=(
            "Production-quality speech-to-text API powered by Deepgram Nova-3.\n\n"
            "**Modes:** Batch file transcription · Live microphone streaming\n\n"
            "**Languages:** English, Hindi, Tamil, Bengali, Gujarati, Kannada, "
            "Marathi, Punjabi, Telugu, Urdu, Multilingual (Hinglish)"
        ),
        version="1.0.0",
        lifespan=lifespan,
    )

    # ── CORS (restrict origins in production) ─────────────────────────────────
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # tighten for production
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://unpkg.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "connect-src 'self' ws: wss:; "
            "media-src 'self' blob:; "
            "frame-ancestors 'none'; "
            "base-uri 'self'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    # ── API routers ───────────────────────────────────────────────────────────
    app.include_router(auth_router)
    app.include_router(batch_router)
    app.include_router(live_router)
    app.include_router(ticket_router)
    tts_router, tts_service = build_tts_router(settings)
    app.state.tts_service = tts_service
    app.include_router(tts_router)

    # ── Serve frontend ────────────────────────────────────────────────────────
    frontend_dir = Path(__file__).parent / "frontend"
    if frontend_dir.exists():
        app.mount(
            "/static",
            StaticFiles(directory=str(frontend_dir)),
            name="static",
        )

        @app.get("/", include_in_schema=False)
        async def root() -> FileResponse:
            return FileResponse(frontend_dir / "index.html")

        @app.get("/queries", include_in_schema=False)
        async def queries_page() -> FileResponse:
            return FileResponse(frontend_dir / "queries.html")

        @app.get("/team", include_in_schema=False)
        async def team_page() -> FileResponse:
            return FileResponse(frontend_dir / "team.html")

    # ── Global error handler ──────────────────────────────────────────────────
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled exception: %s", exc, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "error": str(exc)},
        )

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        reload=False,
    )
