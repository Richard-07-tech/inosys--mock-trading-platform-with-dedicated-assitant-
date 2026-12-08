"""create_ticket action plugin wrapping SQLite ticket creation."""

from __future__ import annotations

from typing import Any

from app.dialog.actions.base import Action, ActionContext, ActionResult


class CreateTicketAction(Action):
    name = "create_ticket"
    description = "Open a support ticket for account-specific, technical, compliance, or business requests."
    parameters_schema = {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "The user's support question"},
            "reason": {"type": "string", "description": "Escalation reason"},
            "team": {"type": "string", "description": "Target support team"},
        },
        "required": ["question", "reason"],
    }

    async def run(self, ctx: ActionContext, **params: Any) -> ActionResult:
        db = ctx.extra.get("db")
        if db is None or ctx.user_id is None:
            return ActionResult(ok=False, error="Authenticated user and DB session required.")
        from app.services.ticket_service import VALID_TICKET_TEAMS, create_ticket

        raw_team = str(params.get("team") or "").strip()
        resolved_team = raw_team if raw_team in VALID_TICKET_TEAMS else None
        raw_query = str(params.get("question") or params.get("raw_query") or "").strip()
        if not raw_query:
            return ActionResult(ok=False, error="Ticket question is required.")

        ticket = await create_ticket(
            db,
            user_id=ctx.user_id,
            raw_query=raw_query,
            reason=str(params.get("reason") or "Escalated by assistant"),
            team=resolved_team,
        )
        return ActionResult(ok=True, data={"ticket_id": ticket.id, "team": ticket.team})
