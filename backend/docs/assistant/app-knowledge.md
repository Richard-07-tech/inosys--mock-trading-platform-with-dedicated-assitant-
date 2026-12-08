# Inocys App Knowledge Base
_Last updated: 2026-12-01 · Reflects code as of this date_

> **Important**: Market prices, candles, order book depth, and recent trades in Inocys come from **Binance's public market-data feed** (via Inocys's backend relay, with INR pairs converted from live USDT using CoinGecko/Frankfurter FX rates — approximate, and prices may be delayed or inaccurate). If the live feed is unavailable, the terminal falls back to simulated data and shows "Simulated (feed unavailable)". **All orders, balances, and trade execution are 100% simulated (demo only).** No real funds or exchange accounts are used.

---

## 1. Overview

Inocys is a **demo crypto trading terminal** with an integrated voice assistant. It displays real public market data for practice, education, and exploration — while keeping all orders, balances, and execution simulated.

**Who uses what:**
- **Regular users**: Terminal (chart, order book, order panel), Voice Assistant, My Queries, notifications
- **Tech/team users only**: Team Console (admin ticket management) — not accessible to regular users

---

## 2. The Trading Terminal

### Pair List (left column)
- Lists all tradeable pairs filtered by quote currency: **INR**, **USDT**, or **FAV** (starred favourites)
- Use the search bar to filter by symbol (e.g. type "BTC")
- Click the ★ / ☆ button on any pair to add/remove it from favourites (saved in browser storage)
- Click any pair row to switch the chart and order panel to that pair
- Columns are sortable: click **Pair**, **Price**, or **Change** headers
- Price changes are shown in green (up) or red (down)

**How to switch pairs**: Click a pair in the left-column list, or click any item in the bottom ticker strip.

**Supported pairs (20 liquid assets in USDT and converted INR)**: BTC, ETH, SOL, BNB, XRP, DOGE, ADA, TRX, AVAX, LINK, DOT, LTC, NEAR, UNI, AAVE, SHIB, USDC, BCH, XLM, ATOM.

### Chart (centre column)
- Displays **candlestick** or **line** charts from **live Binance OHLCV candles** (or simulated fallback if the feed is unavailable; INR pairs are converted from USDT)
- **Timeframes**: 1m, 5m, 15m, 1h (default), 4h, 1D, 1W
- Switch chart type using the Candles / Line buttons at the top of the chart area
- **Indicators** (click "fx Indicators" button): MA (7/25/99), EMA (20), RSI (14) sub-pane, and Volume bars
- **Crosshair**: hover over the chart to see OHLC values and MA readings in the legend strip
- **Log scale / Auto scale**: toggle with the buttons at top-right
- **Fullscreen**: click the expand icon

**How to toggle an indicator**: Click "fx Indicators" → check or uncheck MA, EMA, RSI, or Volume.

### Order Book (left column, below pair list)
- Shows **bids** (buy orders) and **asks** (sell orders) with depth bars from the live public feed (or simulated fallback)
- Switch view: both sides / bids only / asks only
- Change grouping (price rounding) with the dropdown
- Click an order-book row to auto-fill its price into the order panel

### Market Trades (right column, bottom)
- Lists the most recent public trades with price, quantity, and time
- Green = buy side, red = sell side

### Bottom Ticker Strip
- Scrolling marquee of pairs with live prices; click any item to switch pair

---

## 3. The Order Panel

> ⚠️ **All orders are simulated. No real funds are spent or received.**

**Order types**: Limit, Market, Stop Limit

**Order sides**: Buy / Sell (switch with the Buy/Sell tabs)

**Fields**:
- **Price** (not shown for Market orders): limit or stop price
- **Stop** (Stop Limit only): trigger price
- **Amount**: quantity in the base currency (e.g. BTC)
- **Total**: calculated in the quote currency (e.g. INR)
- **% slider / quick buttons**: 25%, 50%, 75%, 100% of available demo balance

**Fee**: 0.3% of the amount (displayed before confirming)

**Placing a simulated order**: Fill in the fields → click **BUY/SELL [PAIR] (DEMO)** → review the confirmation modal → click **Confirm**. The order appears in the Open Orders list below.

**Available demo balances** (fixed, not affected by orders):
- INR: ₹25,00,000 · USDT: 25,000 · BTC: 0.45 · ETH: 6.5 · SOL: 120 · XRP: 8,500 · DOGE: 45,000

---

## 4. The Voice Assistant (Inocys AI)

### Starting and stopping
- The assistant panel slides in from the right on the main terminal screen
- Click the **microphone button** to start listening; click it again (or the Stop button) to stop
- Status indicator shows: Connecting… → Listening → Processing

### Sending a message
- **Voice**: speak after the mic is active; your words appear as a live transcript
- **Text**: type in the input box and press Enter or click Send

### How the assistant works
1. Your speech is transcribed by Deepgram (server-side)
2. The final transcript is sent to the LLM for an escalation-aware response
3. If the assistant can answer, it responds in spoken-friendly text
4. It answers supported questions, including market outlook with uncertainty, risk, and simulated-data context. It creates a ticket only for account-specific cases, reported technical problems, business requests, case-specific compliance/legal matters, or app details absent from this knowledge file.

### Auto-speak and manual Speak
- **Auto-speak**: when enabled, every assistant reply is read aloud via text-to-speech (TTS)
- **Speak button**: click to read the last reply aloud manually
- **Stop button**: interrupts TTS playback mid-sentence

### Keyboard shortcuts
- **Enter**: send typed message
- **Esc**: stop/close the assistant panel (if applicable)

### What the assistant can answer
- How to use Inocys (navigation, features, order panel, chart)
- General crypto/trading concepts and terminology
- Policy questions (fees, demo limits, supported pairs, order types)
- Ticket status ("What's the status of my ticket?") — it looks up your own tickets

### What the assistant escalates (creates a ticket for)
- Account-specific KYC status/rejection, AML or case-specific compliance/legal/jurisdiction questions
- Stuck or pending deposits/withdrawals, order history, balances, or other account-specific transaction issues
- Reported bug reports, server errors, login problems, or API failures
- Pricing plans, partnerships, enterprise contracts
- Inocys app questions the supplied knowledge does not cover

General KYC/AML definitions, trading concepts, chart and indicator explanations, market outlook, and buy/sell questions are answered rather than escalated. Market opinions are balanced and non-personal, explicitly uncertain, and must note that Inocys market data is simulated.

---

## 5. My Queries (Support Tickets)

Accessible from the top navigation: **My Queries**

- Shows all your support tickets created by the assistant
- Each ticket has a **status**: `open` → `in_progress` → `answered`
- **Unread count badge** appears on the nav link when a new answer arrives
- **Updated badge**: appears when a tech user edits a previously-answered ticket
- Click a ticket to view the full question, team it was sent to, answer, and timestamps

**Ticket statuses**:
| Status | Meaning |
|--------|---------|
| `open` | Submitted, awaiting team pickup |
| `in_progress` | A team member is working on it |
| `answered` | An answer has been provided — check My Queries |

**Supported teams** (auto-routed by the assistant):
- Technical/Platform — bugs, errors, login, API issues
- Trading Support — orders, deposits, withdrawals, balances
- Business/Sales — pricing, partnerships, enterprise
- Compliance/Legal — KYC, AML, regulations, audits

---

## 6. Notifications

- A bell icon in the top nav shows the count of **unread answered tickets**
- Clicking it navigates to My Queries
- Once you open a ticket with status `answered`, it is marked as read

---

## 7. Login / Logout

- Login at the welcome screen with **username + password**
- After login you are taken directly to the trading terminal
- Logout via the **user menu** in the top-right corner (your username → Logout)
- Sessions use a secure HTTP-only cookie; they expire per the server's JWT setting

---

## 8. Known Limitations

| Feature | Reality |
|---------|---------|
| Market data | 100% simulated (random walk from base prices) |
| Order execution | Simulated only; no real exchange connection |
| Balances | Fixed demo amounts; not affected by orders |
| KYC | Demo only — no real identity verification |
| Deposits / Withdrawals | Not available in demo |
| TTS voice | Deepgram Aura TTS; requires server-side API key |
| Mic / STT | Requires microphone permission and a stable connection |
| Team Console | Only visible and accessible to users with the `tech` role |

---

## 9. Voice Tips

- Speak clearly and pause briefly after your question for best transcription
- Keep questions short and specific ("What is the fee for a limit order?")
- If the mic shows "Connecting…" for more than 10 seconds, check your browser mic permissions and reload
- Short filler words ("um", "uh") are automatically filtered and won't trigger a response
- If auto-speak reads too fast or you want to re-hear a reply, click the **Speak** button
