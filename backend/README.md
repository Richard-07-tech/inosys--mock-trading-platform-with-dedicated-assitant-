# Inocys Backend (`backend/`)

FastAPI backend powering authentication, semantic RAG, multilingual voice & chat AI, live ElevenLabs agent handoffs, market data feeds, ticketing, and external query forwarding.

---

## Running Locally

From the repository root:
```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Or from inside `backend/`:
```powershell
..\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```
Settings automatically load `.env` from either `backend/.env` or the repository root `../.env`.

---

## Core API Endpoints

### Authentication (`/api/auth`)
- `POST /api/auth/register` — Create user, set `HttpOnly` cookies, and return `access_token` + `refresh_token`
- `POST /api/auth/login` — Authenticate, set `HttpOnly` cookies, and return token pair
- `POST /api/auth/token` — Bearer-only login for API/mobile clients (sets no cookies)
- `POST /api/auth/refresh` — Rotate refresh token (cookie, JSON body, or Bearer); detects token reuse and revokes all sessions
- `POST /api/auth/logout` — Increments `User.token_version`, revokes all refresh tokens, and clears cookies
- `POST /api/auth/change-password` — Verifies current password, revokes prior sessions, and returns a fresh token pair
- `GET /api/auth/me` — Current authenticated user profile

### Assistant & Voice (`/v1`, `/api`)
- `GET /v1/architecture/health` — Active STT/TTS/LLM/RAG backend status
- `POST /v1/assistant/respond` — Streaming/non-streaming grounded AI response
- `WS /v1/voice/ws` — Full-duplex multilingual voice WebSocket
- `POST /v1/elevenlabs-agent/signed-url` — Short-lived signed URL for ElevenLabs live voice agent
- `POST /v1/elevenlabs-agent/create-ticket` — Mid-call ticket escalation webhook for the voice agent
- `POST /api/chat`, `POST /api/tts`, `WS /ws/live` — Legacy assistant/TTS/live STT endpoints

### Tickets & External Forwarding
- `GET /api/tickets/mine`, `POST /api/tickets`, `DELETE /api/tickets/{id}` — User ticket management
- `GET /api/admin/tickets`, `PATCH /api/admin/tickets/{id}`, `DELETE /api/admin/tickets/{id}` — Tech team console (`role == "tech"`)
- `POST /api/external-queries/forward` — Forward structured customer + query payload to configured external API(s)
- `GET /api/external-queries/status` — Admin-only external forwarder status

---

## Syncing the ElevenLabs Voice Agent Knowledge Base

Upload all Inocys policy and general support docs + `create_ticket` tool + multilingual transfer rules to your ElevenLabs agent:
```powershell
cd backend
..\.venv\Scripts\python.exe scripts/sync_elevenlabs_agent.py
```

---

## Running Tests

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest tests/test_jwt_auth.py tests/test_external_query_forwarder.py tests/test_architecture_hybrid.py -q
```
