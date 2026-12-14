# Technology Research & Compatibility Verification

**Document ID:** `TECH-RES-001`  
**Verification Date:** `2026-12-11`  
**Methodology:** All versions, features, compatibility constraints, and limits below were verified against official documentation and package registry data during Phase 01. Unverified behaviors are explicitly marked **`UNVERIFIED`**.

---

## 1. Frontend & Future Mobile Stack

| Package / Tool | Researched Version | Role | Compatibility & Engineering Findings |
|---|---|---|---|
| **React** (`react`, `react-dom`) | `19.3.1` | Web UI framework | Stable React 19 release line; compatible with Vite 8 and `@livekit/components-react`. |
| **Vite** (`vite`, `@vitejs/plugin-react`) | `8.4.2` | Web build tool & dev server | Transpiles TypeScript directly (esbuild/Oxc) without running `tsc`; natively serves Web Workers for LiveKit E2EE (`new Worker(new URL('livekit-client/e2ee-worker', import.meta.url))`). |
| **Tailwind CSS** (`tailwindcss`, `@tailwindcss/vite`) | `4.3.5` | Styling system | Tailwind v4 uses CSS-first configuration (`@import "tailwindcss";` and `@theme`) via `@tailwindcss/vite`; eliminates `tailwind.config.js` and manual PostCSS wiring. |
| **TypeScript** (`typescript`) | `7.0.2` (latest) / `~5.8–6.x` (safe lint baseline) | Static typing | **Critical Compatibility Finding:** TypeScript 7.0 is a native Go compiler (`tsc`) port lacking the legacy Node.js programmatic compiler API in initial 7.0 releases, which can break AST-dependent `typescript-eslint` rules until ecosystem bridges catch up. Also enforces strict `tsconfig.json` changes (removes `baseUrl`, `target: es5`, `node10` resolution; `types` defaults to `[]`). **Recommendation:** Target TS `~5.8`/`6.x` for ESLint/RN parity unless Phase 02 confirms `typescript-eslint` + Expo TS 7 compatibility. |
| **Supabase JS SDK** (`@supabase/supabase-js`) | `2.120.0` | Auth & Storage client | Official JS/TS SDK; handles Phone OTP, password sign-in, session refresh, and Storage signed URL uploads. |
| **LiveKit Web Client** (`livekit-client`, `@livekit/components-react`) | `2.26.3` / `2.9.26` | WebRTC audio calling | Browser audio tracks & `ExternalE2EEKeyProvider`; requires dedicated worker bundling in Vite. |
| **React Native & Expo** (`react-native`, `expo`) | `0.89.0` / `58.0.0` | Future mobile clients | **Critical Compatibility Finding:** `@livekit/react-native` (`3.0.0`) + `@livekit/react-native-webrtc` rely on native C++/iOS/Android modules and **do NOT work in Expo Go**. Mobile development MUST use **Expo Development Client (`expo-dev-client`)** with `expo prebuild` / EAS Build and `registerGlobals()`. |

---

## 2. Backend & Real-Time Stack

| Package / Tool | Researched Version | Role | Compatibility & Engineering Findings |
|---|---|---|---|
| **Python** | `3.12` / `3.13` / `3.14` | Backend runtime | Local environment observed running `Python 3.14.7`. Supported officially by Django `5.2.8+` and Django `6.x`. |
| **Django** | `5.2 LTS` (recommended) / `6.1.x` (latest) | Core web framework | **Django 5.2 LTS** (released April 2025, security support through **April 2028**) officially supports Python `3.10–3.14` (Python 3.14 added in `5.2.8`). **Recommendation:** Prefer **Django 5.2 LTS** for multi-year stability across DRF and third-party packages, or Django `6.1.x` only if Phase 04 dependencies confirm full compatibility. |
| **Django REST Framework** (`djangorestframework`) | `3.18.3` | REST API framework | **Critical Sync/Async Finding:** Core DRF `APIView`, `ViewSet`, `Serializer`, auth, and permission classes remain **synchronous-first**. Attempting raw `async def` handlers inside standard DRF views causes sync/async context friction. **Design Decision:** Use DRF for standard REST endpoints (executed cleanly in ASGI's bounded threadpool) AND use pure `async` Django views / Django Channels `AsyncJsonWebsocketConsumer` for all WebSocket and latency-critical async paths. (Community package `adrf` exists as an optional bridge if async DRF views are needed later, subject to maintenance verification in Phase 04). |
| **Django Channels** (`channels`) | `4.3.2` | WebSocket & ASGI router | Official WebSocket abstraction for Django; supports async consumers and middleware stacks. |
| **Channels Redis** (`channels-redis`) | `4.3.0` | Production channel layer | Uses `redis.asyncio` + Lua scripts (`EVAL`). **Verified with Upstash:** Requires `rediss://` TLS URI scheme. Prefer `RedisChannelLayer` over `RedisPubSubChannelLayer` for Upstash because persistent `SUBSCRIBE` connections can suffer serverless proxy idle drops. |
| **ASGI Server** (`uvicorn` / `daphne`) | `uvicorn 0.55.0` / `daphne 4.2.3` | Production ASGI runner | Both support HTTP + WebSockets cleanly on Render. `uvicorn[standard]` offers high-throughput `uvloop` / `httptools` HTTP+WS performance; `daphne` is the reference Channels server. Benchmark both in Phase 04/12. |
| **PostgreSQL Driver** (`psycopg`) | `3.3.9` (`psycopg-binary 3.3.10`) | Sync + Async DB driver | Psycopg 3 provides native async support (`AsyncConnectionPool`) alongside Django 5.2/6.x. **Supavisor Note:** Transaction Mode (`port 6543`) does **not** support prepared statements (`prepare_threshold=None` / `DISABLE_SERVER_SIDE_CURSORS=True` required). |
| **JWT & Redis Client** (`PyJWT`, `redis`, `django-cors-headers`, `drf-spectacular`) | `2.15.1`, `8.2.0`, `4.9.0`, `0.30.0` | Auth, caching, CORS, OpenAPI | `PyJWT` (`PyJWKClient`) verifies Supabase `ES256` / `RS256` tokens locally via `.well-known/jwks.json` without per-request auth calls to Supabase. |
| **LiveKit Server SDK** (`livekit-api`) | `2.0.1` | Call room & token minting | Generates short-lived `AccessToken` + `VideoGrants` restricting `can_publish_sources` to microphone only. |

---

## 3. Supabase Auth JWT Signing Finding

Supabase Auth modernized JWT signing away from legacy shared symmetric `HS256` (`JWT_SECRET`) to **asymmetric signing (`ES256` P-256 default for newer projects, or `RS256`)** exposed at:
`GET https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`

**Architectural Impact:**
- Django validates access tokens **locally in memory** using cached public keys from JWKS (10-minute refresh/cache + `kid` miss fallback), eliminating per-API or per-WS-frame network calls to Supabase Auth.
- Supports zero-downtime key rotation and avoids distributing any signing secret to backend compute nodes.

---

## 4. End-to-End Encryption (E2EE) Library Research Matrix

| Candidate | Protocol | Browser Support | React Native / Expo Support | Python Support | License | Security Audit Status | Production Verdict |
|---|---|---|---|---|---|---|---|
| **`@signalapp/libsignal-client`** | Signal (PQXDH, Double Ratchet, Sender Keys) | **No** official WASM browser build (Node N-API native addon only) | **No** out-of-the-box Hermes/Expo Go support; requires unstable community wrappers (`expo-libsignal-client`) or custom native Rust/FFI | No official server package (server only stores public prekeys anyway) | **AGPLv3** (strict network copyleft) | Battle-tested in Signal | **Blocked on Web/Expo friction + AGPLv3 copyleft risk** unless Owner accepts AGPLv3 & funds custom WASM+FFI builds |
| **`vodozemac`** (Rust) / `@matrix-org/matrix-sdk-crypto-wasm` | Olm (3DH + Double Ratchet) & Megolm (Group Ratchet) | **Yes** (official WASM via `@matrix-org/matrix-sdk-crypto-wasm`) | **Native Bridge Required** (no browser WASM in RN; requires `react-native-matrix-crypto` or custom UniFFI/Nitro Rust bridge + Expo Dev Client) | Official `python-vodozemac` exists (not needed on blind server) | **Apache 2.0** | **Audited by Least Authority** | **Strong Candidate A:** Audited Rust core, Apache 2.0, proven production ratchet |
| **`openmls`** (Rust) | IETF MLS (RFC 9420, TreeKEM $O(\log N)$ groups) | **Yes** (`wasm32-unknown-unknown` with `js` feature) | **Native Bridge Required** (Rust compiled to iOS/Android via Nitro/UniFFI + Expo Dev Client) | `openmls` Rust/Python FFI possible | **MIT** | **Audited by SRLabs** (7/8 findings including High MAC issue fixed in v0.8.1+/0.9+) | **Strong Candidate B:** Best theoretical scaling for groups ($O(\log N)$) & permissive MIT license; requires custom WASM/RN wrapper |
| **`ts-mls`** | IETF MLS (RFC 9420) | **Yes** (pure TypeScript + `@hpke/core`) | Requires WebCrypto polyfill (`react-native-quick-crypto`) on Hermes — `UNVERIFIED` full Expo 58 compatibility | N/A | **MIT** | **NOT formally third-party audited** (explicitly warned in repo security policy) | **Not Recommended for Production without Audit** |
| **`@noble/curves` + `@noble/ciphers` + `@noble/hashes`** | Primitives only (X25519, Ed25519, AES-GCM, ChaCha20, HKDF) | **Yes** (pure TS) | **Yes** (pure TS + `react-native-get-random-values` entropy polyfill) | N/A | **MIT** | Primitives audited (**Cure53, Trail of Bits, Kudelski**); custom protocol glue would be unaudited | **Use for auxiliary primitives (Safety numbers, backup key wrapping), NOT custom homegrown ratchet** |

**Explicitly Unresolved Decision (Deferred for Owner Sign-Off prior to Phase 10):** Choosing between **Candidate A (`vodozemac` Olm/Megolm)**, **Candidate B (`OpenMLS` RFC 9420)**, or **Signal `libsignal` via custom WASM/FFI (with AGPLv3 review)**, given custom WASM/RN bridge effort vs. protocol fit.

---

## 5. Audio Calling & LiveKit E2EE Research Summary

- **SFU vs. Mesh:** WebRTC mesh fails past 3–4 participants due to $O(N^2)$ client upload bandwidth. LiveKit Cloud SFU scales 1:1 and multi-party group audio cleanly with $O(1)$ upstream per speaker.
- **Codec & Resilience:** Opus dynamically adapts (24–64 kbps speech). LiveKit enables **RED (RFC 2198)** + **Opus In-Band FEC** by default (~20–30% packet loss tolerance) and supports **DTX** silence suppression.
- **Critical LiveKit E2EE Constraints Verified:**
  1. When client-side E2EE (`ExternalE2EEKeyProvider`) is enabled, LiveKit client SDKs **automatically disable RED** because the SFU cannot re-package encrypted Opus frames.
  2. Browser E2EE requires WebRTC Encoded Transform / Insertable Streams (`RTCRtpScriptTransform` supported in Chromium and Safari 15.4+, while **Firefox support has historically lagged**).
  3. **Rule:** Never silently downgrade an E2EE call to SFU-only DTLS-SRTP on an unsupported browser; detect capability pre-join and fail closed or require explicit fallback policy.
  4. **React Native:** Cannot use `livekit-client/e2ee-worker` Web Worker; must use `@livekit/react-native` `RNKeyProvider` + `RNE2EEManager` inside an Expo Dev Client build.

---

## 6. Unverified Items Registry

1. `adrf` (Async DRF) compatibility with `Django 5.2.8+` / `6.1.x` and `djangorestframework 3.18.3` — marked **`UNVERIFIED`** (architecture works cleanly without `adrf` using standard DRF sync threadpool + async Channels/Django views).
2. `ts-mls` runtime stability under React Native `0.89.0` Hermes + Expo `58.0.0` — marked **`UNVERIFIED`** (not recommended anyway due to lack of independent security audit).
3. `typescript 7.0.2` full plugin compatibility with `eslint` / `typescript-eslint` and Expo `58.0.0` tooling — marked **`UNVERIFIED`**; Phase 02 will verify exact `typescript` minor version (`5.8`/`6.x` vs `7.0.2`) before installation.
4. Exact regional SMS carrier rates for the Owner's target country (Twilio / Vonage / MessageBird / MSG91) — marked **`UNVERIFIED`** pending Owner target market & provider selection.
