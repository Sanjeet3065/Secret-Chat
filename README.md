# Privacy Messaging Platform — Architecture & Planning Documentation

> **Current Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
> **Phase Status:** `READY FOR OWNER REVIEW`  
> **Execution Scope:** Architecture & Planning Only (Zero application code, zero installed dependencies, zero provisioned infrastructure)

---

## 1. Executive Summary

**Privacy Messaging Platform** *(neutral working title; final brand name intentionally undecided until Owner selection)* is a production-grade, privacy-focused real-time messaging and **audio-only** calling platform engineered for low latency, zero acknowledged-message loss, strict phone-number isolation, minimal group member exposure, end-to-end encrypted (E2EE) communications, and multi-device synchronization across web and future mobile (React Native / Expo) clients.

This repository currently contains the complete **Phase 01** engineering specification and system architecture documentation suite. **No application code has been written and no external cloud services have been provisioned**, strictly adhering to Phase 01 execution boundaries.

---

## 2. Core Architectural Pillars

1. **High-Performance Real-Time Messaging:** Persistent WebSockets (`wss://`) via **Django Channels (`4.3.2`)** over ASGI (**Uvicorn `0.55.0`** / Daphne `4.2.3`) backed by **Upstash Redis (`channels-redis 4.3.0`)** and **Supabase PostgreSQL**, avoiding REST round trips for chat delivery and enforcing sequence-ordered, idempotent persistence before acknowledgement.
2. **Audio-Only Real-Time Calling (Zero Video):** Direct client-to-SFU WebRTC transport via **LiveKit Cloud** (`livekit-client 2.26.3`, `@livekit/react-native 3.0.0`, `livekit-api 2.0.1`) using the Opus audio codec, ICE/STUN/TURN connectivity, and SFU-enforced `TrackSource.MICROPHONE`-only grants. Video calling, camera access, and screen sharing are strictly excluded across all phases.
3. **Strict Phone-Number Privacy:** Phone numbers live exclusively inside protected **Supabase Auth** (`auth.users`) and blind-hashed server-only lookup storage. Phone numbers are never exposed in profiles, chats, groups, contact discovery, REST serializers, WebSocket payloads, push notifications, storage paths, analytics, or logs.
4. **Strict Group Member List Privacy:** Ordinary group roster APIs and WebSocket roster events expose **only member display names**—with zero photos, avatars, role badges, usernames, `@handles`, contact details, or internal user IDs/references.
5. **End-to-End Encryption (E2EE):** Client-side cryptographic design ensuring the server stores and relays only opaque ciphertext envelopes and client-encrypted attachment blobs, preventing server access to plaintext messages or media.
6. **Exact Five-Service Deployment Topology:** Hosted exclusively on **Vercel** (Frontend SPA), **Render** (Django/ASGI Backend), **Supabase** (PostgreSQL, Auth, Storage), **Upstash** (Serverless Redis), and **LiveKit Cloud** (Audio SFU).

---

## 3. Approved Fixed Technology Stack

| Layer | Mandatory Technology | Researched Target Version |
|---|---|---|
| **Web Frontend** | React + TypeScript + Vite + Tailwind CSS | React `19.3.1`, Vite `8.4.2`, Tailwind CSS `4.3.5` (`@tailwindcss/vite`), TS `~5.8`/`~6.x` (see [Technology Research](docs/TECHNOLOGY_RESEARCH.md)) |
| **Backend Core** | Python + Django + Django REST Framework | Python `3.12+`–`3.14`, Django `5.2 LTS` (or `6.1.x`), DRF `3.18.3`, `psycopg 3.3.9` |
| **Real-Time** | Django Channels + WebSockets + ASGI | `channels 4.3.2`, `channels-redis 4.3.0`, `uvicorn 0.55.0` / `daphne 4.2.3` |
| **Database / Auth / Storage** | Supabase PostgreSQL, Auth, Storage | `@supabase/supabase-js 2.120.0`, `PyJWT 2.15.1` (JWKS `ES256`/`RS256`) |
| **Redis** | Upstash Redis | `redis 8.2.0` (`rediss://` TLS) |
| **Audio Calling** | LiveKit Cloud + WebRTC | `livekit-client 2.26.3`, `@livekit/components-react 2.9.26`, `livekit-api 2.0.1` |
| **Future Mobile** | React Native + Expo | `react-native 0.89.0`, `expo 58.0.0`, `@livekit/react-native 3.0.0` (Expo Dev Client required) |

---

## 4. Documentation Index

| Document | Purpose |
|---|---|
| [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md) | Product vision, identity boundaries, core capabilities, and architectural goals |
| [docs/REQUIREMENTS_SPECIFICATION.md](docs/REQUIREMENTS_SPECIFICATION.md) | Complete functional, non-functional, privacy, security, and exclusion requirements |
| [docs/SYSTEM_ARCHITECTURE.md](docs/SYSTEM_ARCHITECTURE.md) | High-level logical/physical architecture, component boundaries, and data flows |
| [docs/FRONTEND_ARCHITECTURE.md](docs/FRONTEND_ARCHITECTURE.md) | Web SPA architecture, UI/UX standards, state management, rendering efficiency, and mobile parity |
| [docs/TECHNOLOGY_RESEARCH.md](docs/TECHNOLOGY_RESEARCH.md) | Verified package versions, compatibility matrices, sync/async boundaries, and trade-offs |
| [docs/DATABASE_DESIGN.md](docs/DATABASE_DESIGN.md) | Normalized PostgreSQL schema, indexes, RLS policies, partitioning, and E2EE boundaries |
| [docs/AUTHENTICATION_SECURITY.md](docs/AUTHENTICATION_SECURITY.md) | Supabase Auth, phone OTP lifecycle, SMS provider costs, JWKS JWT validation, and session security |
| [docs/PRIVACY_REQUIREMENTS.md](docs/PRIVACY_REQUIREMENTS.md) | 8-layer phone-number isolation and strict ordinary group member list privacy enforcement |
| [docs/ENCRYPTION_ARCHITECTURE.md](docs/ENCRYPTION_ARCHITECTURE.md) | E2EE protocol analysis (Signal/Olm/Megolm/MLS), library audit, key lifecycle, and unresolved choices |
| [docs/REALTIME_MESSAGING_ARCHITECTURE.md](docs/REALTIME_MESSAGING_ARCHITECTURE.md) | WebSocket lifecycle, idempotency, ACKs, ordering, receipts, offline sync, and `channels_redis` |
| [docs/AUDIO_CALLING_ARCHITECTURE.md](docs/AUDIO_CALLING_ARCHITECTURE.md) | Audio-only LiveKit SFU architecture, ICE/STUN/TURN, Opus/RED/FEC/DTX, and E2EE audio caveats |
| [docs/PERFORMANCE_ARCHITECTURE.md](docs/PERFORMANCE_ARCHITECTURE.md) | Engineering targets, test conditions, measurement methodology, pooling, caching, and profiling |
| [docs/DEPLOYMENT_STRATEGY.md](docs/DEPLOYMENT_STRATEGY.md) | Five-service deployment design, free-tier limitations, scaling path, and observability |
| [docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md) | Exact 12-phase execution roadmap with gates, deliverables, and exit criteria |
| [docs/RISK_REGISTER.md](docs/RISK_REGISTER.md) | Technical, security, privacy, operational, and cost risks with mitigation and recovery |
| [docs/PHASE_01_ACCEPTANCE_CRITERIA.md](docs/PHASE_01_ACCEPTANCE_CRITERIA.md) | Traceable Phase 01 checklist and verification matrix |
| [docs/PHASE_01_EXECUTION_REPORT.md](docs/PHASE_01_EXECUTION_REPORT.md) | Complete Phase 01 audit, research summary, unresolved owner decisions, and review status |
| [docs/PHASE_01_AUDIT_REPORT.md](docs/PHASE_01_AUDIT_REPORT.md) | Strict Phase 01 documentation-only audit report and compliance verification |

---

## 5. Governance & Phase Gate Policy

- **Strict Sequential Gating:** Implementation begins only after the Project Owner explicitly approves `PHASE 01` and authorizes transition to `PHASE 02 — UI/UX Design & Frontend Foundation`.
- **No Unapproved Infrastructure or Paid Spend:** Creating cloud accounts, configuring paid SMS gateways, purchasing domains, or upgrading beyond free tiers requires explicit owner approval.
