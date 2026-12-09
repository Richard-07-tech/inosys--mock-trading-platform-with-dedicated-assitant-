# Inocys AI Trading Terminal & Voice Assistant

A full-stack demo cryptocurrency trading terminal and multilingual AI support platform featuring real-time market feeds, semantic RAG over Inocys policies, live ElevenLabs conversational voice calls, JWT authentication with rotating refresh tokens, human escalation ticketing, and a pluggable external query forwarding framework.

---

## Repository Structure

The repository is cleanly separated into **`backend/`** and **`frontend/`**:

```text
.
├── backend/                     # FastAPI backend, AI assistant, RAG, auth, tests
│   ├── app/
│   │   ├── api/                 # REST & WebSocket routers (auth, tickets, market, external queries, v1)
│   │   ├── core/                # Session store, language detection, escalation classifier
│   │   ├── db/                  # Async SQLAlchemy models (User, RefreshToken, Ticket, Feedback)
│   │   ├── dialog/              # DialogEngine, ActionRegistry, tool-calling loop
│   │   ├── integrations/        # Pluggable External Query Forwarding Framework (HTTP + HMAC + retries)
│   │   ├── llm/                 # Groq / Sarvam / Cerebras / Ollama LLM providers + fallback chain
│   │   ├── providers/           # Sarvam STT/TTS, Deepgram STT/TTS, ElevenLabs TTS, E5 embeddings
│   │   ├── rag/                 # Markdown chunker, E5 DenseInMemoryRetriever, Qdrant & TF-IDF fallback
│   │   ├── services/            # Auth (JWT rotation/revocation), tickets, voice pipeline, market data
│   │   └── utils/               # Security, PII redaction, rate limiting, logging
│   ├── assistant_module/        # Reusable, embeddable FastAPI assistant package (`mount_assistant`)
│   ├── tts_module/              # Modular TTS router (ElevenLabs Flash v2.5 + Sarvam fallback)
│   ├── config/app.yaml          # Non-secret provider, RAG, and language behavior config
│   ├── docs/assistant/          # Built-in app knowledge and demo policies
│   ├── scripts/                 # ElevenLabs agent & Knowledge Base sync script
│   ├── tests/                   # Pytest unit & integration test suite
│   ├── main.py                  # FastAPI entrypoint (mounts backend APIs + serves ../frontend)
│   ├── requirements.txt         # Python dependencies
│   └── README.md                # Backend-specific setup & API reference
│
├── frontend/                    # Vanilla HTML/CSS/JS UI (no bundler required)
│   ├── index.html               # Inocys Demo Trading Terminal + Floating AI Assistant
│   ├── queries.html             # User "My Queries" ticket tracker
│   ├── team.html                # Tech Team support console
│   ├── css/                     # Design system, terminal, and floating assistant styles
│   ├── js/                      # API client (silent JWT refresh), charts, voice orb, ElevenLabs client
│   ├── assistant/               # Standalone embeddable assistant widget
│   └── README.md                # Frontend structure & embed guide
│
├── .env.example                 # Environment variable template (copy to .env — never commit .env)
├── .gitignore                   # Ignores secrets, venvs, SQLite DBs, logs, caches
├── Dockerfile                   # Multi-folder container image
├── docker-compose.yml           # App + optional Redis + optional Qdrant
├── DESIGN.md                    # UI & visual architecture notes
└── PRODUCT.md                   # Product specification
```

---

## Key Capabilities

| Area | Highlights |
|------|------------|
| **AI Chat & Semantic RAG** | `intfloat/multilingual-e5-small` dense embeddings (with Qdrant / TF-IDF fallbacks) over Inocys policies and support docs; Groq → Sarvam fallback LLM chain |
| **Multilingual Voice (6 Languages)** | English, Hindi, Tamil, Telugu, Kannada, Malayalam + Hinglish/Tanglish; Sarvam STT → Deepgram fallback; ElevenLabs Flash v2.5 + Sarvam TTS |
| **Live Voice Agent (`Ina`)** | Direct ElevenLabs Conversational AI WebSocket calls with audio-reactive `VoiceOrb`, 13 uploaded Inocys policy/support KB docs (`rag_enabled: true`), and live mid-call `create_ticket` escalation |
| **Backend JWT Auth** | Short-lived access JWT (`15m`), rotating SHA-256-hashed refresh tokens (`7d`) with reuse detection, `POST /api/auth/token` Bearer login, `HttpOnly` cookies + CSRF, and real server-side revocation via `token_version` on logout & password change |
| **Ticketing & Escalation** | Automatic team routing (`Trading Support`, `Technical/Platform`, `Compliance/Legal`, `Business/Sales`), user withdrawal/deletion, admin console with audit history |
| **External Query Framework** | Backend-only pluggable adapter & dispatcher (`POST /api/external-queries/forward`) with Bearer/API-key auth, HMAC-SHA256 signing, idempotency keys, custom payload mappers, and exponential backoff retries |
| **Reusable Component** | `backend/assistant_module/` + `frontend/assistant/` can be mounted into any FastAPI host app |

---

## Quick Start

### 1. Prerequisites
- Python 3.11+
- API keys in `.env` (see `.env.example`): Deepgram, Groq, Sarvam AI, ElevenLabs (optional for live voice agent)

### 2. Create Virtual Environment & Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r backend/requirements.txt
```

### 3. Configure Environment
```powershell
copy .env.example .env
# Fill in your API keys and a strong random JWT_SECRET_KEY in .env
```

### 4. Run the Application
```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
```
Open **http://127.0.0.1:8000** in your browser.

### 5. Run Tests
```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest -q
```

### 6. Database Migrations (Alembic)
Schema changes are managed with **Alembic** (`backend/alembic/`). Run all commands from `backend/`:
```powershell
cd backend

# Apply all pending migrations (or stamp a pre-Alembic DB at 0001_initial_schema first)
..\.venv\Scripts\python.exe -m app.db.migrate

# Standard Alembic CLI commands
..\.venv\Scripts\alembic.exe upgrade head          # upgrade to latest revision
..\.venv\Scripts\alembic.exe downgrade -1          # roll back one revision
..\.venv\Scripts\alembic.exe revision --autogenerate -m "describe change"  # create a new migration
..\.venv\Scripts\alembic.exe stamp 0001_initial_schema                     # stamp an existing DB without running DDL
..\.venv\Scripts\alembic.exe check                 # verify models and migrations are in sync
```
In Docker (`docker-entrypoint.sh`), `python -m app.db.migrate` runs **once** before Uvicorn starts and exports `SKIP_STARTUP_MIGRATIONS=true` so multi-worker startups never race on DDL.

### 7. Docker (Optional, with Redis + Qdrant)
```bash
docker compose up -d --build
```

---

## Security Notes Before Pushing to GitHub
- Never commit `.env`, `*.db`, or `*.log` — all are excluded by `.gitignore`.
- Always set a strong 32+ character `JWT_SECRET_KEY` in production and set `APP_ENV=production` (which enforces HTTPS `Secure` cookies and disables `/docs`, `/redoc`, `/openapi.json`). For local HTTP development, set `COOKIE_SECURE=false` in `.env`.
- If running behind a reverse proxy, set `TRUSTED_PROXIES` (comma-separated IPs/CIDRs) so rate limiting resolves `X-Forwarded-For` safely.
- Minimum user password length is `10` characters.
- Set `CORS_ALLOWED_ORIGINS` to your deployed frontend origin(s) in production (comma-separated; defaults to localhost/`127.0.0.1` on `PORT` for local dev).
- `/api/transcribe` requires an authenticated user and `MAX_UPLOAD_MB` defaults to `25` MB.
- See [backend/README.md](backend/README.md) and [frontend/README.md](frontend/README.md) for component-level details.
