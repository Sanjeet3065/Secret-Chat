# Frontend Foundation Architecture — Privacy Messaging Platform

**Document ID:** `FE-FOUND-001`  
**Phase:** `PHASE 02 — UI/UX Design & Frontend Foundation`

---

## 1. Technology Stack & Verified Versions

| Package | Version | Role | Justification |
|---|---|---|---|
| `react` / `react-dom` | `^19.3.1` | Core UI runtime | Approved fixed stack |
| `react-router` | `^8.5.4` | Client-side routing | Lightweight route tree with React 19 support (`BrowserRouter`, `Routes`, `NotFound`) |
| `lucide-react` | `^1.90.0` | Iconography | Tree-shakable crisp vector icons matching `1.75px` stroke discipline |
| `vite` | `^8.4.2` | Build & dev server | Approved fixed stack |
| `@vitejs/plugin-react` | `^6.3.1` | React JSX / Fast Refresh | Official Vite 8 React plugin |
| `tailwindcss` / `@tailwindcss/vite` | `^4.3.5` | Styling system | CSS-first Tailwind v4 integration |
| `typescript` | `~6.0.3` | Static typing | Strict TS (`<6.1.0` matches `typescript-eslint 8.75.0` peer constraint) |
| `eslint` / `typescript-eslint` | `^10.16.0` / `^8.75.0` | Linting | Strict type-aware & React hook linting |
| `vitest` / `@testing-library/react` / `axe-core` | `^5.1.2` / `^16.3.3` / `^4.14.1` | Unit & accessibility tests | Deterministic component & WCAG checks |

---

## 2. Directory & Module Architecture

```text
src/
├── app/
│   ├── App.tsx                  # Root providers (ErrorBoundary, Theme, Toast, Router)
│   ├── routes.tsx               # Lazy-loaded route definitions & NotFound fallback
│   └── layouts/
│       └── AppShell.tsx         # Responsive Desktop/Tablet/Mobile workspace frame
├── components/
│   ├── ui/                      # Complete reusable design system components
│   └── feedback/                # ErrorBoundary, LoadingScreen, SkipLink
├── context/
│   ├── ThemeContext.tsx         # Light / Dark / System theme state + localStorage sync
│   └── ToastContext.tsx         # Accessible ARIA-live toast queue manager
├── modules/                     # Clean modular boundaries for Phase 03–11 expansion
│   ├── auth/                    # Authentication boundary placeholder (Phase 03)
│   ├── chats/                   # Personal 1:1 chats foundation (Phase 05)
│   ├── contacts/                # Contacts & consent discovery foundation (Phase 06)
│   ├── groups/                  # Groups + strict display_name roster foundation (Phase 06)
│   ├── media/                   # Media attachment interface contracts (Phase 07)
│   ├── calls/                   # Audio-only calling foundation (Phases 08–09)
│   ├── notifications/           # Privacy-safe notification foundation (Phase 11)
│   ├── privacy/                 # Privacy controls & anti-harassment UI foundation (Phase 10)
│   └── settings/                # Working theme, readability, motion & reset UI settings
├── styles/
│   ├── tokens.css               # Complete Light/Dark CSS variables & motion rules
│   └── index.css                # Tailwind v4 @import + @theme mapping + base reset
└── test/
    ├── setup.ts                 # Testing Library + jsdom matchMedia setup
    └── *.test.tsx               # Unit, privacy-UI, responsive, and axe accessibility suites
```

---

## 3. Architectural & Performance Decisions

1. **Lazy Route Code-Splitting:** Every feature module route uses `React.lazy()` wrapped in `<Suspense fallback={<WorkspaceSkeleton />}>`, keeping initial shell hydration fast.
2. **Zero Unnecessary State Libraries:** Theme and Toast contexts use memoized providers and isolated state slices so toggling a toast or changing route search state does not re-render static shell chrome.
3. **CSP & Future E2EE Readiness:** Zero inline scripts (`<script>` module entry only), zero `dangerouslySetInnerHTML`, zero service-role or secret environment variables.
4. **Strict Phase 02 Boundary:** Module folders establish clean TypeScript types, UI boundaries, and honest local UI interactions without introducing Supabase Auth, Django API calls, WebSockets, LiveKit, or cryptography code.
