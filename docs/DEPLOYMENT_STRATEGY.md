# Deployment Strategy & Five-Service Cloud Architecture

**Document ID:** `DEPLOY-STRAT-001`  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
**Status:** Architecture plan only — ZERO accounts, services, projects, buckets, or credentials created during Phase 01.

---

## 1. Mandatory Five-Service Topology (Zero Additional Providers)

The platform runs exclusively on the following five approved services:

| # | Service | Role | Environment Strategy |
|---|---|---|---|
| 1 | **Vercel** | React + TypeScript + Vite SPA static hosting, global Edge CDN, immutable asset caching | Free Hobby for non-commercial dev; Pro required for commercial production |
| 2 | **Render** | Python Django + DRF + Django Channels ASGI web service (`uvicorn`) + optional worker | Free tier for dev smoke tests only; Starter (`$7/mo`) Always-On required for persistent WebSockets |
| 3 | **Supabase** | PostgreSQL database (Supavisor pooling), Supabase Auth (JWKS + Phone OTP), Supabase Storage (private encrypted media buckets) | Free tier for dev; Pro (`$25/mo` org) for production uptime & storage |
| 4 | **Upstash** | Serverless Redis (`rediss://` TLS) for `channels_redis`, presence/typing TTLs, and rate limiting | Free tier (500K cmds/mo) for early dev; PAYG/Fixed plan for active testing & production |
| 5 | **LiveKit Cloud** | Managed WebRTC SFU + global ICE/STUN/TURN for audio-only calls | Build Free tier (`$0`) for dev & initial validation; paid tier upon scale |

> **Push Notifications Without a 6th Provider:** Web Push notifications in Phase 11 use the open **W3C Web Push API (VAPID)** directly from Render Django (`pywebpush`) to browser push gateways (Mozilla/Chrome/Apple Web Push), requiring **zero extra hosting providers**. Future native mobile expansion (React Native / Expo) requiring APNs/FCM/Expo Push relay tokens is flagged as a future owner-approved addition only when mobile distribution begins.

---

## 2. Verified Free-Tier Limits, Operational Catch Points & Cost Path

| Service | Free Tier Quotas (Verified Dec 2026) | Critical Operational Catch Points | Upgrade Tier & Cost |
|---|---|---|---|
| **Vercel** | **Hobby (`$0`):** 100 GB Fast Data Transfer/mo, 1M serverless invocations, 200 projects. | **Strictly non-commercial use per Vercel ToS.** Exceeding quotas pauses deployments/sites until cycle reset. | **Pro** (commercial use & team features; verify current monthly seat pricing before commercial launch). |
| **Render** | **Free (`$0`):** ~0.1 vCPU, 512 MB RAM, 750 free instance hrs/mo, no persistent disk. | **Spins down after 15 min inactivity with ~1 min cold start and drops ALL active WebSockets.** Unsuitable for real-time reliability targets! | **Starter (`$7/mo`):** 0.5 vCPU, 512 MB RAM, **Always-On** (zero spin-down). |
| **Supabase** | **Free (`$0`):** 2 active projects, 500 MB DB, 1 GB File Storage (50 MB max/file), 5 GB egress, 50,000 MAUs, Micro compute (60 direct / 200 pooled connections). | **Auto-pauses after 7 days of complete inactivity.** 1 GB storage fills rapidly if unencrypted or uncleaned media accumulates. | **Pro (`$25/mo` org):** No auto-pause, 8 GB DB, 100 GB storage (500 GB+ max file cap configurable), 250 GB egress, 100,000 MAUs. |
| **Upstash** | **Free (`$0`):** 1 database, 250 MB storage, **500,000 commands/mo**, 10 GB bandwidth/mo, 10,000 cmd/sec. | `channels_redis` + frequent typing/presence heartbeats can exhaust 500K commands/mo under sustained multi-user load! | **PAYG:** `$0.20 / 100K commands`, `$0.25 / GB` storage, 200 GB free bandwidth (or Fixed from `$10/mo`). |
| **LiveKit Cloud** | **Build (`$0`):** 100 concurrent participants, 50 GB downstream bandwidth/mo (upstream unmetered), **5,000 WebRTC participant-minutes/mo**. Hard cap (fails safely rather than surprise billing). | 5,000 participant-minutes = ~41.6 hours of 1:1 calls/mo or ~8.3 hours of 10-person group calls/mo. | Paid usage plans upon Owner approval. |
| **SMS OTP Carrier** | **NOT FREE** (Test numbers free in dev only). | Requires third-party Twilio / Twilio Verify / Vonage / MessageBird / TextLocal (or Auth Hook e.g. MSG91/AWS SNS). Paid Phone *MFA* add-on on Supabase starts at `$75/mo`, whereas primary Phone OTP login is included in Supabase MAUs (you still pay carrier per-SMS fees!). | Carrier pay-as-you-go per SMS + country regulatory fees (10DLC / DLT). |

---

## 3. Upstash Free-Tier Command Conservation Architecture

To keep development and early testing comfortably inside Upstash's **500,000 commands/month** ceiling without weakening security:
1. **In-Process Caching First:** Cache JWKS keys and short-lived group membership metadata in local Python process memory (30s–600s) before hitting Upstash.
2. **Coarse Presence & Debounced Typing:** Client sends typing events at most once every 3–4 seconds; presence heartbeats piggyback on the 25s WebSocket `ping` or run at 45–60s intervals (saving ~80% of Redis writes).
3. **Batch Channel Sends:** Group message fan-out uses a single `channel_layer.group_send` per message rather than $N$ individual per-user Redis pushes whenever possible.

---

## 4. Regional Co-Location, Networking & Security Controls

- **Single Primary Region Pinning:** Provision Render Web Service, Supabase Project, Upstash Redis Database, and LiveKit Cloud Project inside the **same metro/region** (e.g., `us-east-1` / Virginia or `eu-central-1` / Frankfurt or `ap-southeast-1` / Singapore—Owner selects primary user region prior to Phase 04).
- **Transport Encryption Everywhere:**
  - Browser $\to$ Vercel: HTTPS (TLS 1.3 + HSTS).
  - Browser $\to$ Render: HTTPS + WSS (`wss://` only; reject `ws://` in production).
  - Render $\to$ Upstash: `rediss://` TLS mandatory.
  - Render $\to$ Supabase PostgreSQL: `sslmode=require` over Supavisor.
- **CORS & Security Headers:**
  - `django-cors-headers` allowlists strictly the exact Vercel production/preview origin(s)—never `*` with credentials.
  - Vercel `vercel.json` sets strict `Content-Security-Policy` (locking `connect-src` strictly to Vercel, Render `https:`/`wss:`, Supabase, and LiveKit Cloud endpoints—essential for WebCrypto E2EE XSS defense!), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.

---

## 5. Secrets Boundary & Environment Separation

| Secret | Allowed Location | Never Exposed To |
|---|---|---|
| `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`, `VITE_API_BASE_URL`, `VITE_WS_URL` | Vercel frontend build env | N/A (public client config only) |
| `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`, `UPSTASH_REDIS_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `PHONE_HMAC_PEPPER`, `VAPID_PRIVATE_KEY`, `DJANGO_SECRET_KEY` | Render encrypted environment variables | **NEVER** in Vercel, Vite `VITE_*`, git, client JS, or error logs |

- Maintain strictly isolated **Development/Staging** and **Production** projects/keys so test traffic never mixes with production user identity mappings.
- All upgrades to paid plans (Render Starter, Supabase Pro, Vercel Pro, Upstash PAYG, LiveKit paid, custom domain, live SMS provider funding) require **explicit Owner approval** before activation.
