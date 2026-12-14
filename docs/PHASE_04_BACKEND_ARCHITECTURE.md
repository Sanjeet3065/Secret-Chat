# PHASE 04 — Backend Architecture

**Phase:** `PHASE 04 — Backend, Database & API Integration`  
**Document ID:** `PHASE-04-BACKEND-ARCH`  
**Runtime Stack:** Python `3.14.7`, Django `5.2.20` (`5.2 LTS`), Django REST Framework `3.18.3`, Django Channels `4.3.2`, `channels_redis 4.3.0`, ASGI (`uvicorn 0.56.0` / `daphne 4.2.3`), `psycopg 3.3.10`, `PyJWT 2.15.1`, `redis 8.2.0`

---

## 1. Repository & Service Structure (`backend/`)

```text
backend/
├── config/
│   ├── env.py                     # Startup env parsing, URL/TLS checks, JWKS derivation
│   ├── settings/
│   │   ├── base.py                # Shared Django/DRF/CORS/PostgreSQL/Logging config
│   │   ├── development.py         # Local dev mode (optional PostgreSQL or dev SQLite)
│   │   ├── production.py          # Strict Render prod mode (HTTPS/WSS/rediss/TLS enforced)
│   │   └── test.py                # Ephemeral pytest settings (SQLite :memory: / InMemory WS)
│   ├── urls.py                    # /admin/ and /api/v1/* router
│   ├── routing.py                 # WebSocket URL router
│   ├── asgi.py                    # ProtocolTypeRouter (HTTP + AuthWebsocketConsumer)
│   └── wsgi.py                    # WSGI fallback entrypoint
├── apps/
│   ├── common/                    # JWT JWKS auth, RLS context middleware, Redis, WS auth, health, PII log filter
│   ├── accounts/                  # PrivateIdentityMapping, AuditEvent, HMAC services, admin isolation
│   ├── profiles/                  # UserProfile (/api/v1/me/, /api/v1/me/status/)
│   ├── privacy/                   # PrivacySettings (/api/v1/me/privacy/)
│   ├── devices/                   # UserDevice (/api/v1/me/devices/)
│   └── sessions/                  # UserSession (`label="user_sessions"`, /api/v1/me/sessions/)
├── scripts/
│   └── postgres_least_privilege_role.sql
├── tests/                         # 35 automated pytest unit + ASGI WebSocket + security tests
├── manage.py
├── pyproject.toml                 # pytest-django, pytest-asyncio, ruff lint config
├── requirements.txt               # Pinned runtime dependencies
├── requirements-dev.txt           # Test/lint dependencies
└── .env.example
```

---

## 2. Discrepancies Audited Against Phase 01–03 Docs

1. **Identity Schema Alignment (`auth_user_id` Ownership Model):** Phase 01 `DATABASE_DESIGN.md` sketched `user_profiles.id` linked only through `private_identity_mappings`. Phase 04 aligns directly with the Phase 04 specification by keeping `auth_user_id` on `UserProfile`, `PrivacySettings`, `UserDevice`, `UserSession`, and `PrivateIdentityMapping` for direct PostgreSQL RLS policy evaluation (`auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid`) while still keeping internal UUIDs and `auth_user_id` **omitted** from ordinary REST profile/privacy payloads.
2. **Privacy Settings Scope Reconciliation:** Phase 02 `PrivacyPage.tsx` included a local `avatarVisibility` draft toggle. Phase 04 `PrivacySettings` persists the five required backend fields (`group_add_permission`, `last_seen_visibility`, `read_receipts_enabled`, `contact_discovery_enabled`, `notification_content_visibility`), deferring avatar storage/visibility controls cleanly to Phase 06/07.
3. **WebSocket First-Frame Auth Upgrade (Single-Use Ticket):** Phase 01 drafted passing Supabase access JWT inside `auth.hello`. Phase 04 upgrades this to a **short-lived (30s), single-use WebSocket ticket** minted via `POST /api/v1/ws/ticket/`, hashed (`SHA-256`) in Redis (`GETDEL`), transmitted strictly inside the first WebSocket frame (`{"type":"auth.authenticate","ticket":"..."}`) rather than URL query parameters.

---

## 3. Core Architecture Pillars

### 3.1 Independent Supabase JWT Verification
- `SupabaseJWTAuthentication` (`apps/common/authentication.py`) intercepts `Authorization: Bearer <jwt>` on protected endpoints without calling Supabase per request.
- `SupabaseJwtVerifier` caches JWK keys from `SUPABASE_JWKS_URL` for `AUTH_JWKS_CACHE_TTL_SECONDS` (default `600s`) and forces one thread-safe refresh on unknown `kid` to handle zero-downtime Supabase key rotations.
- Explicitly allowlists asymmetric algorithms (`ES256`, `RS256`), validates cryptographic signature, exact `iss`, `aud="authenticated"`, `exp` + `nbf` (`leeway=10s`), `role="authenticated"`, valid UUID `sub`, and checks Redis session revocation (`pmp:revoked:session:<sha256>`). Fails closed on JWKS network outages.

### 3.2 Transaction-Local PostgreSQL RLS & Supavisor Pooling
- `build_postgres_database_config()` configures `sslmode="require"` over Supavisor Transaction Mode (`port 6543`), setting `DISABLE_SERVER_SIDE_CURSORS=True`, `prepare_threshold=None`, and `CONN_MAX_AGE=0` to avoid prepared-statement collisions across multiplexed connections.
- `rls_user_atomic()` executes `SELECT set_config('app.current_auth_user_id', %s, true)` (`is_local = true`) strictly inside `transaction.atomic()` and clears both `app.current_auth_user_id` and `app.allow_identity_mapping` before transaction exit (reinforced by `TransactionRlsContextCleanupMiddleware`).

### 3.3 Django Channels ASGI & Upstash Redis Coordination
- Production uses `uvicorn config.asgi:application` + `channels_redis.core.RedisChannelLayer` over `rediss://` TLS (`config/settings/production.py`).
- Redis keys follow `pmp:<domain>:<hashed_or_uuid_id>`:
  - `pmp:ws:ticket:<sha256_ticket>` (TTL `30s`, single-use `GETDEL`)
  - `pmp:ws:conn:<auth_user_id>` (TTL `3600s`, max 5 concurrent sockets)
  - `pmp:revoked:session:<sha256_session_id>` (TTL bounded `60s`–`86400s`)
  - `pmp:rl:<scope>:<sha256_actor>` (sliding/fixed window rate limits with bounded TTL)
- `AuthWebsocketConsumer` handles ONLY authenticated ticket verification (`5s` deadline), `Origin` checks, query-token rejection, `ping` -> `pong`, and explicit `unsupported_phase_operation` rejection for future Phase 05 messaging frames.

### 3.4 Frontend Integration (`src/lib/apiClient.ts`)
- Centralized factory `createBackendApiClient()` reads `VITE_API_BASE_URL`, obtains ephemeral Bearer tokens on demand from Supabase SDK (`getSession()`), never writes tokens to `localStorage`, attaches `AbortSignal` timeouts/cancellation, retries **only** idempotent `GET` calls on transient 5xx/network failure, attempts a single `refreshSession()` recovery on `401` before triggering sign-out, and surfaces honest service-unavailable UI states on `UserProfilePage`, `PrivacyPage`, and `AccountSettingsPage`.
