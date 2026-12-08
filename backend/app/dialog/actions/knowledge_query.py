"""knowledge_query action backed by KnowledgeRetriever (policy-first RAG)."""

from __future__ import annotations

import asyncio
from typing import Any

from app.dialog.actions.base import Action, ActionContext, ActionResult
from app.rag.retriever import KnowledgeRetriever


class KnowledgeQueryAction(Action):
    name = "knowledge_query"
    description = "Search Inocys policies and support documentation for grounded answers."
    parameters_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "User question to search in knowledge base"},
            "top_k": {"type": "integer", "description": "Maximum passages to return", "default": 4},
        },
        "required": ["query"],
    }

    def __init__(self, retriever: Any) -> None:
        self._retriever = retriever

    async def run(self, ctx: ActionContext, **params: Any) -> ActionResult:
        query = str(params.get("query") or "").strip()
        if not query:
            return ActionResult(ok=True, data={"context": "", "chunks": []})
        top_k = params.get("top_k")
        # Offload CPU-bound E5 model.encode() / sync Qdrant client search off the asyncio loop
        # and retrieve once rather than twice.
        chunks = await asyncio.to_thread(self._retriever.retrieve, query, top_k=top_k)
        context = "\n\n---\n\n".join(
            f"[{r.chunk.category.upper()} | {r.chunk.source_file} | {r.chunk.heading}]\n{r.chunk.text}"
            for r in chunks
        )
        return ActionResult(
            ok=True,
            data={
                "context": context,
                "chunks": [
                    {
                        "id": r.chunk.chunk_id,
                        "category": r.chunk.category,
                        "source": r.chunk.source_file,
                        "heading": r.chunk.heading,
                        "score": round(r.score, 4),
                    }
                    for r in chunks
                ],
            },
        )
