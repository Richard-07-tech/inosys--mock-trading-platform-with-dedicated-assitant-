# VAULT Design System — Obsidian & Warm Brass

**Visual World:** Obsidian & Warm Brass (Operate Mode — Institutional Crypto Trading Terminal)  
**Source of Truth:** `frontend/css/design-system.css`, `frontend/css/terminal.css`

## Surfaces & Borders
- `--bg-root`: `#09090b` (page ground)
- `--bg-surface`: `#101012` (primary panels, topbar, drawers)
- `--bg-panel`: `#141417` (secondary strips, spread bar)
- `--bg-elevated`: `#1a1a1f` (hover rows, assistant bubbles, modals)
- `--bg-input`: `#0c0c0e` (form fields)
- `--border`: `#232328` · `--border-hover`: `#35353d` · `--border-focus`: `#d4a259`

## Accent & Semantic Colors
- **Primary Accent (Warm Brass):** `--accent: #d4a259`, `--accent-hover: #e2b772`, `--accent-ink: #09090b` (dark ink on solid brass for >8:1 contrast). Zero indigo/purple across all surfaces.
- **Price & Buy/Sell ONLY:** `--price-up: #10b981` (emerald), `--price-down: #ef4444` (red).
- **Ticket Statuses:** Open `#d4a259` (Warm Brass), In Progress `#38bdf8` (Steel Sky), Answered `#10b981` (Emerald).
- **Text Hierarchy:** `--text-primary: #f4f4f5`, `--text-secondary: #a1a1aa`, `--text-muted: #82828e` (>=4.5:1 contrast on Obsidian surfaces).

## Typography
- **UI Prose:** `IBM Plex Sans` (`400`, `500`, `600`, `700`)
- **Numeric / Tabular Data:** `JetBrains Mono` (`font-variant-numeric: tabular-nums`) for prices, order book, market trades, timestamps, and ticket IDs.

## Motion & Craft Floor
- **Easings:** `--ease-out: cubic-bezier(0.23, 1, 0.32, 1)`, `--ease-drawer: cubic-bezier(0.32, 0.72, 0, 1)`.
- **Press feedback:** `:active { transform: scale(0.97) }` on buttons; `prefers-reduced-motion` honored globally.
- **Surface hygiene:** Full borders instead of one-sided accent bars on rounded containers; themed `::selection`, `caret-color`, `color-scheme: dark`, and thin scrollbars.
