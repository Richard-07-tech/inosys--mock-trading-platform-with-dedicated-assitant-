# Product Context: VAULT — Institutional Crypto Trading Voice Assistant

## Purpose & Problem Solved
A formal, institutional-grade voice assistant prototype for a crypto trading desk, integrating Deepgram Nova-3 speech-to-text (live microphone stream via 16kHz PCM AudioWorklet) with a low-latency LLM (Groq / fallbacks) and TradingView Lightweight Charts market visualization. It provides real-time interim and final transcriptions, spoken-friendly assistant answers with optional browser TTS playback, and automatic ticket escalation with team routing when queries require human or account-specific action.

## Users & Personas
1. **Institutional Trader / Client:** Speaks into the mic or types queries while monitoring simulated BTC/USDT, ETH/USDT, and SOL/USDT markets; listens to answers via TTS; reviews escalated tickets in **Queries** (`/queries`) with status badges (`Open`, `In Progress`, `Answered`) and unread indicators.
2. **Support & Operations Team (`tech` role):** Views all escalated tickets in **Queries**, filters by team (`Technical / Platform`, `Trading Support`, `Business / Sales`, `Compliance / Legal`), status, or keyword, and posts answers via the slide-over detail drawer.

## Surface Mode & Nature
- **Surface Mode:** `Operate` (Institutional trading terminal, functional two-screen workspace).
- **Primary Goal:** Clarity, scanability, tabular numeric precision, zero visual noise, and trustworthy restraint.
- **Tone:** Formal, calm, analytical, institutional (never flashy or meme-crypto).

## Key Workflows
1. **Screen 1 — Assistant (`/`)**:
   - Left panel: Live voice mic button (idle, listening, processing), interim/final transcript rendering, streaming LLM response, inline "Speak" TTS button, and inline escalated ticket cards.
   - Right panel: Simulated market chart (TradingView Lightweight Charts) with pair selector (`BTC/USDT`, `ETH/USDT`, `SOL/USDT`), timeframe tabs (`1H`, `1D`, `1W`, `1M`), Candlestick/Line toggle, Volume bars, and 24h OHLC stats strip.
   - Footer disclaimer: *"Demo only. Not financial advice."*
2. **Screen 2 — Queries Dashboard (`/queries`)**:
   - Summary stat cards, search + status + team filters, newest-first sortable table, unread answer highlighting, and slide-over detail drawer with admin answer/status controls.
