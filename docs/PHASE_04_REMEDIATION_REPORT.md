# PHASE 04 — CRITICAL REMEDIATION & REGRESSION REPORT

**Project:** Privacy Messaging Platform  
**Phase Remediated:** Phase 04 — Backend, Database & API Integration  
**Baseline Audit:** `docs/PHASE_04_FINAL_AUDIT.md` (`NEEDS CORRECTIONS`)  
**Governance Status:** Phase 04 ONLY | Phase 05 NOT started | Phase 04 NOT marked `OWNER APPROVED`  
**Final Remediation Status:** **`READY FOR OWNER REVIEW`** *(All confirmed local source defects resolved and verified; live cloud verification remains `NOT VERIFIED` pending Owner credentials)*

---

## 1. Defect-by-Defect Remediation Summary

| Audit ID | Defect / Requirement | Remediation Implemented | Local Status | Live Cloud Status |
|---|---|---|---|---|
| **Critical — WS RLS Context** | `_check_account_active_and_provision()` called `ensure_user_records()` outside PostgreSQL RLS transaction context | Wrapped `ensure_user_records(...)` inside `with rls_user_atomic(uid):` in `backend/apps/common/ws_auth.py` while keeping Redis revocation check outside the DB transaction; added async spy + mocked PostgreSQL `set_config` regression test | **PASS** | **NOT VERIFIED** *(REQUIRED ACTION: verify under live `pmp_app_runtime` PostgreSQL RLS)* |
| **High — Concurrent `UserDevice` Provisioning** | `UserDevice` lacked DB uniqueness on `(auth_user_id, device_label, platform)` under concurrent `get_or_create` | Added `UniqueConstraint(fields=["auth_user_id", "device_label", "platform"], name="uq_user_device_identity")` in `backend/apps/devices/models.py`, deduplicating migration `devices/0002_userdevice_uq_user_device_identity.py`, and savepoint `_get_or_create_race_safe()` in `backend/apps/accounts/services.py` preserving soft-revocation (`revoked_at`) behavior | **PASS** | **NOT VERIFIED** *(REQUIRED ACTION: exercise multi-connection PostgreSQL concurrency once live DB is configured)* |
| **High — Concurrent `PrivateIdentityMapping` Provisioning** | `upsert_private_identity_mapping()` used race-prone check-then-create | Replaced check-then-create in `backend/apps/accounts/services.py` with `_get_or_create_race_safe()` (savepoint `transaction.atomic()` + `IntegrityError` lookup fallback preserving `hmac.compare_digest` rotation and non-lookup conflict errors) | **PASS** | **NOT VERIFIED** |
| **High — `audit_events` RLS Integrity** | `rls_audit_events_actor` used `FOR ALL`, allowing actor `UPDATE` / `DELETE` | Preserved migration history (`accounts/0002` untouched) and created `accounts/0003_append_only_audit_events_rls.py` replacing `rls_audit_events_actor` with separate `FOR SELECT` and `FOR INSERT` policies plus revoking `UPDATE, DELETE` on `public.audit_events` from `pmp_app_runtime`; updated `backend/scripts/postgres_least_privilege_role.sql` | **PASS** | **NOT VERIFIED** *(REQUIRED ACTION: confirm `UPDATE`/`DELETE` denial on live PostgreSQL)* |
| **High — `clear_rls_context()` Resilience** | `clear_rls_context()` executed unguarded SQL on closed or aborted connections in `finally` | Added `_is_connection_unusable_or_aborted()` (`needs_rollback`, `closed_in_transaction`, closed raw connection) and `(DatabaseError, InterfaceError)` catch-and-log in `backend/apps/common/db_context.py`, plus idle no-connection skip in `TransactionRlsContextCleanupMiddleware`; preserves transaction-local (`is_local=true`) pool safety | **PASS** | **NOT VERIFIED** |
| **High — Redis Pooling** | `get_redis_client()` instantiated a new client and pool on every call | Implemented thread-safe cached module-level client/pool in `backend/apps/common/redis_client.py` keyed by `(redis_url, socket_timeout, connect_timeout, health_check_interval, max_connections)`, closing stale pools cleanly on URL/config changes, enforcing `rediss://` when `REQUIRE_REDIS_TLS=True`, and registering `close_redis_client()` via `atexit` | **PASS** | **NOT VERIFIED** *(REQUIRED ACTION: test live Upstash `rediss://` TLS & Channels)* |
| **High — Rate Limiter Fail-Safe** | `enforce_rate_limit()` hardcoded `fail_open_when_unconfigured=True` for live `RedisError` outages | Separated `RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED` (dev-only `True` when Redis is intentionally unset; `False` in `production.py`) from `RATE_LIMIT_FAIL_OPEN_ON_ERROR` (`False` by default everywhere) and added `RateLimitUnavailableError` (`HTTP 503`) in `backend/apps/common/rate_limit.py` so configured Redis outages fail safe instead of bypassing ceilings | **PASS** | **NOT VERIFIED** |
| **Medium — JWT Unknown-`kid` Flood Hardening** | Unknown `kid` headers unconditionally forced synchronous outbound JWKS fetches | Added `AUTH_JWKS_UNKNOWN_KID_COOLDOWN_SECONDS` (default `15s`) in `backend/config/settings/base.py` and bounded unknown-`kid` negative cache + refresh cooldown window inside `SupabaseJwtVerifier` (`backend/apps/common/authentication.py`), preserving legitimate key rotation | **PASS** | **NOT VERIFIED** *(REQUIRED ACTION: test against live Supabase Auth JWKS URL)* |
| **WebSocket Security Regression Coverage** | Missing tests for missing `Origin`, `4401` timeout, `4429` connection cap, and RLS context | Added explicit tests for missing `Origin` (`4403`), disallowed `Origin` (`4403`), all query-token keys (`4400`), timeout (`4401`), 6th-connection cap (`4429`), single-use ticket replay (`4401`), `rls_user_atomic` context + PostgreSQL GUC binding, and disconnect counter cleanup | **PASS** | **NOT VERIFIED** |

---

## 2. Exact Files Modified and Created

### Modified Backend Source & Config Files
- `backend/apps/common/ws_auth.py` — wrapped `ensure_user_records()` in `with rls_user_atomic(uid):` inside `_check_account_active_and_provision()`.
- `backend/apps/devices/models.py` — added `UniqueConstraint(fields=["auth_user_id", "device_label", "platform"], name="uq_user_device_identity")`.
- `backend/apps/accounts/services.py` — added `_get_or_create_race_safe()` savepoint helper and migrated `upsert_private_identity_mapping()` and `ensure_user_records()`.
- `backend/apps/common/db_context.py` — added `_is_connection_unusable_or_aborted()`, exception-safe `clear_rls_context()`, and idle-connection middleware check.
- `backend/scripts/postgres_least_privilege_role.sql` — restricted `pmp_app_runtime` grant on `public.audit_events` to `SELECT, INSERT`.
- `backend/apps/common/redis_client.py` — added thread-safe module-level client/pool reuse, config-change invalidation, `REQUIRE_REDIS_TLS` guard, and `close_redis_client()` shutdown registration.
- `backend/apps/common/rate_limit.py` — added `RateLimitUnavailableError` (`503`), separated unconfigured local-dev bypass from live Redis outage fail-safe blocking (`mode`, `unavailable`).
- `backend/config/settings/production.py` — explicitly set `REQUIRE_REDIS_TLS = True`, `RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED = False`, and `RATE_LIMIT_FAIL_OPEN_ON_ERROR = False`.
- `backend/config/settings/development.py` — explicitly set `RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED = True` and `RATE_LIMIT_FAIL_OPEN_ON_ERROR = False`.
- `backend/config/settings/base.py` — added `AUTH_JWKS_UNKNOWN_KID_COOLDOWN_SECONDS` setting (default `15`).
- `backend/apps/common/authentication.py` — added unknown-`kid` refresh cooldown and bounded negative `kid` cache in `SupabaseJwtVerifier`.

### Modified Backend Test Files
- `backend/tests/test_profile_api.py`
- `backend/tests/test_db_security_rls.py`
- `backend/tests/test_redis_client.py`
- `backend/tests/test_jwt_auth.py`
- `backend/tests/test_websockets.py`

### Created Files
- `backend/apps/devices/migrations/0002_userdevice_uq_user_device_identity.py`
- `backend/apps/accounts/migrations/0003_append_only_audit_events_rls.py`
- `docs/PHASE_04_REMEDIATION_REPORT.md`

*(Unrelated frontend components and auth flows were untouched.)*

---

## 3. Migrations Created and Purpose

All existing migrations (`accounts/0001_initial`, `accounts/0002_enable_postgresql_rls`, `devices/0001_initial`, `privacy/0001_initial`, `profiles/0001_initial`, `sessions/0001_initial`) remain completely preserved.

1. **`backend/apps/devices/migrations/0002_userdevice_uq_user_device_identity.py`**
   - **Dependencies:** `("devices", "0001_initial")`
   - **Purpose:** First runs `deduplicate_user_devices` (`RunPython` preserving the most recently active row per `(auth_user_id, device_label, platform)`), then executes `AddConstraint` creating `uq_user_device_identity` on `("auth_user_id", "device_label", "platform")`. Reversible via `RemoveConstraint` and `RunPython.noop`.
2. **`backend/apps/accounts/migrations/0003_append_only_audit_events_rls.py`**
   - **Dependencies:** `("accounts", "0002_enable_postgresql_rls")`
   - **Purpose:** On PostgreSQL (`schema_editor.connection.vendor == "postgresql"`), drops permissive `rls_audit_events_actor` (`FOR ALL`), creates append-only `rls_audit_events_actor_select` (`FOR SELECT`) and `rls_audit_events_actor_insert` (`FOR INSERT`) policies scoped to `actor_auth_user_id`, and revokes `UPDATE, DELETE ON TABLE public.audit_events FROM pmp_app_runtime` if that role exists. Includes full reverse SQL restoring the previous state cleanly if migrated back to `accounts 0002`.

---

## 4. Security Changes

1. **WebSocket RLS Boundary:** Every WebSocket ticket authentication database lookup and lazy provisioning call now executes inside `with rls_user_atomic(uid):` (`allow_identity_mapping=False`), binding `app.current_auth_user_id` strictly to that transaction so PostgreSQL `FORCE ROW LEVEL SECURITY` permits valid owner rows while isolating cross-user data.
2. **Database & Identity Integrity:** `UserDevice` duplicates are forbidden at schema level (`uq_user_device_identity`) without weakening soft-revocation (`revoked_at`), and concurrent race recovery inside nested savepoints keeps outer `rls_user_atomic` transactions uncorrupted while preserving unrelated constraint errors.
3. **Immutable Audit Trail under RLS:** `public.audit_events` cannot be updated or deleted by `pmp_app_runtime` under PostgreSQL RLS or SQL privileges.
4. **Aborted Transaction / Pool Safety:** `clear_rls_context()` skips SQL when `needs_rollback`, `closed_in_transaction`, or raw connection closure is detected and absorbs cleanup driver errors so original database exceptions are never hidden. Because context GUCs always use `set_config(..., is_local=true)`, transaction rollbacks/endings automatically wipe transaction-local values across Supavisor pooled connections.
5. **Fail-Safe Rate Limiting & Pooled TLS Redis:** Production strictly requires `rediss://` URLs and enforces fail-safe `HTTP 503` blocking (`rate_limiter_unavailable`) if a configured Redis backend errors or times out, while still allowing unconfigured local development. Client reuse avoids per-request TLS handshake overhead and shuts down via `close_redis_client()`.
6. **DoS Hardening on JWKS Rotation:** Unknown or forged JWT `kid` headers cannot trigger unbounded outbound HTTPS fetches to `SUPABASE_JWKS_URL` (bounded by `AUTH_JWKS_UNKNOWN_KID_COOLDOWN_SECONDS`), while legitimate signing-key rotations refresh automatically after any cooldown expires.

---

## 5. Tests Added

12 new automated backend test functions (and expanded edge assertions) were added, growing backend coverage from `35` to `47` tests:

- **`backend/tests/test_profile_api.py` (+3):**
  - `test_device_uniqueness_sequential_idempotency_and_soft_revocation` — verifies repeated requests keep 1 `UserDevice`, DB rejects duplicate `(auth_user_id, device_label, platform)` with `IntegrityError`, and soft-revoked `revoked_at` rows are neither un-revoked nor duplicated.
  - `test_concurrent_device_and_identity_mapping_race_recovery` — simulates lost concurrent `INSERT` races triggering real DB `IntegrityError` inside savepoints for both `PrivateIdentityMapping` and `UserDevice`, verifying clean recovery inside `transaction.atomic()`.
  - `test_partial_provisioning_failure_rolls_back_cleanly_and_recovers` — injects a mid-provisioning failure during `GET /api/v1/me/`, asserts `HTTP 500` (`internal_server_error`), full rollback across `UserProfile`/`PrivacySettings`/`PrivateIdentityMapping`, and clean recovery (`HTTP 200`) on retry.
- **`backend/tests/test_db_security_rls.py` (+3):**
  - `test_audit_events_rls_migration_enforces_append_only_policies` — asserts `accounts/0003` forward SQL uses `FOR SELECT` + `FOR INSERT`, contains zero `FOR ALL` / `FOR UPDATE` / `FOR DELETE`, and revokes `UPDATE, DELETE` from `pmp_app_runtime`.
  - `test_clear_rls_context_skips_aborted_transactions_and_never_masks_exceptions` — verifies driver `InterfaceError` in cleanup never masks caller exception and `needs_rollback=True` skips SQL cleanly.
  - `test_rls_cleanup_middleware_handles_no_connection_and_cleanup_error_safely` — verifies idle requests avoid unnecessary cursor checkout and cleanup `DatabaseError` preserves original view exceptions.
  - Updated `test_least_privilege_role_sql_forbids_bypassrls_and_auth_schema` to assert `GRANT SELECT, INSERT ON TABLE public.audit_events TO pmp_app_runtime`.
- **`backend/tests/test_redis_client.py` (+2):**
  - `test_redis_client_reuses_pooled_instance_handles_invalidation_and_tls` — verifies single pooled client reuse, stale pool `.close()`/`.disconnect()` on URL change and shutdown, and `RedisUnavailableError` when non-TLS `redis://` is passed with `REQUIRE_REDIS_TLS=True`.
  - `test_rate_limiter_three_scenarios_dev_unconfigured_healthy_and_outage_failsafe` — verifies unconfigured local-dev bypass (`unconfigured_bypass`), strict `unconfigured_blocked` (`503`) when `RATE_LIMIT_FAIL_OPEN_WHEN_UNCONFIGURED=False`, and `degraded_blocked` (`HTTP 503` on `/api/v1/me/`) on configured Redis `TimeoutError`.
- **`backend/tests/test_jwt_auth.py` (+1):**
  - `test_unknown_kid_cooldown_prevents_jwks_flood_and_preserves_rotation_after_cooldown` — verifies 10 forged unknown-`kid` requests trigger at most 1 JWKS refresh during the 15s cooldown (returning `401`), replay stays fail-closed at `0` additional fetches, and rotated valid `kid-rotated-2` succeeds (`200`) after cooldown elapses.
- **`backend/tests/test_websockets.py` (+3 & expanded origin/query assertions):**
  - Expanded `test_websocket_rejects_url_query_tokens_missing_and_bad_origin` to assert all 4 query params (`token`, `access_token`, `ticket`, `jwt`) close with `4400`, missing `Origin` closes with `4403`, and disallowed `Origin` closes with `4403`.
  - `test_websocket_unauthenticated_timeout_closes_with_4401` — verifies `4401` deadline close.
  - `test_websocket_connection_limit_4429_and_disconnect_decrement` — verifies `5` concurrent authenticated connections succeed, 6th returns `4429`, disconnect decrements `pmp:ws:conn:<user_id>`, and final disconnect clears the Redis counter.
  - `test_websocket_provisioning_runs_inside_rls_user_atomic_context` — verifies `rls_user_atomic(uid, allow_identity_mapping=False)` wraps DB provisioning on handshake and verifies PostgreSQL `set_config` bind + cleanup SQL execution.

---

## 6. Verification Commands Executed & Actual Results

All checks below were executed after all code and test modifications (zero `.env` files present, zero `db.dev.sqlite3` created):

| Verification Step | Command Executed | Actual Observed Output | Verdict |
|---|---|---|---|
| **Backend Ruff Lint** | `backend\.venv\Scripts\ruff.exe check backend` | `All checks passed!` (`0` errors) | **PASS** |
| **Django System Check** | `backend\.venv\Scripts\python.exe backend\manage.py check --settings=config.settings.test` | `System check identified no issues (0 silenced).` | **PASS** |
| **Migrations Consistency** | `backend\.venv\Scripts\python.exe backend\manage.py makemigrations --check --dry-run --settings=config.settings.test` | `No changes detected` | **PASS** |
| **Migration Plan & History** | `backend\.venv\Scripts\python.exe backend\manage.py showmigrations --settings=config.settings.test` & `migrate --plan --settings=config.settings.test` | Verified sequential `accounts.0001 -> 0002 -> 0003` and `devices.0001 -> 0002` cleanly | **PASS** |
| **Backend Automated Suite** | `backend\.venv\Scripts\pytest.exe -v` *(from `backend/`)* | **`47 passed, 2 warnings in 1.07s`** (`0` failed, `0` skipped; both warnings are external `daphne/__init__.py:14` `WindowsSelectorEventLoopPolicy` DeprecationWarnings; executed on SQLite `:memory:` & mocked Supabase/Redis) | **PASS** |
| **Frontend TypeScript** | `npm run typecheck` (`tsc -b --noEmit`) | Exited `0` (`0` errors) | **PASS** |
| **Frontend ESLint** | `npm run lint` (`eslint .`) | Exited `0` (`0` errors, `0` warnings) | **PASS** |
| **Frontend Automated Suite** | `npm test` (`vitest run`) | **`Test Files  5 passed (5)` \| `Tests  48 passed (48)`** in `8.50s` (`components`: `9`, `apiClient`: `5`, `auth`: `10`, `privacyAndRoutes`: `11`, `accessibility`: `13` routes with `0` `axe-core` violations; mocked API/Supabase scope) | **PASS** |
| **Frontend Production Build** | `npm run build` (`tsc -b && vite build`) | `✓ 2391 modules transformed`, `✓ built in 946ms` (`dist/index.html 0.68 kB`, `index-CKlS_lxl.css 36.99 kB`, `index-xhRTbNZg.js 533.97 kB`, Rolldown `> 500 kB` chunk warning emitted) | **PASS** |

---

## 7. Backend & Frontend Regression Totals

- **Backend Automated Tests:** **`47 passed`** (`0` failed, `0` skipped) — `+12` new test functions added; Ruff (`0` errors), Django `check` (`0` issues), `makemigrations --check` (`No changes detected`).
- **Frontend Automated Tests:** **`48 passed`** across **`5` test files** (`0` failed, `0` skipped, `0` `axe-core` accessibility violations across `13` routes); TypeScript (`0` errors), ESLint (`0` errors/`0` warnings), Vite build (`946ms`).
- **Combined Local/Mocked Regression Total:** **`95` passing automated tests** (`0` failures across both stacks).

---

## 8. Remaining Limitations & Honest Test Boundaries

1. **SQLite `:memory:` vs PostgreSQL Concurrency:** Because unit tests run against SQLite `:memory:`, true multi-connection Read-Committed row locking during simultaneous `INSERT` races cannot be executed in `pytest`; `test_concurrent_device_and_identity_mapping_race_recovery` deterministically proves savepoint `IntegrityError` rollback & recovery on real unique constraint collisions, while multi-worker PostgreSQL concurrency requires verification against live Supabase PostgreSQL.
2. **Mocked JWKS / Redis Clients:** JWT verification and Redis caching/pooling/rate limiting were verified with ephemeral P-256 test keys, fake HTTP fetchers, `InMemoryFakeRedis`, and simulated `RedisError` / pooled connection mocks rather than live remote endpoints.
3. **Synthetic Async Timeout Test Speed:** `test_websocket_unauthenticated_timeout_closes_with_4401` monkeypatches `WS_AUTH_TIMEOUT_SECONDS` to `0.05` so the close-code timeout test finishes immediately; production default remains `5` seconds (`WS_AUTH_TIMEOUT_SECONDS = 5`).

---

## 9. Live Cloud Verification Status

All live cloud verifications remain **`NOT VERIFIED`** because no Supabase cloud credentials, Upstash Redis TLS credentials, or Render database URLs are present in the workspace (`.env` files intentionally omitted). No cloud verification results were fabricated or simulated as live passes.

| Cloud Component | Status | Exact Credentials / Owner Action Required Before Live Verification |
|---|---|---|
| **Supabase PostgreSQL (`FORCE ROW LEVEL SECURITY`, `pmp_app_runtime` `NOBYPASSRLS`, append-only `audit_events`, WS provisioning under RLS, Supavisor port `6543` pooling isolation)** | **NOT VERIFIED** (`REQUIRED ACTION`) | Provision Supabase project DB, execute migrations as migration owner (`SUPABASE_DB_*` direct/session connection), execute `backend/scripts/postgres_least_privilege_role.sql` creating `pmp_app_runtime` with a generated secret, then configure `SUPABASE_DB_HOST`, `SUPABASE_DB_PORT=6543`, `SUPABASE_DB_NAME`, `SUPABASE_DB_USER`, `SUPABASE_DB_PASSWORD`, and `SUPABASE_DB_TRANSACTION_POOLING=True` |
| **Live Supabase Auth JWKS** | **NOT VERIFIED** (`REQUIRED ACTION`) | Configure real `SUPABASE_URL`, `SUPABASE_JWT_ISSUER`, and `SUPABASE_JWKS_URL` (plus frontend `VITE_SUPABASE_URL` / `VITE_SUPABASE_ANON_KEY`) and test real token validation and key rotation against live JWKS |
| **Upstash Redis (`rediss://` TLS, rate limiter, session revocation & `channels_redis`)** | **NOT VERIFIED** (`REQUIRED ACTION`) | Provision Upstash Redis instance and configure TLS `UPSTASH_REDIS_URL=rediss://...` (plus `DJANGO_SETTINGS_MODULE=config.settings.production` staging check) to verify real TLS pooling, distributed Channels layer delivery, and rate limiting |

---

## 10. Unresolved Risks

- **Pre-Launch Cloud Integration Validation:** Real PostgreSQL RLS policy evaluation under Supavisor transaction pooling and live `channels_redis` behavior over `rediss://` on Upstash TLS cannot be proven locally until Owner credentials are supplied and Phase 04 cloud smoke checks execute cleanly (`NOT VERIFIED`).
- **Frontend Bundle Chunk Size Notice:** Vite production build emits a non-blocking Rolldown chunk-size advisory for `dist/assets/index-xhRTbNZg.js` (`533.97 kB` minified / `154.98 kB` gzip) due to vendor bundle size (`react`, `lucide-react`, `@supabase/supabase-js`); route components themselves remain lazy-split (`1.7 kB`–`9.9 kB`).

---

**Final Status:** **`READY FOR OWNER REVIEW`**  
*(Phase 04 remains awaiting explicit Owner review and approval; Phase 05 has NOT started.)*
