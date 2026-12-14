# Design System Specification — Privacy Messaging Platform

**Document ID:** `DS-SPEC-001`  
**Phase:** `PHASE 02 — UI/UX Design & Frontend Foundation`  
**Brand Status:** Neutral working title *Privacy Messaging Platform* (final brand name and emblem intentionally undecided until Owner selection).

---

## 1. Design Philosophy & Originality

The design system establishes an original, architectural workspace aesthetic rooted in **calm clarity, hairline structure, and restraint**:
- **Non-Imitative Layout:** Does not replicate WhatsApp, Telegram, Signal, Discord, or existing consumer chat templates.
- **Anti-Cliché Rules:** Zero multi-stop neon gradients, zero translucent glassmorphism panels, zero floating particles, zero oversaturated accents, zero repetitive dashboard cards, and zero developer/phase metadata exposed in the interface.
- **Token-Driven Architecture:** Every visual property resolves through CSS custom properties (`src/styles/tokens.css`) mapped cleanly to Tailwind CSS v4 `@theme` utilities (`src/styles/index.css`).

---

## 2. Color System (Light & Dark Themes)

All semantic colors are calibrated for **WCAG 2.1 AA** contrast (`>= 4.5:1` for text, `>= 3:1` for interactive controls, borders, and focus rings).

### 2.1 Semantic Color Tokens

| Token | Light Theme (`[data-theme="light"]`) | Dark Theme (`[data-theme="dark"]`) | Purpose |
|---|---|---|---|
| `--color-bg-canvas` | `#F6F6F3` | `#0F1115` | Outer shell and subtle backdrop |
| `--color-bg-surface` | `#FFFFFF` | `#161920` | Primary elevated workspace & panes |
| `--color-bg-subtle` | `#EEEEE9` | `#1D212A` | Muted panels, input wells, hover states |
| `--color-bg-active` | `#E3ECEC` | `#1A2D31` | Active navigation row / selected item |
| `--color-border-hairline` | `#E1E1DA` | `#262B36` | Primary `1px` structural dividers |
| `--color-border-strong` | `#C7C8BF` | `#394150` | Input borders, interactive outlines |
| `--color-text-primary` | `#15181C` | `#F0F2F5` | Primary headings, labels, body copy |
| `--color-text-secondary` | `#525864` | `#9CA4B3` | Subtitles, metadata, previews |
| `--color-text-muted` | `#6D7482` | `#7D8696` | Placeholders, disabled text hints |
| `--color-accent-primary` | `#1B5E63` | `#47A8AF` | Primary actions, active indicator (restrained mineral teal) |
| `--color-accent-hover` | `#154B4F` | `#5CBBC2` | Hover state for primary accent |
| `--color-accent-ink` | `#FFFFFF` | `#0B1214` | Text/icon color inside solid accent buttons |
| `--color-secondary-bg` | `#E6E8EC` | `#252B36` | Secondary button and subtle badge fill |
| `--color-secondary-text` | `#1F242D` | `#E3E7EE` | Text on secondary surfaces |
| `--color-success` | `#1F6E4A` | `#49B681` | Verified status, active audio badge |
| `--color-success-bg` | `#E7F4ED` | `#142B21` | Success banner & toast background |
| `--color-warning` | `#8F5A12` | `#E0A44D` | Offline/reconnecting caution state |
| `--color-warning-bg` | `#FBF2E3` | `#2D2212` | Warning alert background |
| `--color-danger` | `#B4232C` | `#E86A71` | Destructive actions, block/report, error text |
| `--color-danger-bg` | `#FCEBEC` | `#32171B` | Error surface & destructive hover |
| `--color-focus-ring` | `#1B5E63` | `#63C7CE` | `:focus-visible` `2px` outline ring |

---

## 3. Typography System

### 3.1 Font Stacks
- **Sans UI Font (`--font-sans`):** `"Inter", "Plus Jakarta Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`
- **Monospace Font (`--font-mono`):** `"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace` *(reserved strictly for verification codes, cryptographic fingerprints, and technical keys)*

### 3.2 Type Scale & Weights
| Role | Token | Size / Line-Height | Weight | Notes |
|---|---|---|---|---|
| **Display / Page Title** | `--text-xl` | `20px / 28px` | `600` (Semibold) | `-0.015em` tracking |
| **Section Heading** | `--text-lg` | `16px / 24px` | `600` (Semibold) | `-0.01em` tracking |
| **Message / Body Primary** | `--text-base` | `15px / 22px` | `400` (Regular) | Max reading measure `65ch` |
| **UI Body / Control** | `--text-sm` | `14px / 20px` | `400 / 500` | Inputs, list rows, menus |
| **Caption / Timestamp** | `--text-xs` | `12px / 16px` | `500` | Uses `font-variant-numeric: tabular-nums` |

---

## 4. Spacing, Radius, Elevation & Iconography

- **Spacing Scale (`4px` base grid):** `4px` (`1`), `8px` (`2`), `12px` (`3`), `16px` (`4`), `20px` (`5`), `24px` (`6`), `32px` (`8`), `40px` (`10`), `48px` (`12`).
- **Border Radius System:**
  - `--radius-xs`: `4px` (badges, inline code)
  - `--radius-sm`: `6px` (checkboxes, menu items)
  - `--radius-md`: `8px` (buttons, inputs, tooltips)
  - `--radius-lg`: `12px` (dialogs, drawers, panels)
  - `--radius-full`: `9999px` (avatars, status dots)
- **Elevation & Shadows (Minimal Hairline-First):**
  - Primary pane separation relies on `1px solid var(--color-border-hairline)` rather than heavy drop shadows.
  - Floating surfaces only (dropdowns, tooltips, dialogs, toasts) use restrained shadows:
    - `--shadow-sm`: `0 2px 6px rgba(15, 17, 21, 0.08)`
    - `--shadow-md`: `0 8px 24px rgba(15, 17, 21, 0.14)`
    - `--shadow-lg`: `0 16px 40px rgba(15, 17, 21, 0.22)`
- **Icon Sizing (`lucide-react`, `1.75px` stroke):**
  - `14px`: Inline badges & micro indicators
  - `16px`: Input prefixes, dropdown items, compact buttons
  - `18px`–`20px`: Primary navigation rail & toolbar `IconButton`
  - `24px`: Empty state & dialog header glyphs

---

## 5. Responsive Breakpoints & Interaction States

| Breakpoint | Range | Navigation Pattern |
|---|---|---|
| **Mobile** | `< 768px` (`sm`) | Bottom navigation bar + single-column full-width route view; `44x44px` minimum touch targets |
| **Tablet** | `768px – 1023px` (`md`) | Collapsible left rail / drawer + 2-pane split view when detail is active |
| **Laptop** | `1024px – 1279px` (`lg`) | Fixed `72px` navigation rail + `300px` directory pane + fluid workspace canvas |
| **Desktop** | `>= 1280px` (`xl`) | Fixed `72px` navigation rail + `340px` directory pane + spacious reading/inspector workspace |

### Interactive State Matrix
- **Hover:** Smooth background shift (`120ms ease-out`, disabled under `prefers-reduced-motion`).
- **Focus:** `2px solid var(--color-focus-ring)` with `2px` offset (`:focus-visible` only).
- **Disabled:** `opacity: 0.5`, `cursor: not-allowed`, removed from interactive pointer hover effects.
- **Loading:** Animated subtle shimmer skeleton (`Skeleton`) or inline accessible spinner inside `Button` (`aria-busy="true"`).
- **Error / Success:** Explicit inline semantic border + status message (`role="alert"` / `aria-live="polite"`) paired with iconography so color is never the sole indicator.
