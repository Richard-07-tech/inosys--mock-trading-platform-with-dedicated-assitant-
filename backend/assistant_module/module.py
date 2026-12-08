"""Reusable AssistantModule facade for mounting the voice/chat assistant into any FastAPI app."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from app.api.live_routes import router as live_router
from app.api.tts_routes import build_tts_router
from app.api.v1.elevenlabs_agent_routes import router as elevenlabs_agent_router
from app.api.v1.vapi_routes import router as vapi_router
from app.api.v1.voice_routes import router as v1_router
from app.config import AppBehaviorConfig, Settings, get_app_behavior, get_settings
from app.core.sessions import SessionStore, build_session_store
from app.dialog.actions.base import ActionRegistry
from app.dialog.actions.create_ticket import CreateTicketAction
from app.dialog.actions.knowledge_query import KnowledgeQueryAction
from app.dialog.actions.phase2_actions import (
    GetOrderStatusAction,
    GetUserDataAction,
    HandoffToHumanAction,
)
from app.dialog.engine import DialogEngine
from app.llm.base import LLMProvider
from app.llm.factory import build_llm_provider
from app.providers.base import AudioSTTProvider, TTSProvider
from app.providers.registry import build_stt_provider, build_tts_provider
from app.rag.qdrant_store import build_knowledge_retriever
from app.services.assistant_policy import set_shared_retriever
from app.services.voice_pipeline import VoiceTurnPipeline
from assistant_module.config import AssistantConfig


@lru_cache(maxsize=4)
def _cached_retriever(
    base_dir_str: str,
    corpus_paths_key: tuple[str, ...],
    qdrant_url: str,
    embedding_backend: str,
    e5_model: str,
):
    behavior = get_app_behavior()
    return build_knowledge_retriever(
        list(corpus_paths_key),
        base_dir=Path(base_dir_str),
        qdrant_url=qdrant_url,
        embedding_backend=embedding_backend,
        e5_model=e5_model,
        top_k=behavior.rag.top_k,
        min_score=behavior.rag.min_score,
        chunk_chars=behavior.rag.chunk_chars,
        policy_priority_boost=behavior.rag.policy_priority_boost,
    )


@dataclass
class AssistantModule:
    """Self-contained assistant runtime holding engine, pipeline, sessions, and registry."""

    config: AssistantConfig
    settings: Settings
    behavior: AppBehaviorConfig
    retriever: Any
    registry: ActionRegistry
    sessions: SessionStore
    llm: LLMProvider | None
    stt: AudioSTTProvider
    tts: TTSProvider
    engine: DialogEngine | None
    pipeline: VoiceTurnPipeline | None
    arch_meta: dict[str, Any]


def build_assistant_module(
    config: AssistantConfig | None = None,
    *,
    settings: Settings | None = None,
    behavior: AppBehaviorConfig | None = None,
) -> AssistantModule:
    """Construct all assistant components cleanly without coupling to host-app routes."""
    cfg = config or AssistantConfig()
    resolved_settings = settings or get_settings()
    resolved_behavior = behavior or get_app_behavior()

    corpus = cfg.corpus_paths if cfg.corpus_paths is not None else list(resolved_behavior.rag.corpus_paths)
    if cfg.retriever_factory is not None:
        retriever = cfg.retriever_factory(cfg, resolved_settings, resolved_behavior)
    else:
        retriever = _cached_retriever(
            str(cfg.base_dir.resolve()),
            tuple(corpus),
            resolved_settings.qdrant_url,
            resolved_behavior.providers.embeddings,
            resolved_behavior.rag.e5_model,
        )

    registry = ActionRegistry()
    registry.register(KnowledgeQueryAction(retriever))
    if cfg.include_default_actions:
        registry.register(CreateTicketAction())
        registry.register(GetUserDataAction())
        registry.register(GetOrderStatusAction())
        registry.register(HandoffToHumanAction())
    for action in cfg.extra_actions:
        registry.register(action)

    sessions = build_session_store(resolved_settings.redis_url)
    llm_chain = build_llm_provider(resolved_settings)
    stt_adapter = build_stt_provider(resolved_settings, resolved_behavior)
    tts_adapter = build_tts_provider(resolved_settings, resolved_behavior)

    engine: DialogEngine | None = None
    pipeline: VoiceTurnPipeline | None = None
    if llm_chain is not None:
        engine = DialogEngine(
            llm=llm_chain,
            actions=registry,
            sessions=sessions,
            behavior=resolved_behavior,
        )
        pipeline = VoiceTurnPipeline(
            stt=stt_adapter,
            tts=tts_adapter,
            engine=engine,
            sentence_chunking=resolved_behavior.voice.sentence_chunking,
            max_sentence_chars=resolved_behavior.voice.max_sentence_chars,
        )

    chunks = getattr(retriever, "_chunks", [])
    arch_meta: dict[str, Any] = {
        "brand": cfg.brand_name,
        "stt": stt_adapter.name,
        "tts": tts_adapter.name,
        "llm": llm_chain.name if llm_chain else "none",
        "session_store": type(sessions).__name__,
        "rag_backend": type(retriever).__name__,
        "rag_chunks": len(chunks),
        "actions": registry.list_names(),
    }

    return AssistantModule(
        config=cfg,
        settings=resolved_settings,
        behavior=resolved_behavior,
        retriever=retriever,
        registry=registry,
        sessions=sessions,
        llm=llm_chain,
        stt=stt_adapter,
        tts=tts_adapter,
        engine=engine,
        pipeline=pipeline,
        arch_meta=arch_meta,
    )


def mount_assistant(
    app: FastAPI,
    config: AssistantConfig | None = None,
    *,
    settings: Settings | None = None,
    behavior: AppBehaviorConfig | None = None,
) -> AssistantModule:
    """Mount the reusable AssistantModule onto any FastAPI app in a single call."""
    module = build_assistant_module(config, settings=settings, behavior=behavior)

    app.state.assistant_module = module
    app.state.retriever = module.retriever
    app.state.session_store = module.sessions
    set_shared_retriever(module.retriever)
    if module.engine is not None:
        app.state.dialog_engine = module.engine
    if module.pipeline is not None:
        app.state.voice_pipeline = module.pipeline
    app.state.arch_meta = module.arch_meta

    # Mount v1 transport (/v1/voice/ws, /v1/respond, /v1/feedback, /v1/architecture/health, /v1/vapi/*, /v1/elevenlabs-agent/*)
    app.include_router(v1_router)
    app.include_router(vapi_router)
    app.include_router(elevenlabs_agent_router)

    # Optional legacy routes (/ws/live, /api/chat, /api/tts) for full compatibility
    if module.config.include_legacy_routes:
        app.include_router(live_router)
        tts_router, tts_service = build_tts_router(module.settings)
        app.state.tts_service = tts_service
        app.include_router(tts_router)

    return module
