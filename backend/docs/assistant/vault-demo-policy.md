# VAULT Demo Policy
_Last updated: 2026-11-30 · All values marked **[DEMO]** are illustrative only and do not represent a real financial product._

> **Disclaimer**: VAULT is a demo application. All policies below are fictional and exist solely to give the AI assistant realistic answers during demonstration. Nothing here constitutes real financial terms, legal obligations, or exchange rules.

---

## 1. Trading Fees [DEMO]

| Order Type | Maker Fee | Taker Fee |
|------------|-----------|-----------|
| Limit | 0.1% | 0.1% |
| Market | — | 0.3% |
| Stop Limit | 0.1% (maker) | 0.3% (taker) |

Fee is deducted from the base currency on buys and from the quote currency on sells.
Displayed in the order panel before confirmation (e.g. "0.3% fee").

---

## 2. Supported Trading Pairs [DEMO]

**INR Quote Pairs**: BTC/INR, ETH/INR, SOL/INR, XRP/INR, PEPE/INR, DOGE/INR, SHIB/INR, USDC/INR, BNB/INR, UNI/INR, AAVE/INR, NEAR/INR

**USDT Quote Pairs**: BTC/USDT, ETH/USDT, SOL/USDT

New pairs are added periodically by the VAULT team. Contact Trading Support for pair listing requests.

---

## 3. Demo Balances [DEMO]

Each demo account starts with fixed balances that **reset on session expiry** and are **not affected** by simulated order execution:

| Currency | Demo Balance |
|----------|-------------|
| INR | ₹25,00,000 |
| USDT | 25,000 |
| BTC | 0.45 |
| ETH | 6.5 |
| SOL | 120 |
| XRP | 8,500 |
| DOGE | 45,000 |
| SHIB | 2,50,00,000 |
| USDC | 15,000 |
| BNB | 18 |
| UNI | 850 |
| AAVE | 32 |

---

## 4. Order Types [DEMO]

| Type | Description |
|------|-------------|
| **Limit** | Executes at your specified price or better (simulated immediately in demo) |
| **Market** | Executes at the current best simulated price |
| **Stop Limit** | Triggers a limit order when the stop price is reached (simulated) |

Minimum order size: 0.00001 units (base currency). No maximum order size in demo.

---

## 5. KYC (Know Your Customer) [DEMO]

VAULT's demo does not perform real identity verification. The KYC banner in the UI is illustrative.

**Demo KYC tiers**:
- **Unverified** (default): Full demo access, no restrictions
- **Tier 1 KYC** (simulated): Would unlock higher withdrawal limits on a real platform
- **Tier 2 KYC** (simulated): Would unlock enterprise/OTC features

General KYC explanations are answered. A user's KYC status, rejection, or case-specific review is escalated to the **Compliance/Legal** team.

---

## 6. Deposits and Withdrawals [DEMO]

Deposits and withdrawals are **not available in demo**. All balances are fixed and do not change.

The assistant can explain that deposits and withdrawals are unavailable in this demo. A specific stuck, pending, or failed account transaction is escalated to the **Trading Support** team.

---

## 7. Support Teams

| Team | Handles |
|------|---------|
| **Technical/Platform** | Bugs, login issues, API errors, WebSocket failures, platform outages |
| **Trading Support** | Order fills, balance discrepancies, pair requests, trading mechanics |
| **Business/Sales** | Pricing plans, enterprise accounts, partnerships, billing |
| **Compliance/Legal** | KYC, AML, regulatory questions, jurisdiction, audit requests |

**Response time (demo SLA)**: Within 1 business day (illustrative; no real SLA exists).

---

## 8. Rate Limits [DEMO]

| Resource | Limit |
|----------|-------|
| Ticket creation | 10 per minute per account |
| Login attempts | 10 per minute per IP/username |
| TTS (voice playback) | 10 requests per minute per account |
| General API | 60 requests per minute per IP |

---

## 9. Privacy & Data [DEMO]

- Personally Identifiable Information (PII) is automatically redacted from tickets before storage
- Original audio is never stored; only the transcript hash is kept for deduplication
- Session tokens expire per server JWT settings (default: configurable via `.env`)
- No real user data is sold, shared, or retained beyond the demo session

---

## 10. Disclaimer

> VAULT is a **demonstration application only**. It does not facilitate real financial transactions, provide regulated financial advice, or connect to any live exchange. The simulated market data, order book, and trade history are generated algorithmically and bear no relation to actual market conditions. Use of this demo does not create any financial, legal, or contractual relationship.
