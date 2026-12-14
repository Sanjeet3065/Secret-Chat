# Performance Architecture, Targets & Verification Methodology

**Document ID:** `PERF-ARCH-001`  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
**Important Disclaimer:** All metrics below are **engineering targets** to be verified via structured load & synthetic testing in Phase 12—NOT claimed benchmarks achieved during Phase 01 planning.

---

## 1. Realistic Benchmark & Test Environment Definition

Because network geography dominates real-time latency, all Phase 12 target measurements MUST be evaluated under explicitly defined baseline conditions rather than ungrounded local-loopback assumptions:

- **Deployment Co-Location:** Render (Backend ASGI), Supabase (PostgreSQL), Upstash (Redis), and LiveKit Cloud SFU provisioned in the **same geographic cloud region** (e.g., `us-east-1` Virginia or `eu-central-1` Frankfurt or `ap-southeast-1` Singapore) to keep intra-cloud backend hops `< 5–15 ms` RTT.
- **Client Test Locations & Network Profiles:**
  - *Baseline Broadband Profile:* Clients in same continental region (`30–60 ms` base RTT to backend edge, `50 Mbps` down / `10 Mbps` up, `0%` artificial loss).
  - *Impaired Mobile 4G Profile:* Simulated `100 ms` RTT, `2%` packet loss, `20 ms` jitter via Chrome DevTools / `tc netem` (used for reconnection and audio resilience tests).
- **Instance Baseline (Critical Note on Free vs. Paid Tiers):**
  - Performance targets assume an **always-on ASGI instance** (Render Starter `$7/mo`, 0.5 vCPU / 512 MB RAM minimum—because Render Free Tier introduces 30–60s cold-start delays after 15 min inactivity, failing latency targets during cold wakeups!).
- **Concurrency & Workload:**
  - *Baseline Test Load:* `100` concurrent active WebSocket connections (`10` active 1:1 chats + `5` active 10-person groups) sending sustained `20 msg/sec` total across payload sizes of `512 B–2 KB` E2EE ciphertext, plus `5` concurrent audio rooms (`10` audio participants).
  - *Stress Load:* Burst ramp to `500` concurrent WebSocket connections to detect connection pool, Redis command, or event-loop saturation before launch.

---

## 2. Engineering Performance Targets & Measurement Plans

### Target 1: Message Delivery Latency (`p95 <= 300 ms`)
- **Definition:** Elapsed wall-clock time from Sender Client WebSocket `msg.send` transmission to Recipient Client WebSocket `msg.new` frame arrival (measured via synchronized synthetic test harnesses like k6 / Playwright multi-client clocks on NTP-synced hosts).
- **Success Criteria:** `p95 <= 300 ms` and `p99 <= 600 ms` over a 10-minute sustained test run under the Baseline Broadband Profile.
- **Failure Conditions:** `p95 > 300 ms`, queue growth > 500 ms inside `channels_redis`, or worker CPU > 85%.
- **Optimization Strategy:** Keep JWT & membership checks cached in Upstash/worker memory; single atomic SQL statement (`UPDATE conversations ...` + `INSERT INTO messages ...` via CTE or stored transaction) per message; zero REST round trips; same-region Render + Supabase + Upstash co-location.

### Target 2: Message Acknowledgement Latency (`p95 <= 300 ms`)
- **Definition:** Elapsed time from Sender Client WebSocket `msg.send` transmission to receipt of server `msg.ack` (`status: "sent"`) confirming PostgreSQL commit.
- **Success Criteria:** `p95 <= 300 ms` under Baseline Broadband Profile; **0%** unacknowledged silent drops.
- **Failure Conditions:** `p95 > 300 ms` or DB transaction lock contention on `conversations.last_seq`.
- **Optimization Strategy:** Keep transaction scope tiny (no external Redis/HTTP network calls inside the PostgreSQL `BEGIN ... COMMIT` block!); use `psycopg` 3 connection pool (`AsyncConnectionPool`) so TCP/TLS DB handshake overhead is zero per message.

### Target 3: Audio Call Connection Time (`p95 <= 3 seconds`)
- **Definition:** Elapsed time from user tapping "Call" (or "Accept") to LiveKit WebRTC `ConnectionState.Connected` + first remote Opus audio track subscribed.
- **Success Criteria:** `p95 <= 3.0 s` on Baseline Broadband; `p95 <= 5.0 s` on Impaired 4G Profile.
- **Failure Conditions:** `> 3.0 s` on baseline, ICE candidate gathering stalls, or TURN relay timeouts.
- **Optimization Strategy:** Pre-fetch `livekit-client` JS chunk lazily after idle boot; mint LiveKit JWT synchronously inside `POST /api/v1/calls/` (zero extra token round trip for caller); trigger client WebRTC ICE connect immediately upon receiving `call.incoming` / `call.accept` without waiting for secondary REST polling.

### Target 4: Zero Acknowledged-Message Loss
- **Definition:** `100%` of messages for which the sender received `msg.ack` MUST be readable by all intended active recipients (even if recipients were offline, mid-reconnect, or across multiple devices).
- **Success Criteria:** Synthetic chaos test (killing WebSocket connections mid-burst, restarting ASGI worker once) yields `0` lost acknowledged messages out of `5,000` sent messages after reconnect sync.
- **Failure Conditions:** Any `msg.ack` received by sender whose `seq_num` is absent from PostgreSQL or unreachable via cursor backfill.
- **Optimization Strategy:** Commit PostgreSQL transaction strictly *before* emitting `msg.ack`; idempotent `(conversation_id, sender_device_id, client_msg_id)` retry; deterministic `after_seq` gap backfill on WS reconnect.

### Target 5: Automatic Reconnection
- **Definition:** Client recovers WebSocket session and fetches missed deltas automatically after transient network drop or server deploy without user page reload.
- **Success Criteria:** Recovery completes within `<= 5 seconds` after network restoration with `0` duplicate UI messages.
- **Failure Conditions:** Unbounded reconnect loops (thundering herd), lost pending outbox items, or stuck "Connecting..." state.
- **Optimization Strategy:** Exponential backoff with full jitter, browser `online`/`visibilitychange` event fast-retry, and in-band `auth.refresh` before JWT expiry.

### Target 6: Minimize Audio Interruptions
- **Definition:** Packet loss concealment, jitter resilience, and seamless network interface handoffs during calls.
- **Success Criteria:** Intelligible speech with `< 2%` unrecovered audio drop rate under `10%` simulated packet loss (non-E2EE RED+FEC) and resilient recovery under `5%` packet loss (E2EE Opus FEC) + clean ICE restart on Wi-Fi/LTE switch.
- **Optimization Strategy:** Audio-only RTP streams (zero video bandwidth competition), Opus DTX + FEC, LiveKit adaptive bitrate, and clear "Reconnecting audio..." UX banner during ICE restarts.

### Target 7: Responsive Frontend Interaction
- **Definition:** UI interaction-to-next-paint (`INP <= 100 ms`), 60 FPS scroll in 10,000-message threads, bounded client heap growth.
- **Success Criteria:** Lighthouse/DevTools Performance trace confirms zero long main-thread tasks `> 50 ms` during message bursts or E2EE decryption.
- **Failure Conditions:** Main-thread stalls during E2EE WASM crypto, full list re-renders on typing events, or DOM node bloat.
- **Optimization Strategy:** Virtualized timelines (`@tanstack/react-virtual`), Web Worker crypto offloading, normalized store subscriptions, lazy feature splitting.

---

## 3. High-Performance Backend Engineering Blueprint

### 3.1 Async vs. Sync Boundary Discipline
- **100% Non-Blocking WebSocket Event Loop:** `AsyncJsonWebsocketConsumer` MUST NEVER execute synchronous Django ORM calls directly, synchronous `requests`, or CPU-heavy bcrypt/PBKDF2 work on the asyncio loop. Use Django's native async ORM (`aget`, `acreate`, `aupdate`) or explicit `database_sync_to_async` / `psycopg` `AsyncConnectionPool` exclusively for DB ops, and `redis.asyncio` (`channels_redis`) for Redis ops.
- **DRF REST Path:** Because DRF `3.18.3` internals are synchronous, DRF views run inside ASGI's bounded `anyio`/threadpool executor while database connections reuse `psycopg` pooling (`CONN_MAX_AGE` / `psycopg_pool`) via Supavisor.
- **Transaction Scope Minimization:** Hold PostgreSQL row locks (`UPDATE conversations SET last_seq = last_seq + 1`) only for the microsecond needed to insert the message row—never perform Upstash network calls, LiveKit HTTP calls, or Supabase Storage HTTP calls inside an open SQL transaction.

### 3.2 Connection Pooling & Supavisor Strategy
- Supabase Micro compute provides **60 direct** and **200 Supavisor pooled** connections.
- **ASGI + DRF Configuration:** Use Supavisor **Transaction Mode (`port 6543`)** for high-concurrency REST endpoints (configuring `DISABLE_SERVER_SIDE_CURSORS = True` and disabling psycopg3 prepared statements `prepare_threshold = None` to prevent prepared-statement collisions!), OR bounded **Session Mode (`port 5432`)** pools sized strictly to `max_pool_size <= 20` per Render instance so multiple autoscaled workers never exhaust the 200-connection ceiling.

### 3.3 Caching & Rate Limiting Strategy (Upstash Command Budget Aware)
- **Local Process Cache + Upstash Two-Tier Cache:** Cache Supabase JWKS public keys in-process (10 min TTL) backed by Redis so per-message/per-API JWT checks consume **zero** Upstash Redis commands on warm workers!
- **Membership Cache:** Cache small conversation membership sets in-process briefly (or Upstash short TTL with explicit invalidation on member add/remove/block) to avoid hitting PostgreSQL on every typing event.
- **Sliding-Window Rate Limiters (Upstash Redis):** Protect OTP/auth endpoints, name search (`15 req/min`), message bursts (`30 msg/10s` per user), and call invites (`5/min`).

### 3.4 Graceful Shutdown & Health Endpoints
- **Probes:**
  - `GET /healthz`: Fast process liveness check (`200 OK`, no external dependencies).
  - `GET /readyz`: Verifies PostgreSQL (`SELECT 1`) and Upstash (`PING`) connectivity before Render routes traffic during zero-downtime deploys.
- **Graceful `SIGTERM` Drain:** On Render rolling deploy, Uvicorn stops accepting new connections, signals active WebSocket consumers to send close frame `1012` ("Service Restart") so clients reconnect immediately with jittered backoff to the healthy new container!

---

## 4. Privacy-Safe Observability & Alerting

### 4.1 Metrics Collected (Zero PII / Zero Content)
- **Messaging:** `ws_active_connections`, `ws_auth_failures_total`, `msg_persist_duration_ms` (p50/p95/p99), `msg_e2e_delivery_ms` (synthetic probe), `channels_redis_latency_ms`.
- **Database & Redis:** `db_pool_active_connections`, `db_query_duration_ms`, `upstash_daily_command_count`, `upstash_error_rate`.
- **Calling:** `livekit_token_mint_duration_ms`, `call_setup_duration_ms` (client telemetry anonymized), `call_disconnect_rate`, `webrtc_packet_loss_pct` / `jitter_ms` (aggregated from LiveKit telemetry/webhooks without user phone/content).
- **Resources:** Render container RAM usage (alert before 512 MB OOM!), CPU %, HTTP 5xx rate.

### 4.2 Strictly Prohibited in Logs & Telemetry
- Plaintext messages, attachments, encryption keys, OTP codes, passwords, JWT bearer tokens, `SUPABASE_SERVICE_ROLE_KEY`, or user phone numbers MUST NEVER be logged or sent to error trackers.

### 4.3 Critical Operational Alerts
| Alert Trigger | Threshold | Action |
|---|---|---|
| Render Instance Memory High | `> 80%` of 512 MB for 5 min | Investigate worker count/pool leaks; scale RAM or limit ASGI concurrency |
| WebSocket Disconnect Spike | `> 20%` unexpected drops in 1 min | Check Render spin-down / Upstash Redis connectivity / deploy health |
| DB Connection Pool Saturation | `> 80%` pool utilization | Verify Supavisor Transaction Mode / reduce per-worker pool cap |
| Message Persist Latency Degradation | `p95 > 150 ms` for 3 min | Inspect slow queries / lock contention on `conversations` |
| Upstash Monthly Command Budget | `> 75%` of 500K Free Tier | Prune chatty typing/presence pings or upgrade to Upstash Pay-As-You-Go |
