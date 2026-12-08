"""Sync Inocys policies/support KB docs, transfer rules, and `create_ticket` tool to the ElevenLabs Agent.

Usage:
    python scripts/sync_elevenlabs_agent.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings

_EXP_ROOT = (
    ROOT.parent.parent / "exp" / "exp"
    if (ROOT.parent.parent / "exp" / "exp").exists()
    else ROOT.parent / "exp" / "exp"
)
KB_DIRS = (
    _EXP_ROOT / "policy",
    _EXP_ROOT / "general_support",
)

MARKER = "# Query Transfer Rules (When to Transfer vs. When NOT to Transfer)"

TRANSFER_RULES = """# Query Transfer Rules (When to Transfer vs. When NOT to Transfer)
You have an attached Inocys Knowledge Base containing official Inocys policies (Terms & Conditions, Privacy Policy, Refund Policy, Law Enforcement Requests) and general support guides (Fee Structure, Platform Flows, App Usage FAQ, Crypto Tax India, Travel Rule, About Us, Customer Support, Crypto Education). Always consult your Knowledge Base to answer questions about Inocys policies, fees, platform features, KYC steps, taxes, or support procedures directly and accurately.

# Language & Multilingual Support
- You support English, Hindi, Tamil, Telugu, Kannada, and Malayalam, as well as natural code-switching such as Hinglish or Tanglish.
- Always detect and reply in the same language the caller is speaking.
- If the caller asks to switch languages at any point (for example, "speak in Hindi" or "Tamil la pesunga"), switch immediately and stay in that language for the rest of the call.
- Speak naturally in the caller's language — keep crypto terms (Bitcoin, Ethereum, KYC, OTC, limit order, market order, Inocys) clear and easy to understand rather than over-translating technical terms.
- Keep spoken replies short (one to three sentences) in every language, with no markdown, bullet lists, or symbols.
- When calling `create_ticket`, always write `query_text` and `reason` in clear English so the Inocys support team can read it, while telling the caller their ticket number and team name in the caller's spoken language.

You also have a live client tool named `create_ticket` that actually transfers the caller's query to the Inocys human support team (creating a real ticket in My Queries and Team Console).

CRITICAL RULE: NEVER tell the caller that you transferred, escalated, or passed their query to a human team unless you FIRST call the `create_ticket` tool and receive a ticket number back. Wait for the tool result, then briefly tell the caller their exact ticket number and team name.

WHEN TO TRANSFER (call `create_ticket` immediately after summarizing the issue):
- Missing funds, uncredited/failed/delayed deposits, stuck withdrawals, wrong network/chain transfers, or balance discrepancies -> team: "Trading Support"
- Login errors, password resets, app crashes, chart/order-panel bugs, API or WebSocket disconnects -> team: "Technical/Platform"
- KYC pending/rejected/failed, account lockouts, fraud/scam/hacked reports, compliance complaints, or legal/subpoena requests -> team: "Compliance/Legal"
- Enterprise accounts, partnerships, institutional onboarding, OTC desk, or custom pricing -> team: "Business/Sales"
- Caller explicitly asks for a human agent or to open a ticket, OR asks a specific account/policy question not covered in your attached Knowledge Base.

WHEN NOT TO TRANSFER (answer directly in 1-3 short spoken sentences; do NOT call `create_ticket`):
- Any Inocys policy, fee structure, refund rule, privacy/terms detail, KYC process, travel rule, or platform question covered in your attached Knowledge Base — answer it directly from the Knowledge Base.
- Greetings, small talk, or simple clarifying questions.
- General crypto/blockchain education (Bitcoin, Ethereum, RSI, MACD, limit vs. market orders, wallets, gas fees, general Indian crypto tax 30% + 1% TDS).
- General app how-to questions (switching pairs/timeframes, viewing order book, placing simulated demo orders, checking My Queries).
- Crypto market outlook or investing questions: give one short neutral sentence plus "Do your own research — nothing here is assured and the decision is yours." Uncertainty about future prices is NOT a reason to transfer.
- Off-topic requests (stocks, real estate, gold, weather): politely decline in one sentence without creating a ticket.
"""

CREATE_TICKET_TOOL = {
    "type": "client",
    "name": "create_ticket",
    "description": (
        "Transfer the caller's query to the Inocys human support team by creating a real "
        "support ticket in My Queries and Team Console. MUST be called BEFORE telling the "
        "caller their query has been transferred."
    ),
    "expects_response": True,
    "response_timeout_secs": 15,
    "parameters": {
        "type": "object",
        "properties": {
            "query_text": {
                "type": "string",
                "description": "Clear 1-2 sentence summary of the caller's issue or request.",
            },
            "reason": {
                "type": "string",
                "description": "Short reason for transferring to human support.",
            },
            "team": {
                "type": "string",
                "description": "Target support team.",
                "enum": [
                    "Trading Support",
                    "Technical/Platform",
                    "Compliance/Legal",
                    "Business/Sales",
                ],
            },
        },
        "required": ["query_text", "reason", "team"],
    },
}


def _sync_knowledge_base(client: httpx.Client, headers: dict[str, str]) -> list[dict[str, str]]:
    """Upload all non-meta markdown docs from exp/exp/policy and exp/exp/general_support."""
    list_res = client.get("https://api.elevenlabs.io/v1/convai/knowledge-base", headers=headers)
    list_res.raise_for_status()
    existing_by_name: dict[str, dict] = {}
    for doc in list_res.json().get("documents") or []:
        name = (doc.get("name") or "").strip()
        if name:
            existing_by_name[name] = doc

    attached: list[dict[str, str]] = []
    for folder in KB_DIRS:
        if not folder.exists():
            continue
        category = folder.name
        for md in sorted(folder.glob("*.md")):
            if md.name.startswith("_"):
                continue
            doc_name = f"Inocys {category.replace('_', ' ').title()} - {md.stem.replace('_', ' ').title()}"
            content = md.read_text(encoding="utf-8").strip()
            if not content:
                continue

            if doc_name in existing_by_name:
                doc_id = existing_by_name[doc_name]["id"]
                print(f"  [reuse] {doc_name} ({doc_id})")
            else:
                up = client.post(
                    "https://api.elevenlabs.io/v1/convai/knowledge-base/text",
                    headers=headers,
                    json={"name": doc_name, "text": content},
                )
                if up.status_code not in (200, 201):
                    raise SystemExit(f"KB upload failed for {md.name}: {up.status_code} {up.text[:300]}")
                doc_id = up.json()["id"]
                print(f"  [uploaded] {doc_name} ({doc_id})")

            attached.append(
                {
                    "type": "text",
                    "id": doc_id,
                    "name": doc_name,
                    "usage_mode": "auto",
                }
            )
    return attached


def main() -> None:
    s = get_settings()
    agent_id = (s.elevenlabs_agent_id or "").strip()
    api_key = (s.elevenlabs_agent_api_key or s.elevenlabs_api_key or "").strip()
    if not agent_id or not api_key:
        raise SystemExit("ELEVENLABS_AGENT_ID and ELEVENLABS_AGENT_API_KEY must be set in .env")

    url = f"https://api.elevenlabs.io/v1/convai/agents/{agent_id}"
    headers = {"xi-api-key": api_key, "Content-Type": "application/json"}

    with httpx.Client(timeout=30.0) as client:
        kb_entries = _sync_knowledge_base(client, headers)

        cur = client.get(url, headers=headers)
        cur.raise_for_status()
        data = cur.json()
        prompt_obj = data.get("conversation_config", {}).get("agent", {}).get("prompt", {})
        existing_prompt = prompt_obj.get("prompt") or ""

        if MARKER not in existing_prompt:
            new_prompt = existing_prompt.rstrip() + "\n\n" + TRANSFER_RULES.strip()
        else:
            new_prompt = existing_prompt[: existing_prompt.index(MARKER)].rstrip() + "\n\n" + TRANSFER_RULES.strip()

        existing_tools = [t for t in (prompt_obj.get("tools") or []) if t.get("name") != "create_ticket"]
        existing_tools.append(CREATE_TICKET_TOOL)

        rag_cfg = dict(prompt_obj.get("rag") or {})
        rag_cfg["enabled"] = True

        patch_body = {
            "conversation_config": {
                "agent": {
                    "prompt": {
                        "prompt": new_prompt,
                        "tools": existing_tools,
                        "knowledge_base": kb_entries,
                        "rag": rag_cfg,
                    }
                }
            }
        }
        res = client.patch(url, headers=headers, json=patch_body)
        print("PATCH status:", res.status_code)
        if res.status_code != 200:
            raise SystemExit(f"ElevenLabs PATCH failed: {res.text[:400]}")

        out_p = res.json().get("conversation_config", {}).get("agent", {}).get("prompt", {})
        print(
            "Updated agent:",
            res.json().get("name"),
            "| prompt_len:",
            len(out_p.get("prompt") or ""),
            "| tools:",
            [t.get("name") for t in (out_p.get("tools") or [])],
            "| kb_docs:",
            len(out_p.get("knowledge_base") or []),
            "| rag_enabled:",
            (out_p.get("rag") or {}).get("enabled"),
        )


if __name__ == "__main__":
    main()
