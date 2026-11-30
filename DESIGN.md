# Design System: Deepgram Voice Assistant & Tech Console

## Aesthetic & World Direction
- **Identity:** Sleek, high-density dark workspace inspired by Linear, Raycast, and Vercel.
- **Dials (Taste Skill):**
  - **Design Variance:** Low-to-Medium (Utilitarian consistency over eccentric decoration).
  - **Motion:** Moderate (Fast, purposeful feedback; only `transform` and `opacity`; Emil Kowalski's `scale(0.97)` active states).
  - **Visual Density:** Medium (Clean padding, scannable table rows, compact metadata badges).

## Color Tokens
- **Background Root:** `--bg: #090a0f` (Obsidian / ultra-deep neutral).
- **Surface Elevation 1:** `--surface: #12151e` (Card container).
- **Surface Elevation 2 (Hover/Active):** `--surface-hover: #181d2a`, `--surface-active: #1f2536`.
- **Border Tokens:** `--border: #222738`, `--border-hover: #333a52`, `--border-focus: #6366f1`.
- **Text Hierarchy:**
  - Primary: `--text: #f8fafc` (High contrast, crisp).
  - Secondary / Muted: `--muted: #8492a6` (WCAG AAA against surfaces).
  - Inverse / Accent: `--accent: #6366f1` (Indigo punch), `--accent-subtle: rgba(99, 102, 241, 0.12)`.
- **Semantic Status Badges:**
  - Open / Escalated: `--yellow: #f59e0b`, `--yellow-subtle: rgba(245, 158, 11, 0.12)`.
  - In Progress: `--blue: #3b82f6`, `--blue-subtle: rgba(59, 130, 246, 0.12)`.
  - Answered / Success: `--green: #10b981`, `--green-subtle: rgba(16, 185, 129, 0.12)`.
  - Danger / Disconnected: `--red: #ef4444`, `--red-subtle: rgba(239, 68, 68, 0.12)`.

## Typography Scale
- **System Stack:** `-apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, system-ui, sans-serif`.
- **Scale:**
  - Header Title: `1.125rem` (18px), `font-weight: 600`, `letter-spacing: -0.015em`.
  - Section Headers: `0.75rem` (12px), `font-weight: 600`, `text-transform: uppercase`, `letter-spacing: 0.08em`.
  - Body Text: `0.875rem` (14px), `line-height: 1.6`.
  - Metadata / Badges: `0.75rem` (12px), `font-weight: 600`, `letter-spacing: 0.02em`.
  - Code / Timestamps / Monospace: `font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`, `0.8rem`.

## Spacing, Radii & Depth
- **Grid Unit:** 4px baseline (`0.25rem`, `0.5rem`, `0.75rem`, `1rem`, `1.5rem`).
- **Radii:**
  - Container / Cards: `0.75rem` (12px).
  - Inputs / Buttons: `0.5rem` (8px).
  - Badges / Pills: `999px` (Full capsule).
- **Shadows:** Minimal, tinted elevation (`0 1px 2px rgba(0,0,0,0.3)`, `0 4px 16px rgba(0,0,0,0.2)`).

## Motion Rules (Emil Kowalski Physics)
- **Curves:**
  - Standard Out: `--ease-out: cubic-bezier(0.23, 1, 0.32, 1)`.
  - Smooth Movement: `--ease-in-out: cubic-bezier(0.77, 0, 0.175, 1)`.
- **Durations:**
  - Button press feedback: `120ms - 160ms`.
  - Tab & filter transition: `160ms`.
  - Popovers / cards entrance: `180ms`.
- **Active State Rule:** `transform: scale(0.97)` on all pressable elements (`button`, `.tab`, `.ticket-user-row`).
- **Accessibility:** `@media (prefers-reduced-motion: reduce)` disables all spatial transforms.
