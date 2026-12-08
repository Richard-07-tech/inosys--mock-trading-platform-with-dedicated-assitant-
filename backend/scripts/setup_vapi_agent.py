"""Create or update the Inocys Phone Voice Agent on Vapi and optionally upload KB docs.

Usage:
    # Preview the generated Vapi assistant JSON (no API call):
    python scripts/setup_vapi_agent.py --dry-run

    # Provision the assistant on Vapi (requires VAPI_API_KEY in .env):
    python scripts/setup_vapi_agent.py --webhook-url https://<your-tunnel>/v1/vapi/webhook --upload-kb
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_app_behavior, get_settings
from app.dialog.prompts import render_system_prompt

VAPI_API_BASE = "https://api.vapi.ai"


def collect_kb_files() -> list[Path]:
    behavior = get_app_behavior()
    files: list[Path] = []
    for rel in behavior.rag.corpus_paths:
        p = (ROOT / rel).resolve()
        if p.is_dir():
            files.extend(sorted(p.rglob("*.md")))
        elif p.is_file():
            files.append(p)
    return files


def build_assistant_payload(
    *,
    webhook_url: str = "",
    webhook_secret: str = "",
    kb_file_ids: list[str] | None = None,
) -> dict:
    behavior = get_app_behavior()
    sys_prompt = render_system_prompt("en-IN", context_block="").replace("\n\nCONTEXT:\n(empty)", "").strip()

    tools: list[dict] = []
    if webhook_url:
        server_obj: dict = {"url": webhook_url}
        if webhook_secret:
            server_obj["secret"] = webhook_secret
        tools.extend([
            {
                "type": "function",
                "function": {
                    "name": "create_ticket",
                    "description": (
                        "Create a human support ticket for missing funds, stuck withdrawals/deposits, "
                        "KYC issues, login/app bugs, security/fraud, enterprise inquiries, or any "
                        "Inocys question not answered by the knowledge base."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query_text": {"type": "string", "description": "Summary of the caller's issue"},
                            "reason": {"type": "string", "description": "Escalation reason"},
                            "team": {
                                "type": "string",
                                "enum": [
                                    "Trading Support",
                                    "Technical/Platform",
                                    "Compliance/Legal",
                                    "Business/Sales",
                                ],
                            },
                        },
                        "required": ["query_text", "reason"],
                    },
                },
                "server": server_obj,
            },
            {
                "type": "function",
                "function": {
                    "name": "knowledge_query",
                    "description": "Search Inocys policies, fees, KYC, deposits, withdrawals, and support docs.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "The caller's factual Inocys question"},
                        },
                        "required": ["query"],
                    },
                },
                "server": server_obj,
            },
        ])

    model_cfg: dict = {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "temperature": 0.4,
        "messages": [{"role": "system", "content": sys_prompt}],
    }
    if tools:
        model_cfg["tools"] = tools
    if kb_file_ids:
        model_cfg["knowledgeBase"] = {
            "provider": "canonical",
            "fileIds": kb_file_ids,
        }

    payload: dict = {
        "name": "Inocys Phone Support Assistant",
        "firstMessage": "Hi, thank you for calling Inocys Support. I'm your AI assistant — how can I help you today?",
        "transcriber": {
            "provider": "deepgram",
            "model": "nova-3",
            "language": "multi",
        },
        "model": model_cfg,
        "voice": {
            "provider": "11labs",
            "model": behavior.elevenlabs.model_id,
            "voiceId": behavior.elevenlabs.voice_id,
        },
        "silenceTimeoutSeconds": 30,
        "maxDurationSeconds": 600,
    }
    if webhook_url:
        payload["serverUrl"] = webhook_url
        if webhook_secret:
            payload["serverUrlSecret"] = webhook_secret
    return payload


def upload_kb_files(api_key: str, files: list[Path]) -> list[str]:
    file_ids: list[str] = []
    headers = {"Authorization": f"Bearer {api_key}"}
    with httpx.Client(timeout=30.0) as client:
        for fpath in files:
            with fpath.open("rb") as fh:
                resp = client.post(
                    f"{VAPI_API_BASE}/file",
                    headers=headers,
                    files={"file": (fpath.name, fh, "text/markdown")},
                )
            resp.raise_for_status()
            fid = resp.json().get("id")
            if fid:
                file_ids.append(fid)
                print(f"Uploaded KB file: {fpath.name} -> {fid}")
    return file_ids


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision the Inocys Voice Agent on Vapi.")
    parser.add_argument("--webhook-url", default="", help="Public HTTPS URL to /v1/vapi/webhook")
    parser.add_argument("--upload-kb", action="store_true", help="Upload Inocys markdown docs to Vapi Files")
    parser.add_argument("--dry-run", action="store_true", help="Print assistant JSON without calling Vapi")
    args = parser.parse_args()

    settings = get_settings()
    kb_files = collect_kb_files()

    if args.dry_run:
        payload = build_assistant_payload(
            webhook_url=args.webhook_url or "https://YOUR_TUNNEL_HOST/v1/vapi/webhook",
            webhook_secret="<from VAPI_WEBHOOK_SECRET>" if settings.vapi_webhook_secret else "",
        )
        print(f"# Discovered {len(kb_files)} Inocys KB markdown files")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

    api_key = (settings.vapi_api_key or "").strip()
    if not api_key:
        raise SystemExit("ERROR: Set VAPI_API_KEY in .env before running without --dry-run.")

    kb_ids = upload_kb_files(api_key, kb_files) if args.upload_kb else []
    payload = build_assistant_payload(
        webhook_url=args.webhook_url,
        webhook_secret=(settings.vapi_webhook_secret or "").strip(),
        kb_file_ids=kb_ids or None,
    )

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    existing_id = (settings.vapi_assistant_id or "").strip()
    with httpx.Client(timeout=30.0) as client:
        if existing_id:
            resp = client.patch(f"{VAPI_API_BASE}/assistant/{existing_id}", headers=headers, json=payload)
        else:
            resp = client.post(f"{VAPI_API_BASE}/assistant", headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        print(f"Vapi assistant ready! id={data.get('id')} name={data.get('name')}")


if __name__ == "__main__":
    main()
