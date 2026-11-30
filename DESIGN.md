# Design System: VAULT Institutional Trading Terminal

## Aesthetic & World Direction
- **Identity:** Formal institutional crypto trading terminal — near-black surfaces, crisp 1px borders, tabular numerals, single indigo accent (`#818cf8`), and semantic green/red reserved strictly for price movement.
- **Dials (Taste Skill):**
  - **Design Variance:** Low-to-Medium (consistent grid, restrained surfaces).
  - **Motion:** Moderate (Emil Kowalski `transform`/`opacity`-only transitions, `120ms–220ms`, `scale(0.97)` press feedback).
  - **Visual Density:** Medium (scannable terminal layout, compact controls, generous breathing room in chat).

## Color Tokens (`frontend/css/design-system.css`)
- **Background Root:** `--bg-root: #080b12`
- **Surface Elevation 1:** `--bg-surface: #0e1118`
- **Surface Elevation 2:** `--bg-elevated: #141a24`
- **Panel / Input:** `--bg-panel: #111520`, `--bg-input: #0c0f19`
- **Borders:** `--border: #1e2535`, `--border-hover: #2a3448`, `--border-focus: #818cf8`
- **Accent:** `--accent: #818cf8`, `--accent-hover: #a5b4fc`, `--accent-subtle: rgba(129, 140, 248, 0.10)`
- **Price Movement Only:** `--price-up: #22c55e`, `--price-down: #ef4444`
- **Ticket Statuses:**
  - `open`: `#f59e0b`
  - `in_progress`: `#818cf8`
  - `answered`: `#22c55e`

## Typography & Numerals
- **Font:** `Inter`, `SF Pro Display`, `system-ui`, sans-serif
- **Tabular Numerals:** `.font-tabular` (`font-variant-numeric: tabular-nums`) on all prices, percentage changes, ticket IDs, and stats.

## Motion Rules (Emil Kowalski Physics)
- **Curves:** `--ease-out: cubic-bezier(0.23, 1, 0.32, 1)`, `--ease-in-out: cubic-bezier(0.65, 0, 0.35, 1)`
- **Properties:** Only `transform` and `opacity` animated.
- **Hover Gating:** All hover rules wrapped in `@media (hover: hover) and (pointer: fine)`.
- **Accessibility:** `@media (prefers-reduced-motion: reduce)` collapses animation/transition durations to `0.01ms`.
