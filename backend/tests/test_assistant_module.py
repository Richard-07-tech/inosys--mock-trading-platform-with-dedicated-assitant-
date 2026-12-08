"""Tests proving assistant_module mounts cleanly into any independent FastAPI project."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.rag.retriever import KnowledgeRetriever
from assistant_module import (
    Action,
    ActionContext,
    ActionResult,
    AssistantConfig,
    mount_assistant,
)


class _DummyProjectAction(Action):
    name = "lookup_invoice"
    description = "Custom host-project action for testing multi-project reuse."
    parameters_schema = {
        "type": "object",
        "properties": {"invoice_id": {"type": "string"}},
        "required": ["invoice_id"],
    }

    async def run(self, ctx: ActionContext, **params) -> ActionResult:
        return ActionResult(ok=True, data={"invoice_id": params.get("invoice_id"), "status": "paid"})


def test_assistant_module_mounts_into_independent_host_app():
    host_app = FastAPI(title="External Host Project")

    module = mount_assistant(
        host_app,
        AssistantConfig(
            base_dir=Path(__file__).resolve().parent.parent,
            brand_name="AcmePay",
            extra_actions=[_DummyProjectAction()],
            include_legacy_routes=False,
            retriever_factory=lambda cfg, settings, behavior: KnowledgeRetriever([]),
        ),
    )

    assert module.config.brand_name == "AcmePay"
    assert "lookup_invoice" in module.registry.list_names()
    assert hasattr(host_app.state, "assistant_module")
    assert hasattr(host_app.state, "session_store")

    client = TestClient(host_app)
    health = client.get("/v1/architecture/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["brand"] == "AcmePay"
    assert "lookup_invoice" in body["actions"]

    # Host app does NOT inherit Inocys terminal routes or legacy routes when include_legacy_routes=False
    assert client.get("/api/market/pairs").status_code == 404
    assert client.post("/api/chat", json={"text": "hi"}).status_code == 404


def test_floating_assistant_widget_markup_and_assets_served():
    from main import create_app

    app = create_app()
    client = TestClient(app)

    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert 'id="assistant-launcher"' in html
    assert 'id="ask-vault-btn"' not in html
    assert 'id="fw-lang-btn"' in html
    assert 'id="fw-lang-menu"' in html
    assert 'aria-controls="assistant-dock"' in html
    assert 'role="dialog"' in html
    assert 'floating-assistant.css' in html
    assert 'id="fw-minimize-btn"' in html
    assert 'id="fw-expand-btn"' in html

    assert client.get("/static/css/floating-assistant.css").status_code == 200
    assert client.get("/static/js/floating-assistant.js").status_code == 200
