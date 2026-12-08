# Knowledge Base Update Checklist
_For developers and content maintainers_

This document explains how to keep `app-knowledge.md` and `vault-demo-policy.md` in sync with the codebase. Run through this checklist whenever you make a relevant change.

---

## When to Update

| Change | Update |
|--------|--------|
| Add a new trading pair to `market-data.js` | `app-knowledge.md` §2 Pair List, `vault-demo-policy.md` §2 |
| Change a fee rate in `terminal-ui.js` (`recalcOrder`, `ord-fee`) | `vault-demo-policy.md` §1 Trading Fees |
| Add or remove an order type | `app-knowledge.md` §3 Order Panel, `vault-demo-policy.md` §4 |
| Change demo balance amounts in `DEMO_BALANCES` | `vault-demo-policy.md` §3 |
| Add a new chart timeframe in `terminal-ui.js` | `app-knowledge.md` §2 Chart |
| Add a new chart indicator | `app-knowledge.md` §2 Chart (Indicators list) |
| Add a new support team to `VALID_TICKET_TEAMS` or `_TEAM_RULES` | `app-knowledge.md` §5 Supported Teams, `vault-demo-policy.md` §7 |
| Change ticket statuses in `VALID_TICKET_STATUSES` | `app-knowledge.md` §5 Ticket statuses table |
| Add a new keyboard shortcut | `app-knowledge.md` §4 Keyboard shortcuts |
| Add or remove a nav link (e.g. new page) | `app-knowledge.md` overview section |
| Change rate limits in `app/config.py` or `app/utils/security.py` | `vault-demo-policy.md` §8 |
| Change or extend `ESCALATION_SYSTEM_PROMPT` | Review `app-knowledge.md` §4 — does "What the assistant can/cannot answer" still match? |
| Modify `VOICE_SYSTEM_PROMPT` or `ESCALATION_SYSTEM_PROMPT` | Update the prompt loading in `app/services/assistant_service.py` and re-verify the assistant test |
| Add a new backend API endpoint | Update `docs/frontend-contract.md` as well |

---

## How to Update

1. **Edit the relevant section** in `app-knowledge.md` or `vault-demo-policy.md`
2. **Update the `_Last updated` date** at the top of the file
3. **Rebuild the prompt** — the backend reloads knowledge files at startup; restart the server:
   ```bash
   uvicorn main:app --reload
   ```
4. **Test the assistant** — ask it a question about the changed feature and verify the answer is accurate
5. **Run the test suite**:
   ```bash
   cd speech-to-text
   .\.venv\Scripts\pytest -q
   ```

---

## Updating the System Prompt

The assistant system prompt is built by `app/services/assistant_service.py` from:
1. `VAULT_KNOWLEDGE_BASE` — loaded from `docs/assistant/app-knowledge.md` at startup
2. `VAULT_POLICY` — loaded from `docs/assistant/vault-demo-policy.md` at startup
3. The fixed `ESCALATION_SYSTEM_PROMPT` in `app/services/escalation_service.py` (do **not** modify without review)

To adjust the assistant's personality or response style (not knowledge), edit `VOICE_SYSTEM_PROMPT` in `assistant_service.py`. That constant controls tone only; domain knowledge comes from the markdown files.

---

## Adding a New Knowledge Section

If you add a major new feature (e.g. a portfolio page, real order execution, new asset class):

1. Add a numbered section to `app-knowledge.md`
2. Add related policy entries to `vault-demo-policy.md` if there are fees, limits, or team contacts involved
3. Add a row to this UPDATING.md checklist table
4. Consider whether the `ESCALATION_SYSTEM_PROMPT` escalation rules need updating (new out-of-scope topics)

---

## Keeping the Disclaimer Current

The deterministic disclaimer text lives in two places:
- **UI**: `frontend/index.html` — the `#disclaimer-banner` element
- **Assistant prompt**: built into the system prompt prefix in `assistant_service.py`

If the product name, scope, or legal status changes, update both.
