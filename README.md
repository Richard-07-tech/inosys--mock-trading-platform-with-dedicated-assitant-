# Deepgram STT Framework

A production-quality voice assistant framework with speech-to-text (Deepgram Nova-3), LLM responses (Groq + fallbacks), technical escalation tickets, and user authentication.

---

## Features

| Layer | What it does |
|-------|-------------|
| **Batch STT** | Upload mp3/wav/m4a/mp4/webm → full transcript, word timestamps, confidence, diarization |
| **Live STT** | Microphone → AudioWorklet → WebSocket → Deepgram live streaming → real-time interim & final text |
| **Voice Assistant** | Final transcripts → Groq LLM (streaming) → spoken-friendly answer displayed in UI |
| **LLM Fallbacks** | Groq → Cerebras → Ollama; auto-switches on 429 / timeout |
| **Escalation** | LLM decides: `{can_answer, answer, reason}`; unanswerable → ticket created, user notified |
| **Auth** | Register / login; httponly JWT cookie + CSRF double-submit; role: `user` / `tech` |
| **My Queries** | Users see their escalated tickets with status badges + tech answer; unread notification badge |
| **Tech Dashboard** | Role-gated; list / filter tickets, write / update answers, audit history |
| **Security** | PII redaction (phone, email, card), rate limiting, bcrypt passwords, no raw audio stored |

---

## Project Structure

```
speech-to-text/
├── app/
│   ├── api/
│   │   ├── auth_routes.py       # POST /api/auth/{register,login,logout}, GET /api/auth/me
│   │   ├── batch_routes.py      # POST /api/transcribe, GET /api/export/{id}
│   │   ├── live_routes.py       # WS  /ws/live
│   │   └── ticket_routes.py     # GET/POST /api/tickets/*, GET/PATCH /api/admin/tickets/*
│   │   └── tts_routes.py        # POST /api/tts, GET /api/tts/health; auth/CSRF/rate-limit wiring
│   ├── db/
│   │   ├── database.py          # Async SQLAlchemy engine + get_db()
│   │   ├── models.py            # User, Ticket, AnswerHistory ORM models
│   │   └── seed_tech.py         # CLI / env-based tech account seeder
│   ├── llm/
│   │   ├── base.py              # LLMProvider interface + error types
│   │   ├── groq_provider.py     # Groq via OpenAI-compat client
│   │   ├── cerebras_provider.py # Cerebras fallback
│   │   ├── ollama_provider.py   # Local Ollama fallback
│   │   ├── fallback.py          # FallbackLLMProvider (auto-switch)
│   │   └── factory.py           # build_llm_provider() from config
│   ├── providers/
│   │   └── deepgram_provider.py # Deepgram batch + live wrappers
│   ├── services/
│   │   ├── assistant_service.py # ConversationSession (history, PII, cancellation)
│   │   ├── auth_service.py      # bcrypt, JWT, CSRF, RBAC deps
│   │   ├── batch_service.py     # Transcription + SRT/JSON export
│   │   ├── escalation_service.py# Structured LLM decision + ticket creation
│   │   ├── live_service.py      # WebSocket ↔ Deepgram live session
│   │   └── ticket_service.py    # Ticket CRUD, rate limit, webhook alert
│   ├── utils/
│   │   ├── security.py          # PII redaction, sliding-window rate limiter
│   │   ├── logger.py            # Structured logging
│   │   └── formatters.py        # SRT / plain-text export formatters
│   └── config.py                # Pydantic Settings (all env vars)
├── tts_module/                  # Vendored backend package for this repo/Docker build context
├── frontend/
│   └── index.html               # Plain HTML/JS UI (no bundler)
├── tests/
│   ├── test_escalation.py       # 19 tests: auth, tickets, escalation logic
│   ├── test_llm.py              # LLM module, fallbacks, PII, session tests
│   ├── test_batch_endpoint.py
│   └── test_formatters.py
├── .env.example
├── .gitignore
├── requirements.txt
└── main.py
```

---

## Quick Start

### 1. Prerequisites

- Python 3.11+
- FFmpeg (optional, for audio conversion)
- Deepgram account → [console.deepgram.com](https://console.deepgram.com)
- Groq account → [console.groq.com](https://console.groq.com)

### 2. Install dependencies

```powershell
cd "speech-to-text"
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure environment

```powershell
copy .env.example .env
# Edit .env with your keys
```

Minimum required `.env` entries:

```env
DEEPGRAM_API_KEY=your_deepgram_key_here
GROQ_API_KEY=your_groq_key_here
JWT_SECRET_KEY=change_me_to_a_random_64char_string
```

### 4. Start the server

```powershell
.venv\Scripts\uvicorn main:app --port 8000 --reload
```

Open **http://localhost:8000** in your browser.

### 5. Create a tech account

Option A — environment variables (auto-seeded on startup):
```env
TECH_SEED_USERNAME=techuser
TECH_SEED_PASSWORD=SecurePass123!
```

Option B — CLI:
```powershell
.venv\Scripts\python -m app.db.seed_tech --username techuser --password "SecurePass123!"
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DEEPGRAM_API_KEY` | *(required)* | Deepgram API key |
| `GROQ_API_KEY` | *(required)* | Groq API key |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | Groq model name |
| `STT_MODEL` | `nova-3` | Deepgram STT model |
| `TTS_MODEL` | `aura-2-thalia-en` | Deepgram Aura-2 TTS voice |
| `TTS_MAX_CHARS` | `5000` | Maximum characters accepted for speech |
| `TTS_CHUNK_CHARS` | `1200` | Maximum sentence chunk sent to Deepgram |
| `TTS_TIMEOUT_SECONDS` | `30` | Maximum time allowed for TTS synthesis |
| `TTS_RATE_LIMIT_RPM` | `10` | Per-user TTS synthesis requests per minute |
| `DATABASE_URL` | `sqlite+aiosqlite:///./stt_tickets.db` | Async SQLAlchemy URL |
| `JWT_SECRET_KEY` | *(required)* | HS256 signing key (min 32 chars) |
| `JWT_EXPIRE_MINUTES` | `1440` | Token lifetime (24h) |
| `TICKET_RATE_LIMIT_RPM` | `10` | Max ticket creation per user per minute |
| `TECH_SEED_USERNAME` | *(empty)* | Auto-seed tech account username |
| `TECH_SEED_PASSWORD` | *(empty)* | Auto-seed tech account password |
| `TECH_WEBHOOK_URL` | *(empty)* | Slack/Discord webhook for new tickets |
| `CEREBRAS_API_KEY` | *(empty)* | Cerebras fallback key |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama local URL |
| `HOST` | `0.0.0.0` | Uvicorn bind host |
| `PORT` | `8000` | Uvicorn bind port |
| `LOG_LEVEL` | `INFO` | Logging level |

> **Note on Groq model:** Available models depend on your account tier.  
> List yours: `.venv\Scripts\python -c "from openai import OpenAI; c=OpenAI(base_url='https://api.groq.com/openai/v1',api_key='YOUR_KEY'); [print(m.id) for m in c.models.list().data]"`

---

## API Reference

### Auth

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| `POST` | `/api/auth/register` | — | Register; sets JWT + CSRF cookies |
| `POST` | `/api/auth/login` | — | Login; sets JWT + CSRF cookies |
| `POST` | `/api/auth/logout` | CSRF | Clear cookies |
| `GET`  | `/api/auth/me` | Cookie | Returns `{id, username, role}` |

### Transcription

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| `POST` | `/api/transcribe` | Optional | Upload file, returns transcript + word timestamps |
| `GET`  | `/api/export/{job_id}?fmt=txt|srt|json` | — | Export previous transcription |
| `POST` | `/api/chat` | Optional | Send text, get LLM reply (escalates if needed) |
| `WS`   | `/ws/live` | Optional | Live mic → Deepgram → LLM streaming |

### Text-to-speech

| Method | Endpoint | Auth / CSRF | Description |
|--------|----------|-------------|-------------|
| `POST` | `/api/tts` | Logged-in `user` or `tech`, CSRF, global IP limit, and per-user TTS limit | Aura-2 WAV audio from assistant reply text |
| `GET` | `/api/tts/health` | Public | TTS route health |

The Speak control sends only the assistant reply through the existing same-origin
API client. It plays Deepgram audio when available and falls back to browser
speech with an inline notice. Pressing the microphone stops active speech.
TTS uses `mip_opt_out=true`; Deepgram's current pricing and account plan may
change its effective price. Check [Deepgram pricing](https://deepgram.com/pricing)
and account usage before enabling it broadly. The API key remains backend-only;
text and generated audio are not logged or persisted by the TTS module.

### Tickets (Users)

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| `GET`  | `/api/tickets/mine` | Cookie | List own tickets; returns `{unread_count, tickets}` |
| `GET`  | `/api/tickets/{id}` | Cookie | Get one ticket; marks `user_seen=true` |
| `POST` | `/api/tickets` | Cookie+CSRF | Manually create ticket |

### Admin (Tech Role Only)

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| `GET`  | `/api/admin/tickets?status=open` | tech+Cookie | List all tickets with optional status filter |
| `PATCH`| `/api/admin/tickets/{id}` | tech+CSRF | Update answer & status |
| `GET`  | `/api/admin/tickets/{id}/history` | tech+Cookie | Audit history for a ticket |

---

## Escalation Flow

```
User speaks → Deepgram final transcript
     ↓
LLM (Groq/fallback) asked: {"can_answer": bool, "answer": str, "reason": str}
     ↓
 ┌───┴───────────────────────────────────────┐
 │ can_answer = true                         │ can_answer = false OR all providers fail
 │                                           │
 └→ Stream answer back to user ◄─────────── └→ Create ticket (PII-redacted query)
                                                Send spoken notice with ticket ID
                                                Tech sees ticket in dashboard
                                                Tech writes answer
                                                user_seen reset → user sees "NEW" badge
                                                User clicks → user_seen = true
```

---

## Running Tests

```powershell
# All tests
.venv\Scripts\pytest tests/ -v

# Only escalation / auth / ticket tests
.venv\Scripts\pytest tests/test_escalation.py -v

# Only LLM module tests
.venv\Scripts\pytest tests/test_llm.py -v
```

Expected output: **all tests pass** (19 escalation tests, existing LLM tests).

---

## Security Notes

- API keys are **never** sent to the browser or logged
- Deepgram requests include `mip_opt_out=true` (no model training on your audio)
- Raw audio is **never** stored; only PII-redacted text
- JWT is httponly cookie; CSRF uses double-submit pattern
- Passwords are bcrypt-hashed (never stored plaintext)
- PII (phone, email, card numbers) is redacted before sending to LLM or storing
- Rate limiting: 60 req/min (global) + per-user ticket creation limit

---

## Frontend Tabs

| Tab | Visible when | Description |
|-----|-------------|-------------|
| 📁 Batch | Always | Upload audio files for transcription |
| 🔴 Live | Always | Real-time mic transcription + voice assistant |
| 🔐 Account | Always | Register / login; shows account info when logged in |
| 🎫 My Queries | Logged in | Escalated tickets with status + unread badge |
| 🛠 Tech Dashboard | `role=tech` | List, answer, update tickets + audit history |
