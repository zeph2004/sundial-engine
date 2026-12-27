# Sundial Brand Guidelines (v2.1)

**Sundial** is an institutional academic scheduling and timetable optimization studio.  
Version **2.1** evolves the v2 White / Yellow / Ink visual system with a **light `#FFFFFF` main navigation bar**, a subtle **Mist (`#F6F7F9`)** workspace ground, cohesive supporting accents (**Cobalt**, **Teal**, **Violet**, **Emerald**, **Crimson**), a smooth **rounded-corner scale (`6px`–`16px`)**, softer borders, and restrained elevation — while keeping **Meridian Yellow (`#FFD400`) + White + Slate/Ink** at the core and **B&W-first print parity** for A4 noticeboard PDFs.

> **Institution-Agnostic Policy:** Never hardcode real institution names, lecturer names, cohort IDs, or venue labels in brand documentation, UI chrome, SVG assets, or PDF templates. Always read institution display branding dynamically from runtime settings.

---

## 1. Core Palette & Expanded v2.1 Tokens

### Neutrals & Surfaces

| Token | CSS Variable | Hex | Role |
| :--- | :--- | :--- | :--- |
| **Paper** | `--sd-paper` | `#FFFFFF` | Main navigation bar, cards, timetable canvas, inputs, print ground |
| **Mist** | `--sd-mist` | `#F6F7F9` | App workspace backdrop separating white cards cleanly without harsh black frames |
| **Chalk** | `--sd-chalk` | `#F1F5F9` | Secondary panels, zebra rows, disabled slots, user chat bubbles |
| **Rule** | `--sd-rule` | `#E2E8F0` | Quiet internal gridlines, table dividers, header bottom border |
| **Border** | `--sd-border` | `#CBD5E1` | Outer card, input, and secondary button borders |
| **Ink** | `--sd-ink` | `#0F172A` | Primary typography, high-contrast icons (`#000000` in print) |
| **Graphite** | `--sd-graphite` | `#475569` | Secondary labels, timestamps, metadata |

### Brand Primary (Yellow Family)

| Token | CSS Variable | Hex | Role |
| :--- | :--- | :--- | :--- |
| **Meridian Yellow** | `--sd-yellow` | `#FFD400` | Primary CTAs (`Generate`, `Apply & Optimize`), top header accent bar, active indicators, logo sunlit wedge |
| **Meridian Hover** | `--sd-yellow-hover` | `#E6BE00` | Hover/pressed state on `#FFD400` CTAs (`#D9A700` border keyline) |
| **Sunlight Wash** | `--sd-yellow-wash` | `#FFF6CC` | Active nav pill wash, pending AI chat diffs, highlighted timetable cells |
| **Ochre** | `--sd-ochre` | `#7A5C00` | Yellow-family text on `#FFFFFF` / light surfaces (`>= 4.5:1`) |

### Strict Contrast Rule (WCAG 2.1 AA)

- `#FFD400` is strictly a **fill or accent bar** — **never** use `#FFD400` for text, thin borders, or icons directly on `#FFFFFF` (`1.43:1`, fails AA).
- Always pair `#0F172A` Ink on `#FFD400` and `#FFF6CC` fills (`13.8:1` and `16.4:1`).
- Use **Ochre / Caution (`#7A5C00`)** for yellow-family text on `#FFFFFF` (`6.0:1`).

---

## 2. Scoped Supporting Accents (Meaning Only)

Supporting accents add clarity and visual breathing room without muddying the yellow-and-white brand core:

| Semantic Role | Foreground | Wash | Usage |
| :--- | :--- | :--- | :--- |
| **Cobalt (Links / Locks / Labs)** | `#1D4ED8` (`--sd-cobalt`) | `#EFF6FF` (`--sd-cobalt-wash`) | Pinned/locked badges, Lab / Practical stripe, active links, hard-override indicators |
| **Teal (Tutorials / Tags)** | `#0F766E` (`--sd-teal`) | `#F0FDFA` (`--sd-teal-wash`) | Tutorial / Workshop stripe, schedule tags, secondary metadata badges |
| **Violet (AI Assistant)** | `#6D28D9` (`--sd-violet`) | `#F5F3FF` (`--sd-violet-wash`) | Soft Constraints Chat tab indicator, assistant message chip, AI spark badges |
| **Emerald / Clear** | `#047857` (`--sd-clear`) | `#ECFDF5` (`--sd-clear-wash`) | Zero-clash badge, improved SA score deltas, valid CSV check |
| **Crimson / Clash** | `#C81E1E` (`--sd-clash`) | `#FEF2F2` (`--sd-clash-wash`) | Hard conflict, pigeonhole failure, blocked rule rejection, destructive action, `409` conflict banner |
| **Amber / Caution** | `#7A5C00` (`--sd-caution`) | `#FFFBEB` (`--sd-caution-wash`) | Soft-constraint warnings, Saturday fallback notice, offline/LLM notices |

### Verified WCAG 2.1 Contrast Ratios

| Pair | Ratio | WCAG AA (`>= 4.5:1`) |
| :--- | :---: | :---: |
| `#0F172A` on `#FFFFFF` | `17.9:1` | Pass (AAA) |
| `#0F172A` on `#F1F5F9` | `16.3:1` | Pass (AAA) |
| `#475569` on `#FFFFFF` | `7.5:1` | Pass (AAA) |
| `#0F172A` on `#FFD400` | `13.0:1` | Pass (AAA) |
| `#0F172A` on `#FFF6CC` | `16.5:1` | Pass (AAA) |
| `#7A5C00` on `#FFFFFF` | `6.0:1` | Pass (AA) |
| `#1D4ED8` on `#FFFFFF` | `6.7:1` | Pass (AA) |
| `#0F766E` on `#FFFFFF` | `5.4:1` | Pass (AA) |
| `#6D28D9` on `#FFFFFF` | `7.1:1` | Pass (AAA) |
| `#047857` on `#FFFFFF` | `5.5:1` | Pass (AA) |
| `#C81E1E` on `#FFFFFF` | `5.9:1` | Pass (AA) |
| `#FFD400` on `#FFFFFF` | `1.43:1` | **Forbidden for text** |

---

## 3. Navigation Bar Polarity & Session-Type Differentiation

### Light Main Navigation Bar
- Background: `#FFFFFF` (`--sd-paper`) with `#0F172A` text and a `1px solid #E2E8F0` bottom rule.
- Brand accent: a crisp `3px` `#FFD400` strip along the top edge of the header.
- Active navigation tab: rounded (`8px`) `#FFF6CC` Sunlight Wash fill with `#0F172A` bold text and a `#FFD400` indicator bar (or border).
- Logo mark: `<BrandMark variant="light" />` in the light header (`mark-dark.svg` remains available in `public/brand/` for dark badges/surfaces).

### Session-Type Differentiation (Screen + Print Parity)

| Session Type | Web UI (`#FFFFFF` / `#F6F7F9` canvas) | A4 Print / PDF (Clean Minimal, B&W-Safe) |
| :--- | :--- | :--- |
| **Lecture / Theory** | `#FFFFFF` fill, `3px` `#475569` / `#0F172A` left stripe, `8px` radius | `#FFFFFF` fill (no heavy stripe) + quiet `LEC` tag |
| **Lab / Practical** | `#EFF6FF` soft Cobalt tint, `3px` `#1D4ED8` left stripe, subtle hatch | Soft `#EEF2F6` (~6% cool tint) + thin `1.5pt` `#1D4ED8` left bar + `LAB` tag (zero diagonal hatching) |
| **Tutorial / Workshop** | `#F0FDFA` soft Teal tint, `3px` `#0F766E` left stripe | Soft `#F0F7F6` tint + thin `1.5pt` `#0F766E` left bar + `TUT` tag (zero dashed borders) |
| **Pinned / Locked** | Rounded (`6px`) `#0F172A` micro-pill with `#FFD400` pin icon + `#FFFFFF` monospace ID | Subtle `#FFF8DB` top-right badge with thin `0.4pt` `#0F172A` outline reading `PIN` (zero solid black pill) |

---

## 4. Typography, Rounded Corner Scale & Restrained Elevation

- **UI / Headings / Chat Replies:** `IBM Plex Sans` (`system-ui`, `-apple-system`, `Segoe UI`, `Roboto`, `sans-serif` fallback).
- **Codes / Weights / Diffs / Revision IDs:** `IBM Plex Mono` (`ui-monospace`, `Menlo`, `Consolas`, `monospace` fallback) with `font-variant-numeric: tabular-nums`.

### Cohesive Rounded-Corner Scale

| Token | Value | Usage |
| :--- | :---: | :--- |
| `--sd-radius-xs` | `6px` | Status chips, micro-pills, inline code/ID badges, lock tags |
| `--sd-radius-sm` | `8px` | Inputs, compact buttons, timetable session blocks, nav links, slider tracks |
| `--sd-radius-md` | `12px` | Primary/secondary buttons, chat bubbles, pending-patch preview cards, scorecard cards, dropdowns |
| `--sd-radius-lg` | `16px` | Drawers, modals, main timetable wrapper card, login card, onboarding panels |
| `--sd-radius-full` | `9999px` | Toggle switches, status dots, circular send button, avatars |

### Borders & Restrained Elevation
- Replace stark `#0A0A0A` borders on everyday cards, inputs, and secondary buttons with `1px solid var(--sd-border)` (`#CBD5E1`) or `1px solid var(--sd-rule)` (`#E2E8F0`).
- Primary yellow CTAs use `1px solid #D9A700` with `#0F172A` text.
- Subtle elevation only (no heavy drop shadows):
  - `--sd-shadow-card: 0 1px 2px rgba(15, 23, 42, 0.04)`
  - `--sd-shadow-panel: 0 8px 24px rgba(15, 23, 42, 0.08)` (drawers, modals, popovers)

---

## 5. Swappable Logo Contract & Clearspace

All logos live behind a single file-overwrite asset contract documented in [frontend/public/brand/README.md](frontend/public/brand/README.md):

- `frontend/public/brand/mark-light.svg` — Light header & light surfaces (`<BrandMark variant="light" />`)
- `frontend/public/brand/mark-dark.svg` — Optional dark badges/surfaces (`<BrandMark variant="dark" />`)
- `frontend/public/brand/mark-print.svg` — Monochrome laser print & ReportLab PDF loader (overridable via `mark-print.png` or `BRAND_ASSETS_DIR`)
- `frontend/public/brand/favicon.svg` — Browser tab icon linked from `frontend/index.html`

Maintain at least `0.25×` mark width clearspace on all four sides and never distort the `1:1` aspect ratio.

---

## 6. Print & A4 Landscape PDF Rules (Clean Minimal Noticeboard)

- **Calm, B&W-safe noticeboard hierarchy:** Zero diagonal hatching behind session text, zero dashed borders inside the grid, zero heavy solid black pin pills, and zero loud yellow header banners. Every session type stays legible on a monochrome copier via light background tints + thin `1.5pt` left bars + concise `LEC` / `LAB` / `TUT` / `PIN` tags.
- **Fonts & typography floor:** Cohesive `Helvetica` / `Helvetica-Bold` (or bundled `IBM Plex Sans` TTF when present locally) across header, grid, and legend. **`8.0pt` minimum** (`MIN_PDF_FONT_SIZE = 8.0`) across all text: module codes `8.5pt` Bold `#0F172A`, room `#1E293B` `8.0pt`, lecturer `#475569` `8.0pt` (`10.2pt` leading).
- **Airy 3-line cell cap:** Strictly max 3 scannable lines per session cell (`Code · Type / Room / Lecturer`), vertically centered in merged multi-period blocks, with smart lecturer shortening (`F. Surname`) and width-aware ellipsis truncation — zero internal solver IDs (`S1234`) in cells and pure `#FFFFFF` empty cells.
- **Line weights & header:** `0.75pt` `#0F172A` outer grid frame; `0.35pt` `#CBD5E1` quiet internal dividers; pure `#FFFFFF` header with a quiet `#F8FAFC` entity badge (`0.5pt` `#CBD5E1` border) and a restrained `1.5pt` `#FFD400` accent underline on the brand rule.
- **Shared Legend Strip & Quiet Footer:** Single horizontal strip directly beneath the grid (`#F8FAFC`, `0.4pt` `#CBD5E1` rules) rendering swatches via the exact same `get_cell_visual_style()` helper used by grid cells alongside `Cell format: Code · Type / Room / Lecturer`; quiet single-line footer with `<Institution> · <Semester>` on the left and `Rev <rev_id> · Generated <YYYY-MM-DD> · Page X of Y` on the right.
- **CMYK proofing baseline:** Meridian Yellow `#FFD400` maps to `CMYK (0, 14, 100, 0)`.

---

## 7. Changelog (`v1` → `v2.0` → `v2.1`)

- **Retired v1 hex codes (do not reintroduce):** `#1F2A6B`, `#F4F1EA`, `#F2A71B`, `#11151C`, `#A63429`, `#1F4E79`, `#FAF8F5`.
- **v2.0 → v2.1 updates:**
  - Switched main Studio navigation bar from black (`#0A0A0A`) to light Paper (`#FFFFFF`) with a `3px` `#FFD400` top accent strip and `<BrandMark variant="light" />`.
  - Moved app workspace backdrop to Mist (`#F6F7F9`) and softened borders to `#CBD5E1` / `#E2E8F0` with subtle elevation.
  - Expanded supporting semantic accents with Cobalt (`#1D4ED8`), Teal (`#0F766E`), and Violet (`#6D28D9`) for Lab, Tutorial, and AI Chat differentiation.
  - Replaced sharp `2px` corners with the smooth `6px / 8px / 12px / 16px / 9999px` rounded-corner scale.
  - Replaced the Soft Constraints Drawer's raw JSON editor with the live natural-language Chat interface (`Sliders | Chat`).
