# Inocys Frontend (`frontend/`)

Zero-bundler HTML, CSS, and ES Module frontend served automatically by `backend/main.py` at `/`, `/queries`, `/team`, and `/static/*`.

---

## Pages

| Route | File | Purpose |
|-------|------|---------|
| `/` | `index.html` | Inocys Demo Trading Terminal + Floating AI Assistant & Voice Agent Orb |
| `/queries` | `queries.html` | Authenticated user's "My Queries" support ticket inbox |
| `/team` | `team.html` | Role-gated (`tech`) Support Team Console |

---

## Directory Structure

```text
frontend/
├── index.html
├── queries.html
├── team.html
├── assistant/
│   └── assistant-widget.js      # Embeddable floating assistant widget for external host apps
├── css/
│   ├── design-system.css        # Obsidian & Brass theme tokens and shared components
│   ├── terminal.css             # Trading terminal layout, order book, chart, order panel
│   └── floating-assistant.css   # Bottom-right chat drawer, voice agent tab, and orb styles
└── js/
    ├── api-client.js            # Fetch wrapper with CSRF + single-flight silent JWT refresh on 401
    ├── index-app.js             # Terminal bootstrap & auth flow
    ├── market-data.js           # Live Binance/CoinGecko feeds + simulated fallback
    ├── terminal-chart.js        # Lightweight Charts candlestick & indicator controller
    ├── floating-assistant.js    # Floating chat UI, language picker, message & send motion
    ├── elevenlabs-call-client.js# Zero-CDN ElevenLabs WebSocket + Web Audio live call client
    ├── voice-orb.js             # Audio-reactive circular VoiceOrb canvas component
    ├── delete-control.js        # Animated morphing delete confirmation control
    ├── queries-app.js           # User ticket list & detail modal
    └── team-app.js / team-console.js
```

---

## Development Notes
- No Node build step is required; edits to `frontend/` are served immediately when running the FastAPI backend.
- `js/api-client.js` automatically sends `X-CSRF-Token` on cookie-authenticated requests and performs a single-flight `POST /api/auth/refresh` retry whenever a short-lived `access_token` expires (`401`).
