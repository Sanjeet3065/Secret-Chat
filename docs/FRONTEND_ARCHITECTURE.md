# Frontend Architecture & User Experience

**Document ID:** `FE-ARCH-001`  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
**Implementation Status:** Architecture & specification only (no frontend code created in Phase 01).

---

## 1. Design Philosophy, Visual Identity & Aesthetic Discipline

The **Privacy Messaging Platform** *(brand name intentionally undecided pending Owner decision)* targets a calm, tactile, architectural communications interface built around clarity, focus, and zero visual clutter.

### 1.1 Originality & Non-Imitation Mandate
- **Distinctive, Original Product Identity:** The UI MUST feel bespoke and refined without copying WhatsApp, Telegram, Signal, or any other existing messaging application's layout clichés, green/blue bubble conventions, chat wallpaper patterns, or channel/folder chrome.
- **Minimalist Brand Placeholder:** Phase 02 establishes a neutral typographic workspace header and minimal geometric emblem placeholder rather than locking an unapproved name or logo.

### 1.2 Mandatory Visual & UX Guardrails
- **Architectural Precision Over Decorative Noise:** Crisp spatial hierarchy, `1px` hairline structural dividers, restrained neutral paper/slate surfaces, subtle elevation contrast, and generous reading margins.
- **Explicitly Prohibited Anti-Patterns:**
  - Zero generic AI-generated-looking layouts, neon gradients, or multi-stop decorative backgrounds.
  - Zero heavy glassmorphism (`backdrop-blur` translucent stacked cards).
  - Zero floating particles, decorative blobs, or gratuitous idle animations.
  - Zero oversaturated color accents or repetitive dashboard-style metric cards.
  - Zero fake placeholder buttons or non-functional UI chrome.

### 1.3 Typography System
- **Primary Typeface:** Clean humanist/geometric sans (`Inter` or `Plus Jakarta Sans` self-hosted/subsetted via Vite, falling back cleanly to system UI fonts `-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`).
- **Monospace Typeface:** `JetBrains Mono` / system monospace used **strictly** for cryptographic safety numbers, verification codes, and fingerprint grids.
- **Typographic Scale & Readability:**
  - Micro / Metadata (`12px` / `16px` line-height): Timestamps, delivery states, encryption badge labels (`tabular-nums` enabled so live timers/counts never jitter horizontally).
  - Secondary UI (`14px` / `20px` line-height): Conversation previews, sidebar navigation, form helpers.
  - Message Body (`15px` / `22px` line-height, `max-width: 65ch`): Optimized for rapid scanning and long-form reading comfort.
  - Thread & Section Headings (`16px`–`20px`, semibold `600`, tight tracking `-0.01em`).

### 1.4 Colour System (Light & Dark Themes)
All colors are defined as semantic CSS custom properties inside Tailwind CSS v4 `@theme` supporting **Light Theme**, **Dark Theme**, and `prefers-color-scheme`:

| Semantic Token | Light Theme Intent | Dark Theme Intent | Contrast & Usage |
|---|---|---|---|
| `--surface-canvas` | Warm alabaster / soft stone (`#F7F7F5`) | Deep obsidian charcoal (`#111315`) | Primary app shell background |
| `--surface-elevated` | Crisp pure paper (`#FFFFFF`) | Elevated slate (`#181B1F`) | Active conversation pane, drawers, outbound/inbound distinction via subtle border/tone |
| `--surface-subtle` | Muted stone (`#EFEFEC`) | Muted graphite (`#21252B`) | Incoming message surface, hover rows, input wells |
| `--border-hairline` | Neutral hairline (`#E2E2DD`) | Subtle slate line (`#2A2F36`) | Pane dividers (`1px`) replacing heavy drop shadows |
| `--ink-primary` | Deep charcoal (`#17191C`) | Crisp off-white (`#F1F3F5`) | Primary text (`>= 12:1` contrast) |
| `--ink-secondary` | Slate gray (`#5A606A`) | Cool silver (`#9AA3AF`) | Previews, timestamps (`>= 4.5:1` WCAG AA) |
| `--accent-primary` | Restrained slate-teal / deep indigo (`#1E5F5C` or `#2F5D8A`) | Softened luminous slate-teal (`#4BA39E`) | Primary interactive actions, active indicator (never neon) |
| `--status-success` / `warning` / `danger` | Muted emerald / amber / crimson | Calibrated dark-safe tones | Call active, reconnecting state, block/report/destructive confirmations |

### 1.5 Interaction Quality & Accessibility Standards
- **Responsiveness & Feedback Budget:** Keypress-to-composer paint `< 16 ms`; optimistic message insertion `< 100 ms`; subtle micro-transitions strictly `<= 150 ms ease-out` (honoring `@media (prefers-reduced-motion: reduce)`).
- **Zero Layout Shift (`CLS = 0`):** Pre-reserve aspect-ratio boxes for encrypted media/audio waveforms and skeleton loaders with exact row heights.
- **Keyboard & Focus Discipline:** Full keyboard navigation across thread list and composer (`Esc` closes overlays, `Ctrl/Cmd+K` jumps threads), visible `:focus-visible` outlines, deterministic focus restoration after modal/drawer close, and ARIA live regions (`aria-live="polite"`) for new message/call announcements.
- **Accessibility (WCAG 2.1 AA):** Minimum `4.5:1` contrast for all body/secondary text and `3:1` for interactive controls/focus indicators.
- **Clear System States:** Purposeful empty states, offline banner, reconnecting badge, and explicit error recovery actions (never silent failures).

---

## 2. Responsive Breakpoint & Layout Architecture

| Viewport Class | Breakpoint | Navigation & Pane Structure |
|---|---|---|
| **Desktop** | `>= 1024px` | 3-zone workspace: Left navigation rail (Chats, Contacts, Calls, Status, Settings) + Conversation list pane (`320px–380px`) + Active chat / Audio call / Contextual inspector pane (`flex-1`). |
| **Tablet** | `768px–1023px` | 2-pane adaptive layout: Collapsible navigation drawer + Conversation list alongside active thread, with slide-over right details panel. |
| **Mobile Web** | `< 768px` | Single-column stack router with instant back navigation, bottom tab bar (on root views), sticky composer above soft keyboard (`interactive-widget=resizes-content`), and `44x44px` minimum touch targets. |

---

## 3. Performance-Oriented Rendering & State Architecture

To satisfy responsive UI interaction without redundant re-renders or memory bloat:

### 3.1 Strict Separation of State Domains
| State Domain | Recommended Mechanism | Why |
|---|---|---|
| **Server & Paginated Cache** | Normalized in-memory query store (e.g., TanStack Query or normalized entity store) backed by **IndexedDB** | Separates decrypted local history cache from ephemeral React component state; supports instant cold boot from local cache before network sync finishes. |
| **Real-Time Ephemeral Stream** | Dedicated WebSocket Store (typing timers, presence status, live upload progress, active audio call controls) | Isolates 1-second typing/presence ticks from triggering full conversation list or message list re-renders. |
| **UI / Navigation State** | Lightweight scoped store / URL search state | Active thread ID, theme mode, modal/drawer open states. |

### 3.2 Virtualization & Zero Unnecessary Re-Renders
- **Virtualized Message Timeline:** Long conversations (10,000+ messages) MUST use windowed/virtualized rendering (e.g., `@tanstack/react-virtual`) so only visible messages + overscan buffer exist in the DOM.
- **Virtualized Conversation List:** Renders only visible chat rows with stable keys (`conversation_id`) and memoized row components (`React.memo` on message bubbles keyed by `client_msg_id` + `version`/`receipt_status`).
- **Per-Message Granular Subscriptions:** Typing indicator updates subscribe ONLY to the header typing banner of the active conversation—never re-rendering the message timeline.
- **Web Worker Offloading:**
  - Client-side E2EE encryption/decryption (WASM/crypto calls) and LiveKit E2EE audio transform run inside **Web Workers** (`livekit-client/e2ee-worker` + dedicated Crypto Worker) so heavy cryptographic operations never drop UI frames below 60 FPS.
  - Client-side message search executes asynchronously against indexed local IndexedDB records.

### 3.3 Lazy Loading & Code Splitting
- Route-level and feature-level `React.lazy()` code splitting:
  - Core shell + active chat bundle stays lean on initial load.
  - **LiveKit WebRTC Audio SDK** (`livekit-client`, `@livekit/components-react`) lazy-loaded on call initiation/incoming ring or background prefetched after idle authentication.
  - Media previewers (PDF viewer, audio waveform renderer) and QR code scanner/generator loaded on demand.
  - Crypto WASM module preloaded in Web Worker asynchronously during boot.

---

## 4. Client-Side Offline Cache & Outbound Queue

```mermaid
flowchart LR
    Composer["Message Composer"] -->|"1. Encrypt in Crypto Worker"| Outbox["IndexedDB Outbound Queue (status: pending)"]
    Outbox -->|"2. Immediate Optimistic Bubble"| Timeline["Virtualized Message List"]
    Outbox -->|"3. Send over WSS"| WS["WebSocket Manager"]
    WS -->|"4. msg.ack (seq_num)"| Outbox
    Outbox -->|"5. Update status: sent & seq_num"| Timeline
```

- **Optimistic Send with Explicit Visual States:** `queued` (offline/pending) $\to$ `sent` (server ACK) $\to$ `delivered` $\to$ `seen` $\to$ `failed` (with single-tap manual retry alongside automatic reconnect flush).
- **Local Search Index:** Because the server only stores E2EE ciphertext, full-text message search runs strictly locally over decrypted messages stored in encrypted/origin-isolated IndexedDB.

---

## 5. Strict Privacy & Audio-Only Enforcement at UI Layer

- **Phone Number Isolation:** Frontend forms collect phone number ONLY during sign-up, OTP login, password recovery, or self-only account settings. Phone numbers are never stored in shared chat state caches.
- **Anti-Harassment UX:** Pending contact requests expose immediate **Accept**, **Reject**, and **Block & Report** actions; group invitation previews require user consent when `group_add_permission` restricts direct adds; blocked contacts immediately vanish from active typing/presence/ring UI without leaking block state.
- **Ordinary Group Member List UI:** Renders **strictly a flat alphabetical list of `display_name` strings**—zero avatar circles, zero role tags (`Admin`/`Owner`), zero phone numbers, zero `@handles`, zero internal IDs, and zero hover profile popovers exposing PII.
- **Audio-Only UI Guardrails:**
  - Zero camera toggle buttons, zero video call buttons, zero screen-share icons.
  - Browser permission requests invoke **strictly** `navigator.mediaDevices.getUserMedia({ audio: true, video: false })`.
  - Incoming ordinary `.mp4`/`.webm` chat file attachments render strictly as downloadable/embedded media attachment players inside message threads—never live RTC streams.

---

## 6. Future React Native + Expo Parity Plan

- Shared TypeScript package boundaries (`packages/core-protocol`, `packages/api-client`, `packages/crypto-interface`) planned from Phase 02 onward so Web (Vite) and future Mobile (React Native `0.89.0` + Expo `58.0.0` Dev Client) share WebSocket state machines, DTO contracts, and E2EE interfaces while swapping only storage (`IndexedDB` $\leftrightarrow$ `expo-sqlite` + `expo-secure-store`) and audio transport (`livekit-client` $\leftrightarrow$ `@livekit/react-native`).
