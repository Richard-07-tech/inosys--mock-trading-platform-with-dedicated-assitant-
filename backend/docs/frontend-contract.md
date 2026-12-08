# Frontend ↔ Backend Contract

> Written automatically before the new frontend was built. This is the source of truth for all frontend integrations.

---

## 1. Static Serving

| File | URL |
|------|-----|
| `frontend/index.html` | `GET /` |
| `frontend/queries.html` | `GET /queries` |
| `frontend/css/*`, `frontend/js/*` | `GET /static/…` (StaticFiles mount at `/static`) |

---

## 2. Auth

### Mechanism
- **httponly cookie** `access_token` holds a signed JWT (HS256). Set by the server on login; sent automatically on same-origin requests.
- **CSRF double-submit**: every mutating request must include an `X-CSRF-Token` header matching the `csrf_token` cookie value.

### Endpoints

```
POST /api/auth/register
  Body: { username: string, password: string }
  Response: { id: int, username: string, role: "user"|"tech" }
  Errors: 400 (validation), 409 (username taken)

POST /api/auth/login
  Body: { username: string, password: string }
  Response: { id: int, username: string, role: "user"|"tech" }
  Side-effect: sets access_token + csrf_token cookies
  Errors: 401 (bad credentials)

POST /api/auth/logout
  Headers: X-CSRF-Token: <csrf_token cookie value>
  Response: 200 { detail: "logged out" }
  Side-effect: clears cookies

GET /api/auth/me
  Response: { id: int, username: string, role: "user"|"tech" }
  Errors: 401 (not authenticated)
```

---

## 3. WebSocket (Live Voice)

### URL
```
ws://{host}/ws/live?language={lang}&smart_format={bool}&interim_results={bool}&assistant={bool}
```

Default params: `language=en`, `smart_format=true`, `interim_results=true`, `assistant=true`

### Audio Format (sent by client)
- **Encoding**: LinearPCM 16-bit signed, little-endian
- **Sample rate**: 16 000 Hz
- **Channels**: mono (1)
- **Chunk size**: 4096 samples per chunk (~256 ms) via AudioWorklet
- **Binary type**: `arraybuffer`

### Audio Pipeline
```
getUserMedia({ audio: true })
  → AudioContext (sampleRate: 16000)
  → AudioWorkletNode (pcm-processor.js)
  → WebSocket.send(ArrayBuffer)
```

> The AudioWorklet script is served from `/static/js/pcm-processor.js` (or inline blob URL).

### Messages Sent by Server (all JSON)

| `type` | Fields | Description |
|--------|--------|-------------|
| `interim` | `transcript: string`, `confidence: float` | Live partial transcript while speaking |
| `final` | `transcript: string`, `confidence: float`, `words: Word[]` | Committed transcript for one utterance |
| `utterance_end` | — | End of speech detected |
| `llm_start` | — | LLM began generating |
| `llm_delta` | `delta: string` | One streamed token from LLM |
| `llm_end` | `escalated: bool`, `ticket_id: int\|null`, `provider: string` | LLM done; `escalated=true` → show ticket card |
| `llm_cancelled` | — | LLM stream interrupted (user spoke again) |
| `llm_error` | `message: string` | LLM or escalation error |
| `error` | `message: string` | WebSocket-level error |

### Client Behaviour
- Send binary PCM chunks while `MediaRecorder` / AudioWorklet is active
- On new speech detected (`interim` message): cancel any in-flight LLM render, discard old interim text
- On `llm_end` with `escalated=true`: render an inline ticket card in chat with `ticket_id`
- On `llm_cancelled`: stop streaming animation, do not append `[cancelled]` text

---

## 4. HTTP Chat (non-streaming fallback)

```
POST /api/chat
  Headers: X-CSRF-Token: <value>
  Body: { text: string }
  Response: { reply: string, escalated: bool, ticket_id: int|null, provider: string }
```

---

## 5. Transcription (Batch)

```
POST /api/transcribe
  Content-Type: multipart/form-data
  Fields:
    file: audio file (wav/mp3/ogg/flac/webm)
    language: string (default "en")
    smart_format: bool (default true)
    punctuate: bool (default true)
    diarize: bool (default false)
  Response: {
    job_id: string,
    transcript: string,
    words: Word[],
    confidence: float,
    language: string,
    duration: float
  }

GET /api/export/{job_id}?fmt=txt|srt|json
  Response: file download (Content-Disposition: attachment)
```

---

## 6. Tickets

### User Endpoints
```
GET /api/tickets/mine
  Response: { unread_count: int, tickets: Ticket[] }

GET /api/tickets/{id}
  Response: Ticket (marks user_seen=true)

POST /api/tickets
  Headers: X-CSRF-Token: <value>
  Body: { query_text: string, reason?: string }
  Response: Ticket
```

### Admin / Tech Endpoints (role=tech required)
```
GET /api/admin/tickets?status=open|in_progress|answered
  Response: Ticket[]

PATCH /api/admin/tickets/{id}
  Headers: X-CSRF-Token: <value>
  Body: { answer_text?: string, status?: "open"|"in_progress"|"answered" }
  Response: Ticket

GET /api/admin/tickets/{id}/history
  Response: AnswerHistory[]
```

### Ticket Object
```typescript
interface Ticket {
  id: number;
  user_id: number;
  query_text: string;         // PII-redacted
  reason: string;
  status: "open" | "in_progress" | "answered";
  answer_text: string | null;
  answered_by: string | null;
  created_at: string;         // ISO 8601
  answered_at: string | null;
  user_seen: boolean;
}
```

---

## 7. Word Object
```typescript
interface Word {
  word: string;
  start: float;
  end: float;
  confidence: float;
  speaker?: int;
}
```

---

## 8. Ticket Team Routing (frontend classifier only)
The backend assigns a `reason` string; the frontend maps it to a display team:

| Team | Trigger Keywords |
|------|-----------------|
| Technical/Platform | bug, error, login, api, crash, 404, down, broken |
| Trading Support | order, deposit, withdraw, trade, position, balance, fill |
| Business/Sales | pricing, plan, partner, onboard, enterprise, contract |
| Compliance/Legal | kyc, verify, regulation, legal, compliance, security, suspicious |

---

## 9. CSRF Helper (JavaScript)
```js
function getCsrf() {
  return document.cookie.split('; ')
    .find(r => r.startsWith('csrf_token='))
    ?.split('=')[1] ?? '';
}
async function apiFetch(url, opts = {}) {
  return fetch(url, {
    credentials: 'same-origin',
    headers: { 'X-CSRF-Token': getCsrf(), 'Content-Type': 'application/json', ...opts.headers },
    ...opts,
  });
}
```
