# 12-Phase Development Roadmap & Phase Gate Governance

**Document ID:** `ROADMAP-001`  
**Phase Governance Rule:** Phases MUST execute in exact numerical order. Phases cannot be added, removed, merged, renamed, or reordered. **The Owner must explicitly approve each completed phase before the next phase begins.**

---

## Phase Index (Locked Structure)

1. `PHASE 01 — Requirement Analysis & System Architecture` *(Current Phase)*
2. `PHASE 02 — UI/UX Design & Frontend Foundation`
3. `PHASE 03 — Authentication & User Profile`
4. `PHASE 04 — Backend, Database & API Integration`
5. `PHASE 05 — Personal Real-Time Chat`
6. `PHASE 06 — Contacts & Group Chat`
7. `PHASE 07 — Media Sharing & File Management`
8. `PHASE 08 — Individual Audio Calling`
9. `PHASE 09 — Group Audio Calling`
10. `PHASE 10 — End-to-End Encryption & Privacy Security`
11. `PHASE 11 — Notifications, Status & Advanced Features`
12. `PHASE 12 — Complete Testing, Deployment & Final Verification`

---

## PHASE 01 — Requirement Analysis & System Architecture
- **Objectives:** Establish complete, contradiction-free technical specifications, research stack compatibility/versions, design normalized DB/E2EE/realtime/audio/privacy architectures, and define measurable targets and risks.
- **Scope:** Architecture, research, and planning documentation only. Zero code, zero package installs, zero cloud provisioning.
- **Technical Dependencies:** Owner requirements specification.
- **Implementation Tasks:** Workspace inspection; live documentation/package research; author 17+ architecture documents; compile Phase 01 acceptance matrix & execution report.
- **Security Requirements:** Define 8-layer phone-number isolation, strict group roster privacy, JWKS validation, zero-plaintext server storage, and audio-only SFU constraints.
- **Performance Requirements:** Define targets (p95 ≤ 300ms chat/ACK, p95 ≤ 3s call connect, 0 ack-message loss), test profiles, and optimization architecture.
- **Testing Strategy:** Cross-document consistency review, requirement traceability audit, restriction compliance verification.
- **Acceptance Criteria:** All required docs created, consistent, unverified decisions explicitly flagged, zero forbidden artifacts created.
- **Exit Criteria:** Owner reviews `PHASE_01_EXECUTION_REPORT.md`, resolves Phase 02+ decisions, and gives explicit approval.
- **Deliverables:** `README.md` + `docs/*.md` architecture documentation suite.

---

## PHASE 02 — UI/UX Design & Frontend Foundation
- **Objectives:** Scaffold the React + TypeScript + Vite + Tailwind CSS v4 frontend shell with responsive desktop/tablet/mobile layouts, light/dark themes, accessible design system, and state/worker foundations.
- **Scope:** Web SPA scaffold, design tokens, theme switcher, responsive 3-pane/2-pane/1-pane navigation, mocked/empty-state views, virtualized list primitives, Web Worker harness. Zero backend implementation or video UI.
- **Technical Dependencies:** Owner approval of Phase 01 + final product name/branding confirmation + TypeScript version (`~5.8`/`6.x` vs `7.0.2` lint check).
- **Implementation Tasks:** Initialize Vite React TS project; configure Tailwind v4 `@tailwindcss/vite`; build design tokens (light/dark); implement responsive app shell, accessible primitives, client router, IndexedDB adapter, and CI lint/typecheck/build scripts.
- **Security Requirements:** Strict CSP policy template, XSS-safe rendering rules, zero service-role or secret env exposure, zero video/camera UI routes.
- **Performance Requirements:** Bundle code-splitting verified; virtualized list supports 10,000 mock items at 60 FPS; light initial JS footprint.
- **Testing Strategy:** Vitest component tests, TypeScript check (`tsc --noEmit`), ESLint, axe accessibility audit across light/dark themes and desktop/tablet/mobile viewports.
- **Acceptance Criteria:** Responsive UI matches aesthetic discipline (no filler/glassmorphism/particles), accessible keyboard nav works, build passes cleanly.
- **Exit Criteria:** Owner reviews live UI foundation & approves transition to Phase 03.
- **Deliverables:** Frontend workspace scaffold, component library, theme system, CI check suite, Phase 02 Execution Report.

---

## PHASE 03 — Authentication & User Profile
- **Objectives:** Integrate Supabase Auth directly on frontend (`@supabase/supabase-js`) with password + mandatory Phone OTP registration, optional OTP sign-in, OTP password recovery, multi-device session registry, profile setup, and privacy settings.
- **Scope:** Auth UI flows, Django JWKS validation middleware (minimal auth scaffold), `private_identity_mappings`, `user_profiles`, `privacy_settings`, `devices`, `user_sessions`.
- **Technical Dependencies:** Phase 02 approval + Owner-approved Supabase Dev project + SMS test-number strategy (or approved SMS provider).
- **Implementation Tasks:** Build sign-up/OTP verify/login/forgot-password flows; implement CAPTCHA hook; build Django `PyJWKClient` auth class + `internal_user_id` mapper; build session listing/revocation and self-profile/privacy settings APIs.
- **Security Requirements:** Zero `phone` leakage in peer endpoints; `phone_hmac` server peppering; strict JWT `iss`/`aud`/`exp`/`alg` checks; session revocation checks; OTP rate limiting.
- **Performance Requirements:** Local JWKS caching (< 5ms JWT verification overhead on warm workers).
- **Testing Strategy:** Auth flow integration tests using Supabase test phone numbers, JWT tampering/expired/revoked unit tests, PII leak regex assertions on API responses.
- **Acceptance Criteria:** Complete registration, OTP login, password recovery, session revocation, and account deletion pass end-to-end with zero phone exposure.
- **Exit Criteria:** Owner approves Phase 03 security verification & execution report.
- **Deliverables:** Auth module (FE + BE auth/profile endpoints), test suite, Phase 03 Execution Report.

---

## PHASE 04 — Backend, Database & API Integration
- **Objectives:** Stand up the full normalized PostgreSQL schema on Supabase, configure ASGI (`uvicorn` + `channels` + `channels_redis` via Upstash `rediss://`), Supavisor connection pooling, core DRF endpoints, rate limiting, and health probes.
- **Scope:** Database migrations, RLS `DENY ALL` lockdown on `public.*`, ASGI routing, `/healthz` & `/readyz`, WebSocket handshake + first-frame auth + heartbeat + reconnect infrastructure, structured PII-scrubbing logging.
- **Technical Dependencies:** Phase 03 approval + Owner-approved Render, Supabase, and Upstash dev instances.
- **Implementation Tasks:** Implement all remaining core Django models/migrations; enable RLS policies; configure `psycopg` pool & Supavisor settings; implement `AuthWebsocketConsumer` with `auth.hello`/`auth.refresh`/`ping`; configure Upstash sliding-window rate limits; set up `drf-spectacular` OpenAPI docs.
- **Security Requirements:** RLS verified blocking direct PostgREST access; WebSocket rejects unauthenticated sockets within 5s (`4401`); log scrubber tested against synthetic tokens/phones.
- **Performance Requirements:** `/readyz` checks DB + Redis cleanly; zero blocking sync I/O inside async WebSocket consumers; graceful `SIGTERM` drain (`1012`).
- **Testing Strategy:** Migration checks, RLS bypass attempt tests, ASGI WebSocket concurrency & reconnect integration tests, OpenAPI contract checks.
- **Acceptance Criteria:** All tables, indexes, RLS rules, WS auth handshake, and Redis channel layer pass integration tests across 2+ worker processes.
- **Exit Criteria:** Owner approves Phase 04 backend foundation & execution report.
- **Deliverables:** Django/Channels backend codebase, SQL migrations, OpenAPI schema, Phase 04 Execution Report.

---

## PHASE 05 — Personal Real-Time Chat
- **Objectives:** Implement complete 1:1 personal real-time messaging over persistent WebSockets with sequence ordering, idempotent commit-before-ACK, receipts, typing, replies, edits, deletes, reactions, search, pinning/archiving/starring, disappearing messages, and offline/multi-device sync.
- **Scope:** 1:1 messaging protocol (initially structured envelope carrying plaintext/transport-encrypted payload cleanly behind the `CryptoProvider` abstraction prior to Phase 10 full E2EE swap, OR cleartext-over-TLS clearly labeled pre-Phase-10 staging envelope—never claiming E2EE until Phase 10!).
- **Technical Dependencies:** Phase 04 approval.
- **Implementation Tasks:** Implement `conversations`, `conversation_members`, `messages`, `message_receipts`, `reactions`, `starred_messages`; implement atomic `seq_num` + `(conversation_id, sender_device_id, client_msg_id)` idempotency; build client IndexedDB outbox queue, gap backfill (`after_seq`), pagination (`before_seq`), typing TTL keys, disappearing reaper, and virtualized thread UI.
- **Security Requirements:** Block check & membership validation before every send/read; strict privacy setting enforcement on read receipts and last-seen.
- **Performance Requirements:** Measure 1:1 message ACK and delivery latency under staging profile; zero duplicate or lost acknowledged messages during forced WS disconnects.
- **Testing Strategy:** Multi-client Playwright + WebSocket chaos/disconnect tests, idempotency replay tests, cursor pagination edge tests.
- **Acceptance Criteria:** All 1:1 features work across multi-device tabs with deterministic ordering and zero message loss on offline reconnect.
- **Exit Criteria:** Owner approves Phase 05 execution report.
- **Deliverables:** 1:1 messaging backend + frontend + test suite + Phase 05 Execution Report.

---

## PHASE 06 — Contacts & Group Chat
- **Objectives:** Implement privacy-preserving contacts/discovery and full group messaging with strict display-name-only ordinary group member lists.
- **Scope:** Display-name search, duplicate-name handling, contact requests (accept/reject), private local nicknames, block/report, revocable invite links/QR codes, group creation, admin/member roles, join approval, restrict-who-can-add, leave/delete/admin transfer, and group chat flows.
- **Technical Dependencies:** Phase 05 approval.
- **Implementation Tasks:** Build discovery/contact/block/report endpoints and UI; build group CRUD, invite token hashing, join approval queue, `OrdinaryGroupMemberSerializer` (display names only, sorted alphabetically), separate `AdminGroupMemberViewSet` (`group_scoped_handle`), and WebSocket group fan-out.
- **Security Requirements:** Enforce strict `[{ "display_name": "..." }]` payload on ordinary group roster API & WS events; `403` on non-admin access to admin routes; anti-scraping search rate limits; blocking severs all contact/group/call interactions.
- **Performance Requirements:** Group fan-out tested up to target group sizes; Upstash Redis command budget monitored.
- **Testing Strategy:** Automated API/WS payload inspection tests verifying zero IDs/photos/roles/phones leak to ordinary group members; RBAC privilege escalation tests.
- **Acceptance Criteria:** Complete contacts & group lifecycle passes functional, RBAC, and strict member-privacy assertions.
- **Exit Criteria:** Owner approves Phase 06 execution report.
- **Deliverables:** Contacts & Group modules (FE + BE), privacy regression test suite, Phase 06 Execution Report.

---

## PHASE 07 — Media Sharing & File Management
- **Objectives:** Implement secure sharing for images, ordinary video file attachments, PDFs, documents, audio files, and recorded voice messages using private Supabase Storage buckets and short-lived signed URLs.
- **Scope:** Client file validation, audio voice recorder, upload/download progress bars, file previews, server-minted signed upload/download URLs, MIME/size enforcement, retention/orphan cleanup. (Note: Client-side attachment encryption integrates cleanly with Phase 10 `CryptoProvider` or activates directly if Phase 10 symmetric CEK wrapper is enabled early).
- **Technical Dependencies:** Phase 06 approval + Owner-approved Supabase Storage private bucket setup.
- **Implementation Tasks:** Build `/api/v1/media/presign-upload/` & `/presign-download/`; configure `storage.objects` RLS; build voice note recorder (microphone only—zero video recording!); build direct XHR progress uploader, safe MIME previewers, and orphan blob reaper.
- **Security Requirements:** No public bucket URLs; membership verified before minting 60–300s signed URLs; strict MIME allowlist + magic-byte checks + 25 MB default cap (<= 50 MB Supabase Free limit); active XSS isolation on downloadable documents (`Content-Disposition: attachment`).
- **Performance Requirements:** Zero media bytes pass through Render Django workers; progress stays smooth without UI thread blocking.
- **Testing Strategy:** Unauthorized download tests (non-member receives `403`), oversized/disallowed MIME rejection tests, orphan cleanup tests.
- **Acceptance Criteria:** Images, ordinary video attachments, PDFs, docs, audio, and voice messages upload/preview/download securely across 1:1 and groups.
- **Exit Criteria:** Owner approves Phase 07 execution report.
- **Deliverables:** Media upload/download pipeline, voice recorder, storage RLS policies, Phase 07 Execution Report.

---

## PHASE 08 — Individual Audio Calling
- **Objectives:** Deliver low-latency 1:1 audio-only calling via LiveKit Cloud SFU with full call signaling, controls, history, missed calls, and automatic reconnection.
- **Scope:** `audio_calls` (`media_mode='audio_only'`), `call_participants`, Django LiveKit `AccessToken` minting (`TrackSource.MICROPHONE` only), WebSocket ring/accept/reject/end signaling, LiveKit webhook handler, UI call bar/overlay, call history log. Strictly zero video/camera/screen-share.
- **Technical Dependencies:** Phase 07 approval + Owner-approved LiveKit Cloud Build project.
- **Implementation Tasks:** Integrate `livekit-api` on Render; enforce `TrackSource.MICROPHONE` grant; implement 35s ring timeout $\to$ missed call state; integrate `livekit-client` (lazy-loaded) with mic mute/unmute, audio output selector, and ICE reconnection UX; add LiveKit webhook reconciliation.
- **Security Requirements:** Short-lived (90s) LiveKit JWT; block checks before ringing; webhook signature validation; impossible to publish video tracks even from tampered client.
- **Performance Requirements:** Measure audio call setup latency (`p95 <= 3s` under baseline) and recovery under simulated packet loss.
- **Testing Strategy:** Two-browser live call integration tests, rejected/missed/busy state transitions, network drop ICE recovery test, forged-video-grant rejection test.
- **Acceptance Criteria:** Reliable 1:1 audio calls connect, mute, switch devices, handle misses, and clean up cleanly.
- **Exit Criteria:** Owner approves Phase 08 execution report.
- **Deliverables:** 1:1 audio call backend + LiveKit integration + call UI + Phase 08 Execution Report.

---

## PHASE 09 — Group Audio Calling
- **Objectives:** Extend audio-only calling cleanly to multi-participant groups with active speaker indication, participant audio controls, join-existing-call flow, network quality indicators, and SFU room cleanup.
- **Scope:** Group call initiation/join/leave, active speaker highlighting (respecting ordinary member display-name privacy!), participant roster privacy inside call UI, adaptive audio bitrate/DTX, call capacity caps, and graceful handling of late joiners/dropouts.
- **Technical Dependencies:** Phase 08 approval.
- **Implementation Tasks:** Extend `audio_calls` (`call_scope='group'`); allow active group members to join ongoing group audio rooms; implement LiveKit active-speaker & connection-quality events; enforce max group call cap; ensure group call participant list displays ONLY member `display_name` (never photos/roles/phones!).
- **Security Requirements:** Removed/left group members lose join eligibility immediately and active room participants are evicted via LiveKit `remove_participant` server API upon group removal!
- **Performance Requirements:** Multi-participant audio clarity without audio clipping or UI jitter; LiveKit Free-tier participant-minute guardrails documented.
- **Testing Strategy:** Multi-participant (3–10 client) group audio test, group-member-removal mid-call eviction test, network degradation test.
- **Acceptance Criteria:** Group audio calls support concurrent speakers, dynamic joins/leaves, strict member privacy, and reliable eviction on removal.
- **Exit Criteria:** Owner approves Phase 09 execution report.
- **Deliverables:** Group audio calling features, eviction hooks, test suite, Phase 09 Execution Report.

---

## PHASE 10 — End-to-End Encryption & Privacy Security
- **Objectives:** Activate full client-side End-to-End Encryption for messages, group chats, encrypted media attachments, and client-side E2EE audio calls (plus key verification, backup/recovery, and hard security audit).
- **Scope:** Finalized E2EE crypto engine (`OpenMLS` or `vodozemac` WASM Worker, per Owner decision), device key bundles (`encryption_keys`, `device_key_records`), multi-device fan-out, group key epoch rotation on member change, client-side attachment AES-GCM encryption, LiveKit `ExternalE2EEKeyProvider` with anti-downgrade check, Safety Numbers / QR verification, and optional encrypted key backup.
- **Technical Dependencies:** Phase 09 approval + **Owner decision on E2EE cryptographic engine (`OpenMLS` vs `vodozemac` vs `libsignal`) and key backup policy**.
- **Implementation Tasks:** Build WASM Crypto Worker; implement prekey upload & automatic OTPK replenishment; migrate messaging & attachment pipelines to strict E2EE envelopes; enforce mandatory group epoch rotation on leave/remove; enable LiveKit client-side E2EE audio with capability check blocking silent downgrade; build Safety Number UI & optional encrypted backup flow.
- **Security Requirements:** Zero plaintext stored in PostgreSQL or transmitted to Django/Supabase/Upstash; security verification against MITM key swap, replay, prekey exhaustion, and silent audio E2EE downgrade; independent security review checklist.
- **Performance Requirements:** Crypto Worker keeps main UI thread `< 50 ms` tasks; verify E2EE audio quality without RED (`Opus FEC` active).
- **Testing Strategy:** Cryptographic test vectors, forward-secrecy/post-removal decryption failure tests (removed user cannot decrypt post-removal ciphertexts), server DB plaintext inspection (confirming zero readable bodies), unsupported-browser downgrade-block test.
- **Acceptance Criteria:** All messages, media, and supported audio calls are verified end-to-end encrypted; removed members locked out; key verification works.
- **Exit Criteria:** Owner approves Phase 10 security audit & execution report.
- **Deliverables:** Production E2EE Crypto Worker, key management APIs, LiveKit E2EE integration, security audit report, Phase 10 Execution Report.

---

## PHASE 11 — Notifications, Status & Advanced Features
- **Objectives:** Implement 24-hour expiring Status updates (text & encrypted image) with audience privacy & viewer tracking, privacy-safe Web Push (VAPID) notifications, notification preferences, and advanced multi-device/UX refinements.
- **Scope:** `status_updates`, `status_viewers`, `notifications`, `push_subscriptions`, Service Worker Web Push handler, granular status/notification mute settings, disappearing message & status expiry sweepers.
- **Technical Dependencies:** Phase 10 approval.
- **Implementation Tasks:** Implement status composer, encrypted image status upload, audience ACL enforcement (`all_contacts`, `except_list`, `only_list`), viewer list tracking; implement VAPID Web Push subscription API & Render dispatcher honoring conversation/global mute settings; add automated 24h status purge & disappearing message cleanup jobs.
- **Security Requirements:** Push notifications contain ZERO plaintext message content and ZERO phone numbers by default; status ACLs enforced server-side; expired statuses & media purged reliably.
- **Performance Requirements:** Push fan-out runs asynchronously off the WebSocket critical path; Service Worker handles background notifications cleanly.
- **Testing Strategy:** Status audience isolation tests (excluded user cannot view), 24h expiry purge tests, mute suppression tests, push payload PII check.
- **Acceptance Criteria:** Status updates, viewer tracking, privacy controls, and privacy-safe push notifications work across desktop & mobile browsers.
- **Exit Criteria:** Owner approves Phase 11 execution report.
- **Deliverables:** Status system, Web Push VAPID engine, automated expiry sweepers, Phase 11 Execution Report.

---

## PHASE 12 — Complete Testing, Deployment & Final Verification
- **Objectives:** Execute full end-to-end regression testing, load/latency benchmarking against all Phase 01 engineering targets, security/privacy penetration verification, production deployment on the 5 approved services, observability setup, and future mobile readiness handoff.
- **Scope:** Automated E2E suite, k6/Playwright latency & zero-message-loss chaos benchmarks, LiveKit audio quality measurements, security & privacy audit, production deployment (Vercel + Render + Supabase + Upstash + LiveKit Cloud), alerting dashboards, runbooks, and React Native/Expo handoff spec.
- **Technical Dependencies:** Phase 11 approval + Owner approval for production tiers (Render Starter Always-On, Supabase Pro, Vercel Pro if commercial, Upstash PAYG/Fixed, live SMS gateway funding).
- **Implementation Tasks:** Run full test matrix; run synthetic latency/ACK/call-connect load tests under documented test topologies; run OWASP/privacy/PII-leak penetration checks; deploy production builds; verify `/healthz`/`/readyz` & alerts; publish verified Production Readiness Report.
- **Security Requirements:** All Phase 01 security & privacy invariants pass automated verification against live production staging environment; zero debug endpoints or unredacted logs.
- **Performance Requirements:** Measure and report observed p50/p95/p99 latency, ACK time, call setup time, and zero-loss chaos results honestly against Phase 01 targets.
- **Testing Strategy:** Full E2E + security + privacy + load + chaos + accessibility + cross-browser verification.
- **Acceptance Criteria:** Zero critical/high defects, verified production deployment on strictly 5 services, complete test evidence matching observed metrics.
- **Exit Criteria:** Owner signs off final production acceptance & Phase 12 Execution Report.
- **Deliverables:** Live production deployment, load/security verification reports, operations runbook, Phase 12 Final Execution Report.
