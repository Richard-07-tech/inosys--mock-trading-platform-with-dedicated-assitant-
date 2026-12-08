"""Action plugin ABC and ActionRegistry (Phase 1 deterministic + Phase 2 LLM tools)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class ActionContext:
    session_id: str
    user_id: int | None = None
    language_code: str = "en-IN"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionResult:
    ok: bool
    data: Any = None
    error: str = ""


class Action(ABC):
    """Plugin interface for dialog actions."""

    name: str
    description: str
    parameters_schema: dict[str, Any]

    @abstractmethod
    async def run(self, ctx: ActionContext, **params: Any) -> ActionResult: ...


class ActionRegistry:
    """Holds registered Action plugins and exports OpenAI-compatible tool schemas."""

    def __init__(self) -> None:
        self._actions: dict[str, Action] = {}

    def register(self, action: Action) -> None:
        self._actions[action.name] = action

    def get(self, name: str) -> Action | None:
        return self._actions.get(name)

    def list_names(self) -> list[str]:
        return sorted(self._actions.keys())

    def to_llm_tools(self) -> list[dict[str, Any]]:
        """Export registered actions in OpenAI `tools` format for Phase 2 tool-calling."""
        return [
            {
                "type": "function",
                "function": {
                    "name": action.name,
                    "description": action.description,
                    "parameters": action.parameters_schema,
                },
            }
            for action in self._actions.values()
        ]

    async def run(self, name: str, ctx: ActionContext, **params: Any) -> ActionResult:
        action = self._actions.get(name)
        if action is None:
            return ActionResult(ok=False, error=f"Unknown action: {name}")
        try:
            return await action.run(ctx, **params)
        except Exception as exc:
            logger.warning("Action %s failed: %s", name, type(exc).__name__)
            return ActionResult(ok=False, error="Action failed")
