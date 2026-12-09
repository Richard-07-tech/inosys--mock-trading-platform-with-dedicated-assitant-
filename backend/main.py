"""
main.py – FastAPI application factory and entry point.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth_routes import router as auth_router
from app.api.batch_routes import router as batch_router
from app.api.external_query_routes import router as external_query_router
from app.api.market_routes import router as market_router
from app.api.ticket_routes import router as ticket_router
from app.config import get_app_behavior, get_settings
from app.db.database import init_db
from app.db.seed_tech import seed_tech_from_env
from app.providers.e5_embedding import warm_e5_model
from app.services.market_data_service import MarketDataService
from app.utils.logger import get_logger, setup_logging
from assistant_module import AssistantConfig, mount_assistant

logger = get_logger(__name__)


_INSECURE_JWT_DEFAULT = "dev_only_insecure_fallback_set_JWT_SECRET_KEY_in_env"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_level)
    jwt_secret = (settings.jwt_secret_key or "").strip()
    if not jwt_secret or jwt_secret == _INSECURE_JWT_DEFAULT or len(jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET_KEY must be set to a strong secret (>= 32 chars) in .env")
    await init_db()
    await seed_tech_from_env()
    behavior = get_app_behavior()
    if behavior.providers.embeddings == "e5":
        await warm_e5_model(behavior.rag.e5_model)
    market_service: MarketDataService | None = getattr(app.state, "market_service", None)
    if market_service is not None:
        await market_service.start()
    logger.info("Starting Deepgram STT Framework (model=%s)", settings.stt_model)
    try:
        yield
    finally:
        if market_service is not None:
            await market_service.stop()
        logger.info("Shutdown complete")


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)
    is_production = str(getattr(settings, "app_env", "development")).strip().lower() == "production"

    app = FastAPI(
        title="Deepgram STT Framework",
        description=(
            "Production-quality speech-to-text API powered by Deepgram Nova-3.\n\n"
            "**Modes:** Batch file transcription · Live microphone streaming\n\n"
            "**Languages:** English, Hindi, Tamil, Bengali, Gujarati, Kannada, "
            "Marathi, Punjabi, Telugu, Urdu, Multilingual (Hinglish)"
        ),
        version="1.0.0",
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
        lifespan=lifespan,
    )

    # ── CORS (configured via CORS_ALLOWED_ORIGINS; defaults to own local origin) ─
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self'; "
            "worker-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "connect-src 'self' ws: wss:; "
            "media-src 'self' blob:; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        return response

    # ── Mount reusable AssistantModule (RAG + LLM + STT/TTS + /v1/* + legacy chat/tts/live) ──
    mount_assistant(
        app,
        AssistantConfig(
            base_dir=Path(__file__).resolve().parent,
            brand_name="Inocys",
            include_legacy_routes=True,
        ),
        settings=settings,
    )

    # ── Host-project routes (Terminal market data, Auth, Tickets, Batch STT) ──
    app.state.market_service = MarketDataService(settings)
    app.include_router(auth_router)
    app.include_router(batch_router)
    app.include_router(external_query_router)
    app.include_router(market_router)
    app.include_router(ticket_router)

    # ── Serve frontend (sibling ../frontend directory, fallback ./frontend) ───
    _root_dir = Path(__file__).resolve().parent
    frontend_dir = _root_dir.parent / "frontend" if (_root_dir.parent / "frontend").exists() else _root_dir / "frontend"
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
        logger.error("Unhandled exception: %s", type(exc).__name__, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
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
