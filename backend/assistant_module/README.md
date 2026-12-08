# Inocys Reusable AI Assistant Component (`assistant_module`)

A self-contained, plug-and-play **Voice + Chat + Live Call Agent** component you can drop into **any FastAPI + Web project**.

## What's Included
1. **Chat & Voice (STT ↔ TTS) Pipeline** (`/v1/voice/ws`, `/v1/respond`, `/api/tts`, `/ws/live`)
   - **STT:** Sarvam `saaras:v3` primary + Deepgram `nova-3` automatic fallback
   - **LLM:** Groq (`openai/gpt-oss-120b` / `llama-3.3-70b-versatile`) primary + Sarvam `sarvam-105b` fallback
   - **TTS:** ElevenLabs Flash v2.5 (`eleven_flash_v2_5`) + Sarvam `bulbul:v3` hybrid 6-language routing (EN, HI, TA, TE, KN, ML)
   - **RAG & Memory:** Local multilingual E5 (`intfloat/multilingual-e5-small`) retrieval + isolated per-tab session memory + FAQ cache
2. **Live Voice Call Agent (Passive Background Call)** (`/v1/elevenlabs-agent/*` & `/v1/vapi/*`)
   - **ElevenLabs Conversational AI** zero-CDN WebSocket + Web Audio client (`frontend/js/elevenlabs-call-client.js`) with server-signed URLs and `create_ticket` mid-call client tool execution
   - **Vapi** optional WebRTC client + webhook support (`frontend/js/vapi-call-client.js`)
   - **Passive UX:** Auto-minimizing floating chat widget + Dynamic Call Pill (`frontend/css/floating-assistant.css`, `frontend/js/floating-assistant.js`)
3. **Safety, Guardrails & Human Escalation**
   - PII redaction, output sanitization & prompt-leak guard, AI identity rule, thumbs up/down feedback (`/v1/feedback`), and automatic human support ticket creation (`create_ticket`).

---

## API Keys & Environment Setup (No Keys Included)

Copy `.env.example` to `.env` and fill in your own keys (never commit `.env` to git):

| Variable | Required For | Notes |
| :--- | :--- | :--- |
| `JWT_SECRET_KEY` | Auth / Sessions | Random string, >= 32 characters |
| `GROQ_API_KEY` | Primary LLM | Fast streaming chat & tool calling |
| `SARVAM_API_KEY` | Primary STT + Fallback LLM/TTS | Indian languages (`saaras:v3`, `bulbul:v3`, `sarvam-105b`) |
| `DEEPGRAM_API_KEY` | Fallback STT / Legacy Live STT | `nova-3` |
| `ELEVENLABS_API_KEY` | Primary TTS (`eleven_flash_v2_5`) | Starts with `sk_` |
| `ELEVENLABS_AGENT_ID` | Live Voice Call Agent | From ElevenLabs Conversational AI (`agent_...`) |
| `ELEVENLABS_AGENT_API_KEY` | Live Voice Call Signed URLs | Server-side only; never exposed to browser |
| `VAPI_PUBLIC_KEY` / `VAPI_ASSISTANT_ID` | Optional Vapi Call Agent | Optional alternative live-call backend |

---

## Quick Start in Any FastAPI Project

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Mount in Your FastAPI App (`example_host_app.py`)
```python
from pathlib import Path
from fastapi import FastAPI
from assistant_module import AssistantConfig, mount_assistant

app = FastAPI()
mount_assistant(
    app,
    AssistantConfig(
        base_dir=Path(__file__).resolve().parent,
        brand_name="MyApp",
        corpus_paths=["docs/knowledge"],   # Your project's markdown docs
        extra_actions=[],                  # Optional custom Action tools
        include_legacy_routes=True,        # Mounts /api/tts and /ws/live too
    ),
)
```

### 3. Sync ElevenLabs Agent Transfer Rules & `create_ticket` Tool (Optional)
```bash
python scripts/sync_elevenlabs_agent.py
```

### 4. Embed Frontend Widget
Include `frontend/assistant/assistant-widget.css` + `frontend/assistant/assistant-widget.js` (or the full floating widget `frontend/css/floating-assistant.css` + `frontend/js/floating-assistant.js` + `frontend/js/elevenlabs-call-client.js`):

```html
<link rel="stylesheet" href="/static/assistant/assistant-widget.css" />
<div id="my-assistant"></div>
<script type="module">
  import { mountAssistantWidget } from '/static/assistant/assistant-widget.js';

  mountAssistantWidget(document.getElementById('my-assistant'), {
    brandName: 'MyApp Assistant',
    autoSpeak: true,
    onTicketCreated: (ticket) => console.log('Escalated:', ticket),
  });
</script>
```
