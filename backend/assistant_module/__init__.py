"""Standalone, reusable Voice & Chat Assistant module.

Drop into any FastAPI project with:

    from assistant_module import AssistantConfig, mount_assistant
    mount_assistant(app, AssistantConfig(brand_name="MyApp"))
"""

from app.core.sessions import InMemorySessionStore, SessionState, SessionStore
from app.dialog.actions.base import Action, ActionContext, ActionRegistry, ActionResult
from app.dialog.engine import DialogEngine
from app.services.voice_pipeline import VoiceTurnPipeline
from assistant_module.config import AssistantConfig
from assistant_module.module import AssistantModule, build_assistant_module, mount_assistant

__all__ = [
    "Action",
    "ActionContext",
    "ActionRegistry",
    "ActionResult",
    "AssistantConfig",
    "AssistantModule",
    "DialogEngine",
    "InMemorySessionStore",
    "SessionState",
    "SessionStore",
    "VoiceTurnPipeline",
    "build_assistant_module",
    "mount_assistant",
]
