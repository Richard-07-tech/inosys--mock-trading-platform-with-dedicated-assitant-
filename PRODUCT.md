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
1. **Screen 1 — Trading Terminal & Embedded Voice Assistant (`/`)**:
   - **Top bar:** VAULT nav (`Terminal`, `My Queries`, `Team Console` for `tech`), `Ask VAULT` docked assistant toggle, user menu & sign out, plus dismissible KYC info banner.
   - **3-column terminal:** Left (searchable INR/USDT pair list with favorites + live Order Book with depth bars & grouping), Center (TradingView Lightweight Charts v5 candlestick/line chart, volume, MA 7/25/99, EMA, RSI sub-pane, 24h High/Low lines, crosshair OHLC), Right (Simulation-only Spot Order panel with Limit/Market/Stop-Limit, slider, fee/receive calc + Market Trades feed).
   - **Bottom:** Scrolling top-pairs ticker (pauses on hover, static under `prefers-reduced-motion`) + *"Simulated data · Demo only. Not financial advice."*
   - **Docked Voice Assistant (`Ask VAULT`):** Collapsible right panel (drawer on tablet, bottom sheet on mobile) with live mic STT, streaming LLM replies, auto-speak TTS, escalation ticket cards, and terminal context (`pair`, `timeframe`, `indicators`).
2. **Screen 2 — Queries Dashboard (`/queries`)**:
   - Summary stat cards, search + status + team filters, newest-first sortable table, unread/updated answer highlighting.
3. **Screen 3 — Team Console (`/team`)**:
   - Tech-only queue overview, inbox filters, ticket detail, answer editor, and audit history.
