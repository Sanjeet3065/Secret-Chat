# UI/UX Guidelines — Privacy Messaging Platform

**Document ID:** `UX-GUIDE-001`  
**Phase:** `PHASE 02 — UI/UX Design & Frontend Foundation`

---

## 1. Experience Principles

1. **Privacy Visible Through Clarity, Not Clutter:** Security and privacy controls remain clear and calm without alarming banners or noisy badges on every screen.
2. **Audio-Only Simplicity:** Calling surfaces represent microphone-only voice calls cleanly and never expose video camera icons, screen-share buttons, or video resolution pickers.
3. **Honest Interface States:** Controls never pretend to execute missing backend logic. All Phase 02 controls operate reliably on local UI state (routing, theme switching, drawers, modals, tabs, filters, toasts, confirmation flows), while future-phase server capabilities show clean empty/disconnected readiness states without fake dead buttons or phase labels.
4. **No Visible Development Artifacts:** Never display `"Phase 02"`, `"Milestone"`, `"Roadmap"`, or internal engineering notes inside user-facing UI text.

---

## 2. Privacy-First UX Rules

### 2.1 Phone Number Isolation in UI
- Phone input fields belong strictly to future authentication/security recovery forms—never inside profile headers, contact cards, search results, conversation lists, group rosters, or call overlays.

### 2.2 Strict Group Member List Presentation
- Ordinary group member lists render **exclusively member `display_name` strings**, sorted alphabetically.
- **Prohibited in Ordinary Group Member Lists:** Avatars, profile photos, role badges (`Admin` / `Owner`), `@handles`, emails, phone numbers, internal user IDs, or profile inspection popovers.
- `GroupRosterDrawer` demonstrates and enforces this exact structural constraint in the component architecture.

### 2.3 Anti-Harassment & Consent UX Foundations
- Contact discovery foundation explicitly centers on **opt-in search and revocable personal invite links/QR codes**—never public phone directories or `@handles`.
- Block and Report actions sit cleanly inside structured confirmation dialogs (`ConfirmationDialog`) with clear explanations of isolation effects.
- Notification preference foundation defaults to **privacy-safe previews** (hiding message bodies and sender phone details).

---

## 3. Accessibility & Interaction Guidelines

- **Keyboard Navigation:**
  - All menus (`DropdownMenu`) support `ArrowUp`, `ArrowDown`, `Home`, `End`, `Enter`, `Space`, and `Escape`.
  - `Tabs` implement standard ARIA `tablist` / `tab` / `tabpanel` with `ArrowLeft` / `ArrowRight` roving selection.
  - `Dialog`, `Drawer`, and `ConfirmationDialog` trap focus while open, close on `Escape` (or explicit close), lock background scroll, and restore focus to the trigger element upon close.
- **Screen Readers:**
  - Skip-to-main-content link (`Skip to workspace`) at top of document.
  - Semantic landmarks (`<header>`, `<nav>`, `<main>`, `<aside>`).
  - Live toast notifications (`role="status"` / `aria-live="polite"`; `role="alert"` for error toasts).
- **Motion Sensitivity:**
  - Global `@media (prefers-reduced-motion: reduce)` disables transform/shimmer animations cleanly.
- **Touch & Mobile Usability:**
  - Interactive icon buttons and mobile bottom-bar targets maintain minimum `44x44px` hit areas on touch breakpoints.
