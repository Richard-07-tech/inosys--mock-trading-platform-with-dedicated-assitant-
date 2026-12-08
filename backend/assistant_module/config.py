"""Configuration for mounting the reusable AssistantModule into any FastAPI host app."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.dialog.actions.base import Action


@dataclass
class AssistantConfig:
    """Host-project configuration for the standalone AssistantModule.

    Any FastAPI application can customize brand identity, RAG knowledge paths,
    custom tool actions, and optional legacy routes without modifying core assistant code.
    """

    base_dir: Path = field(default_factory=lambda: Path.cwd())
    brand_name: str = "Inocys"
    api_prefix: str = "/v1"
    corpus_paths: list[str] | None = None
    extra_actions: list[Action] = field(default_factory=list)
    include_default_actions: bool = True
    include_legacy_routes: bool = False
    retriever_factory: Callable[..., Any] | None = None
