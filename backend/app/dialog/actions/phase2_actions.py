"""Phase 2 Action plugins: get_user_data, get_order_status, handoff_to_human."""

from __future__ import annotations

from typing import Any

from app.dialog.actions.base import Action, ActionContext, ActionResult


class GetUserDataAction(Action):
    name = "get_user_data"
    description = "Fetch authenticated user's profile summary and open support ticket count."
    parameters_schema = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    async def run(self, ctx: ActionContext, **params: Any) -> ActionResult:
        if ctx.user_id is None:
            return ActionResult(ok=False, error="Authentication required for account lookup.")
        return ActionResult(
            ok=True,
            data={
                "user_id": ctx.user_id,
                "account_mode": "demo",
                "kyc_status": "demo_unverified",
                "note": "Inocys Terminal runs in demo mode; balances and orders are simulated.",
            },
        )


class GetOrderStatusAction(Action):
    name = "get_order_status"
    description = "Check status of a user's order ID (returns demo notice in Inocys Terminal)."
    parameters_schema = {
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "Order reference identifier"},
        },
        "required": ["order_id"],
    }

    async def run(self, ctx: ActionContext, **params: Any) -> ActionResult:
        order_id = str(params.get("order_id") or "").strip()
        if not order_id:
            return ActionResult(ok=False, error="order_id is required.")
        return ActionResult(
            ok=True,
            data={
                "order_id": order_id,
                "status": "simulated_demo",
                "note": "All orders in Inocys Terminal are simulated locally; no live exchange order exists.",
            },
        )


class HandoffToHumanAction(Action):
    name = "handoff_to_human"
    description = "Queue a conversation for human support agent handoff with routing team."
    parameters_schema = {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "Why human handoff is needed"},
            "team": {
                "type": "string",
                "enum": ["Trading Support", "Technical/Platform", "Compliance/Legal", "Business/Sales"],
                "default": "Trading Support",
            },
        },
        "required": ["reason"],
    }

    async def run(self, ctx: ActionContext, **params: Any) -> ActionResult:
        reason = str(params.get("reason") or "User requested human agent").strip()
        team = str(params.get("team") or "Trading Support")
        return ActionResult(
            ok=True,
            data={
                "handoff_queued": True,
                "session_id": ctx.session_id,
                "team": team,
                "reason": reason,
            },
        )
