# PHASE 04 — FINAL VERIFICATION-ONLY AUDIT

**Project:** Privacy Messaging Platform  
**Phase Audited:** Phase 04 — Backend, Database & API Integration  
**Audit Type:** Verification-Only Source Code & Regression Audit  
**Governance Status:** Phase 05 NOT started | Phase 04 NOT marked `OWNER APPROVED` | Zero application code modified during audit  
**Final Audit Status:** **`NEEDS CORRECTIONS`**

---

## Executive Summary

A source-code-level verification audit and full automated regression run were completed against the Phase 04 Django backend, database migrations/RLS definitions, JWT verifier, Upstash Redis client, Channels WebSocket layer, REST serializers, logging/admin privacy controls, and React API integration.

- **Local/Mocked Regression Suite:** All 8 verification commands passed after the final workspace state (`ruff`, Django `check`, `makemigrations --check`, `pytest` 35/35, `tsc`, `eslint`, `vitest` 48/48, and Vite production build).
- **Live Cloud Verification:** **NOT VERIFIED** — no live Supabase PostgreSQL credentials, live Supabase Auth JWKS URL, or live Upstash Redis TLS credentials exist in the workspace environment (`.env` files absent by design).
- **Blocking Source Findings (`FAIL`):** The source audit identified **4 genuine implementation defects** (including 1 critical live-PostgreSQL RLS compatibility break on WebSocket connections) hidden behind SQLite `:memory:` and mocked tests. Therefore, the Phase 04 status is changed to **`NEEDS CORRECTIONS`** pending targeted fixes and subsequent cloud verification.

### Summary Matrix

| Area | Local / Code Verdict | Live Cloud Verdict | Primary Finding Summary |
|---|---|---|---|
| 1. Supabase Profile Provisioning | **FAIL** | **NOT VERIFIED** | Lazy `ensure_user_records()` works sequentially; `UserDevice` lacks uniqueness under `get_or_create` race and `upsert_private_identity_mapping()` uses race-prone check-then-create |
| 2. PostgreSQL RLS | **FAIL** | **NOT VERIFIED** | `FORCE ROW LEVEL SECURITY` and `pmp_app_runtime` (`NOBYPASSRLS`) DDL are sound, but `rls_audit_events_actor` uses `FOR ALL` (allows actor update/delete), `clear_rls_context()` is unguarded on aborted connections, and WS provisioning omits `rls_user_atomic` |
| 3. Supabase JWT | **PASS** | **NOT VERIFIED** | Enforces `ES256`/`RS256`, `iss`, `aud="authenticated"`, `exp`, `nbf`, `sub` UUID, `role == "authenticated"`, JWKS cache & rotation, and fail-closed on JWKS failure; minor hardening recommended for unknown-`kid` refresh floods |
| 4. Upstash Redis | **FAIL** | **NOT VERIFIED** | Production enforces `rediss://`, timeouts are bounded, TTLs and `GETDEL` WS ticket replay checks exist, and session revocation fails closed; however, `get_redis_client()` opens a new pool/client per call and `enforce_rate_limit()` fails open on live `RedisError` |
| 5. WebSocket Security | **FAIL** | **NOT VERIFIED** | Query tokens rejected (`4400`), strict origin check (`4403`), single-use ticket (`GETDEL`), timeout/cap/cleanup implemented; **CRITICAL:** `_check_account_active_and_provision()` omits `rls_user_atomic(uid)`, which will fail under live PostgreSQL RLS |
| 6. Phone-Number Privacy | **PASS** | **PASS (schema/serializers)** | Zero raw phone columns or serializer/WS/admin leaks; PII redactor scrubs E.164 phone numbers, JWTs, HMACs, and secrets from logs and error payloads |
| 7. Final Regression | **PASS (local/mocked)** | **NOT VERIFIED** | Ruff clean, Django check clean, migrations clean, 35/35 backend pytest passed, TypeScript/ESLint 0 errors, 48/48 frontend Vitest passed, production build succeeded |

---

## Detailed Findings by Audit Area

### 1. SUPABASE PROFILE PROVISIONING

- **Provisioning Model (`PASS` — documented behavior):**
  - Profile provisioning is **lazy / just-in-time** via `ensure_user_records()` (`backend/apps/accounts/services.py:90-144`).
  - It is invoked from `GET`/`PATCH /api/v1/me/` and `GET /api/v1/me/status/` (`backend/apps/profiles/views.py`), `GET`/`PATCH /api/v1/me/privacy/` (`backend/apps/privacy/views.py`), and authenticated WebSocket handshake validation (`_check_account_active_and_provision()` in `backend/apps/common/ws_auth.py:140-149`).
  - Newly provisioned profiles intentionally default `display_name="Member"` (`backend/apps/accounts/services.py:109`) rather than trusting client-editable `user_metadata`.
- **Uniqueness & Sequential Idempotency (`PASS` for Profile/Privacy/Identity/Session):**
  - `UserProfile.auth_user_id` (`unique=True`), `PrivacySettings.auth_user_id` (`unique=True`), `PrivateIdentityMapping.auth_user_id` (`unique=True`), and `UserSession` (`uq_user_session_ref`) prevent duplicate rows at the database constraint layer.
  - Sequential provisioning for a newly minted valid JWT returning `HTTP 200` on `GET /api/v1/me/` is verified by `test_jwt_auth.py` and `test_profile_api.py`.
- **Concurrent Provisioning & Partial Failure Hazards (`FAIL`):**
  - **Defect 1A (`UserDevice` race / `HTTP 500`):** `backend/apps/devices/models.py:11-38` defines `idx_device_user_active` index only and **no uniqueness constraint** on `(auth_user_id, device_label, platform)`. Meanwhile, `backend/apps/accounts/services.py:134-139` executes `UserDevice.objects.get_or_create(auth_user_id=auth_user_id, device_label=safe_label, platform=safe_platform, defaults={"last_active_at": now})`. Concurrent requests sharing the same device label and platform can insert duplicate `UserDevice` rows, causing subsequent calls to raise `MultipleObjectsReturned` (`HTTP 500`).
  - **Defect 1B (`PrivateIdentityMapping` check-then-create race):** `backend/apps/accounts/services.py:71-87` (`upsert_private_identity_mapping()`) performs a check (`PrivateIdentityMapping.objects.filter(auth_user_id=auth_user_id).first()`) followed by `PrivateIdentityMapping.objects.create(...)` without savepoint `IntegrityError` handling or `update_or_create`. Concurrent initial requests carrying a `phone` claim can fail with `IntegrityError`.
- **Concurrency & Partial Rollback Coverage (`NOT VERIFIED`):**
  - Concurrent `ensure_user_records()` race behavior and mid-transaction partial-failure rollback recovery are not tested in `backend/tests/test_profile_api.py`.
- **REQUIRED ACTION:**
  1. Add a uniqueness constraint (or race-safe `IntegrityError` savepoint handling + deduplication strategy) on `UserDevice` (`backend/apps/devices/models.py` and `backend/apps/accounts/services.py`) with a corresponding migration.
  2. Replace the check-then-create logic in `upsert_private_identity_mapping()` (`backend/apps/accounts/services.py:71-87`) with atomic `update_or_create` or savepoint-wrapped `IntegrityError` recovery.
  3. Add concurrent provisioning and partial-failure rollback tests to `backend/tests/test_profile_api.py`.

---

### 2. POSTGRESQL RLS

- **Policy Coverage & Least-Privilege Role (`PASS` at DDL & Mocked Test Level):**
  - `backend/apps/accounts/migrations/0002_enable_postgresql_rls.py:14-76` revokes PostgREST grants from `anon` and `authenticated` and applies both `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` across all 6 application tables: `user_profiles`, `private_identity_mappings`, `privacy_settings`, `user_devices`, `user_sessions`, and `audit_events`.
  - Owner policies restrict access strictly using `auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid`.
  - `rls_private_identity_isolated` enforces dual conditions (`current_setting('app.allow_identity_mapping', true) = 'on'` **AND** matching `auth_user_id`).
  - `backend/scripts/postgres_least_privilege_role.sql:10-41` defines `pmp_app_runtime` with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS` and executes `REVOKE ALL ON SCHEMA auth FROM pmp_app_runtime;`.
- **Transaction-Local Pool Safety (`PASS` in Design):**
  - `backend/apps/common/db_context.py:17-80` sets transaction-local GUCs via `SELECT set_config('app.current_auth_user_id', %s, true), set_config('app.allow_identity_mapping', %s, true)` (`is_local=true`), preventing session context leak across pooled connections (e.g., Supavisor port `6543`), clears settings in `rls_user_atomic()`'s `finally` block, and runs `TransactionRlsContextCleanupMiddleware`.
  - Cross-user REST/ORM isolation is covered by `test_profile_api.py`, `test_privacy_api.py`, and `test_db_security_rls.py` (SQLite `:memory:` / mocked GUC execution).
- **RLS Policy & Error-Path Defects (`FAIL`):**
  - **Defect 2A (`audit_events` mutable under `FOR ALL`):** `backend/apps/accounts/migrations/0002_enable_postgresql_rls.py:71-75` creates `rls_audit_events_actor` with `FOR ALL`, allowing an actor session under RLS to `UPDATE` or `DELETE` their own audit events rather than restricting `audit_events` to append-only `FOR SELECT` and `FOR INSERT`.
  - **Defect 2B (Unguarded `clear_rls_context()`):** `backend/apps/common/db_context.py:36-45, 76-80` invokes `SELECT set_config(...)` inside `TransactionRlsContextCleanupMiddleware.__call__`'s `finally` block without checking connection usability or handling aborted/closed `DatabaseError` states cleanly, which can mask the original exception with a cleanup failure.
  - **Defect 2C (Missing RLS context on WebSocket provisioning):** See Area 5 Defect 5A (`backend/apps/common/ws_auth.py:140-149`).
- **Live PostgreSQL Enforcement (`NOT VERIFIED`):**
  - Real `FORCE ROW LEVEL SECURITY` query rejection/enforcement, `pmp_app_runtime` `NOBYPASSRLS` runtime execution, PostgREST role denial, and Supavisor connection-pool isolation have **not** been executed against a live Supabase PostgreSQL database.
- **REQUIRED ACTION:**
  1. Add a migration altering `rls_audit_events_actor` (`backend/apps/accounts/migrations/0002_enable_postgresql_rls.py:71-75`) from `FOR ALL` to append-only `FOR SELECT` and `FOR INSERT` policies.
  2. Guard `clear_rls_context()` (`backend/apps/common/db_context.py:36-45`) when the DB connection is closed, unusable, or inside an aborted transaction.
  3. Wrap WebSocket DB provisioning in `rls_user_atomic(uid)` (see Area 5).
  4. Verify live `pmp_app_runtime` SQL and PostgREST isolation once Owner configures Supabase PostgreSQL credentials.

---

### 3. SUPABASE JWT

- **Signing Algorithms & Claims Validation (`PASS`):**
  - `backend/config/settings/base.py:88` configures `SUPABASE_JWT_ALGORITHMS` default `["ES256", "RS256"]`.
  - `backend/apps/common/authentication.py:162-164` rejects missing or unsupported algorithms (including `none` and `HS256`).
  - `backend/apps/common/authentication.py:172-218` invokes `jwt.decode` enforcing signature verification, `exp`, `nbf`, `iss`, `aud="authenticated"`, `leeway=10`, `require=["exp", "sub", "iss", "aud"]`, `role == "authenticated"` (rejects `anon` tokens even when `user_metadata` is supplied), and strict UUID validation on `sub`.
- **JWKS Caching, Rotation & Fail-Closed Behavior (`PASS` — with minor hardening item):**
  - `backend/apps/common/authentication.py:122-144` caches JWKS keys with thread locking (`AUTH_JWKS_CACHE_TTL_SECONDS = 600`), refreshes JWKS when an unknown `kid` arrives (supporting key rotation), and fails closed (`AuthenticationFailed` -> `HTTP 401`) if JWKS fetching fails or returns invalid data.
  - All 8 scenarios (valid token, invalid signature, expired token, wrong issuer, wrong audience, missing subject, unsupported algorithm, unknown signing key, JWKS unavailable, key rotation) are verified by `test_jwt_auth.py` using mocked JWKS/keys.
- **Hardening Recommendation (`REQUIRED ACTION` — Non-Blocking):**
  - `backend/apps/common/authentication.py:136-140` has no minimum refresh cooldown for repeated unknown-`kid` misses; an attacker sending unauthenticated tokens with randomized forged `kid` headers can trigger synchronous outbound HTTPS fetches to `SUPABASE_JWKS_URL`.
- **Live Supabase Auth JWKS (`NOT VERIFIED`):**
  - Live HTTP verification against `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json` has **not** been tested without Owner Supabase project credentials.
- **REQUIRED ACTION:**
  1. Add a short per-verifier refresh cooldown / negative-cache guard on unknown-`kid` JWKS refreshes in `SupabaseJwtVerifier` (`backend/apps/common/authentication.py:136-140`).
  2. Perform controlled integration verification against live Supabase Auth JWKS once Owner credentials are provisioned.

---

### 4. UPSTASH REDIS

- **TLS Enforcement, Timeouts, TTL & Replay Controls (`PASS` in Code & Mocked Tests):**
  - `backend/config/env.py:121-125` validates during production startup that any configured `UPSTASH_REDIS_URL` begins with `rediss://`.
  - `backend/apps/common/redis_client.py:36-43` sets `socket_timeout=2.0`, `socket_connect_timeout=2.0`, `retry_on_timeout=False`, and `health_check_interval=30`.
  - `backend/apps/common/rate_limit.py:44-53` applies explicit `expire(key, window_seconds)` TTLs to rate-limit buckets (verified in `test_redis_client.py`).
  - WebSocket tickets expire after `30s`, are stored hashed (`pmp:ws:ticket:<sha256>`), and consume single-use state via atomic `GETDEL` (`backend/apps/common/ws_auth.py:61-107`, replay verified in `test_websockets.py`).
  - `is_session_revoked` (`backend/apps/common/redis_client.py:106-114`) fails closed (`RedisUnavailableError`) on `RedisError`.
- **Connection Pooling & Rate-Limit Failure Defects (`FAIL`):**
  - **Defect 4A (Uncached client/pool creation per call):** `backend/apps/common/redis_client.py:30-43` calls `redis.Redis.from_url(...)` on **every call** to `get_redis_client()`, constructing fresh connection pools and repeatedly establishing TLS connections under normal traffic.
  - **Defect 4B (Rate limiter fails open during live Redis outages):** `backend/apps/common/rate_limit.py:59-82` hardcodes `fail_open_when_unconfigured=True` inside `enforce_rate_limit()` and reuses that same flag inside `except redis.RedisError:` in `check_rate_limit()`. As a result, when Redis **is** configured in production and experiences a timeout or outage, rate limiting silently becomes bypassed (`allowed=True`).
- **Live Upstash TLS & Channels Integration (`NOT VERIFIED`):**
  - Live `rediss://` TLS connectivity, Upstash authentication, and `channels_redis` distributed channel layer behavior have **not** been tested without Owner Upstash credentials.
- **REQUIRED ACTION:**
  1. Cache a module-level pooled Redis client (invalidated cleanly if configuration changes) in `backend/apps/common/redis_client.py:30-43`.
  2. Separate "Redis unconfigured in local dev" from "configured Redis errored/timed out" in `backend/apps/common/rate_limit.py:59-82` so production rate-limited routes fail safely rather than silently bypassing limits during outages.
  3. Test live Upstash `rediss://` connectivity and `channels_redis` messaging when Upstash credentials are configured.

---

### 5. WEBSOCKET SECURITY

- **Query-String Rejection, Origin Validation, Ticket Consumption & Cleanup (`PASS`):**
  - `backend/apps/common/ws_auth.py:217-221` explicitly rejects `?token=`, `?access_token=`, `?ticket=`, and `?jwt=` query parameters with close code `4400`.
  - `backend/apps/common/ws_auth.py:42-47, 223-230` checks `Origin` against `WS_ALLOWED_ORIGINS` and closes missing or disallowed origins with `4403` (disallowed origin tested in `test_websockets.py`).
  - `backend/apps/common/ws_auth.py:89-93, 267-356` validates single-use tickets via atomic `GETDEL`, enforces `WS_AUTH_TIMEOUT_SECONDS=5` and `WS_MAX_CONNECTIONS_PER_USER=5`, and runs disconnect cleanup to cancel the auth timer task, decrement `pmp:ws:conn:<uid>`, and discard the `user_<uid>` group.
- **Live PostgreSQL Provisioning Breakage (`FAIL` — Critical):**
  - **Defect 5A (Missing `rls_user_atomic` context in WS handshake):** `_check_account_active_and_provision()` (`backend/apps/common/ws_auth.py:140-149`) executes `ensure_user_records(auth_user_id=uid, session_reference=session_ref or None)` **outside `with rls_user_atomic(uid):`**. Because SQLite ignores PostgreSQL RLS policies, unit tests passed; however, on live PostgreSQL with `FORCE ROW LEVEL SECURITY` active (`0002_enable_postgresql_rls.py`), `app.current_auth_user_id` is unset, so PostgreSQL RLS will block `UserProfile` / `PrivacySettings` / `UserSession` reads and writes and abort authenticated WebSocket handshakes.
- **Untested Edge Cases (`NOT VERIFIED` in Automated Suite):**
  - `test_websockets.py` does not explicitly assert missing-`Origin` rejection (`4403`), the `5s` unauthenticated close timeout (`4401`), or exceeding `WS_MAX_CONNECTIONS_PER_USER=5` (`4429`).
- **REQUIRED ACTION:**
  1. Wrap `ensure_user_records(...)` inside `with rls_user_atomic(uid):` in `_check_account_active_and_provision()` (`backend/apps/common/ws_auth.py:140-149`).
  2. Add unit tests in `backend/tests/test_websockets.py` covering missing `Origin` (`4403`), auth timeout (`4401`), and max-connection cap (`4429`).

---

### 6. PHONE-NUMBER PRIVACY

- **Schema & Serializers (`PASS`):**
  - Phase 04 application models store no raw phone number columns (`PrivateIdentityMapping` stores `phone_hmac` generated with server-side HMAC pepper and constant-time `hmac.compare_digest` in `backend/apps/accounts/services.py`).
  - REST serializers strictly expose only permitted non-phone metadata:
    - `SelfProfileSerializer` & `AccountStatusSerializer` (`backend/apps/profiles/serializers.py:1-45`)
    - `PrivacySettingsSerializer` (`backend/apps/privacy/serializers.py:9-39`)
    - `UserDeviceSerializer` (`backend/apps/devices/serializers.py:6-12`)
    - `UserSessionSerializer` (`backend/apps/sessions/serializers.py:1-22`)
  - No endpoint exposes `phone`, `phone_hmac`, `session_reference`, or `auth_user_id`. No user search, phone directory, or group roster endpoints exist in Phase 04. Verified by `test_phone_privacy.py`.
- **Logging & Error Sanitization (`PASS`):**
  - `scrub_sensitive_text()` and `PiiRedactingFilter` (`backend/apps/common/logging.py:11-50`) redact JWTs, Bearer headers, E.164 phone numbers (`_PHONE_E164_PATTERN`), and sensitive key/value patterns (`phone`, `phone_hmac`, `otp`, `password`, `access_token`, `refresh_token`, `ticket`, `secret`, `authorization`).
  - `sanitized_exception_handler()` (`backend/apps/common/exceptions.py:18-69`) scrubs response error strings and masks validation details for sensitive field names.
- **Django Admin & WebSockets (`PASS`):**
  - `PrivateIdentityMappingAdmin` (`backend/apps/accounts/admin.py:11-44`) is restricted to `is_superuser` (`add`/`change`/`delete` all return `False`), excludes `phone_hmac` and `auth_user_id`, and displays only masked `map:<id[:8]>`. `AuditEventAdmin` (`backend/apps/accounts/admin.py:46-65`) is superuser-only and read-only.
  - `WebSocketTicketView` and `AuthWebsocketConsumer` (`backend/apps/common/ws_auth.py`) emit zero phone numbers or `phone_hmac` fields.
- **REQUIRED ACTION:** None for Phase 04; preserve these serializers, PII redaction filters, and superuser-only admin guards in Phases 05–06.

---

### 7. FINAL REGRESSION

All regression checks below were executed cleanly against the unedited workspace state (`task-967`, exit code `0`, zero background servers running, zero `.env` files present):

| Check | Command | Observed Result | Verdict & Scope |
|---|---|---|---|
| Backend Lint | `backend\.venv\Scripts\ruff.exe check .` | `All checks passed!` | **PASS** |
| Django System Check | `manage.py check` | `System check identified no issues (0 silenced).` | **PASS** |
| Migrations Check | `manage.py makemigrations --check --dry-run` | `No changes detected` | **PASS** |
| Backend Automated Tests | `backend\.venv\Scripts\pytest.exe -v` | `35 passed, 2 warnings in 0.79s` (`0` failed, `0` skipped; both warnings are external `daphne/__init__.py:14` `WindowsSelectorEventLoopPolicy` DeprecationWarnings) | **PASS** *(SQLite `:memory:` & mocked Supabase/Redis scope only)* |
| Frontend TypeScript | `npm run typecheck` (`tsc -b --noEmit`) | `0` errors | **PASS** |
| Frontend ESLint | `npm run lint` (`eslint .`) | `0` errors, `0` warnings | **PASS** |
| Frontend Automated Tests | `npm test` (`vitest run`) | `Test Files  5 passed (5)`, `Tests  48 passed (48)` in `8.86s` (`components.test.tsx`: `9`, `apiClient.test.tsx`: `5`, `auth.test.tsx`: `10`, `privacyAndRoutes.test.tsx`: `11`, `accessibility.test.tsx`: `13` routes with `0` `axe-core` violations) | **PASS** *(Mocked API/Supabase SDK scope only)* |
| Frontend Production Build | `npm run build` (`tsc -b && vite build`) | `✓ 2391 modules transformed`, `✓ built in 929ms` (`dist/index.html 0.68 kB │ gzip: 0.39 kB`, `dist/assets/index-CKlS_lxl.css 36.99 kB │ gzip: 7.39 kB`, `dist/assets/index-xhRTbNZg.js 533.97 kB │ gzip: 154.98 kB`; Rolldown `> 500 kB` chunk size advisory emitted) | **PASS** |
| Live Cloud Integration (Postgres / Auth JWKS / Upstash) | — | Not run (cloud credentials absent) | **NOT VERIFIED** |

---

## Consolidated Remediation List

1. **Critical (`FAIL` — Area 5 / Area 2):** Wrap `ensure_user_records(...)` inside `with rls_user_atomic(uid):` in `_check_account_active_and_provision()` (`backend/apps/common/ws_auth.py:140-149`) so WebSocket handshakes succeed under live PostgreSQL `FORCE ROW LEVEL SECURITY`.
2. **High (`FAIL` — Area 1):** Add DB uniqueness protection / race-safe savepoint handling for `UserDevice` (`backend/apps/devices/models.py:11-38`, `backend/apps/accounts/services.py:134-139`) and atomic `update_or_create` / savepoint handling in `upsert_private_identity_mapping()` (`backend/apps/accounts/services.py:71-87`).
3. **High (`FAIL` — Area 2):** Replace `FOR ALL` on `rls_audit_events_actor` (`backend/apps/accounts/migrations/0002_enable_postgresql_rls.py:71-75`) with append-only `FOR SELECT` + `FOR INSERT` policies, and guard `clear_rls_context()` (`backend/apps/common/db_context.py:36-45`) against unusable/aborted DB connections.
4. **High (`FAIL` — Area 4):** Cache a module-level pooled Redis client in `get_redis_client()` (`backend/apps/common/redis_client.py:30-43`) and prevent `enforce_rate_limit()` / `check_rate_limit()` (`backend/apps/common/rate_limit.py:59-82`) from silently failing open on live `RedisError` outages.
5. **Medium (`NOT VERIFIED` / Hardening — Area 3 & Area 5):** Add unknown-`kid` JWKS refresh cooldown in `SupabaseJwtVerifier` (`backend/apps/common/authentication.py:136-140`), and expand `test_profile_api.py` + `test_websockets.py` for concurrency/rollback, missing `Origin` (`4403`), timeout (`4401`), and connection cap (`4429`).
6. **External Pending (`NOT VERIFIED`):** Execute live verification against configured Supabase PostgreSQL (`pmp_app_runtime` RLS + Supavisor), Supabase Auth JWKS, and Upstash `rediss://` once Owner provisions cloud credentials.

---

**Final Status:** **`NEEDS CORRECTIONS`**  
*(Do NOT start Phase 05 until corrections are applied, verified, and Owner explicitly approves Phase 04.)*
