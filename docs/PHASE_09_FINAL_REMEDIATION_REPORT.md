# PHASE 09 — FINAL REMEDIATION REPORT
## LiveKit Revocation Recovery & PostgreSQL RLS Permission Audit

**Project:** Privacy Messaging Platform  
**Phase:** PHASE 09 — Group Audio Calling *(Final Remediation Audit Only)*  
**Report Date:** December 13, 2026  
**Governance Status:** `READY FOR OWNER REVIEW` *(Not `OWNER APPROVED` — Phase 10 not started)*  
**Parent Phase Report:** [PHASE_09_IMPLEMENTATION_REPORT.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_09_IMPLEMENTATION_REPORT.md#L154-L231)

---

## 1. Strict Governance & Architecture Verification

- **Scope Enforced:** Phase 09 (`LiveKit Revocation Recovery & PostgreSQL RLS Permission Audit`) only. Zero Phase 10 E2EE/SFrame features, zero Phase 11 push notifications/status features, and zero video-calling features were added.
- **Strictly Audio-Only Preserved:** `chk_audio_call_audio_only` DB constraint, `can_publish_sources=["microphone"]` / `can_publish_data=False` LiveKit token grants, and strict audio call scopes remain intact.
- **Fixed Five-Provider Stack Preserved:** Vercel, Render, Supabase, Upstash Redis, LiveKit Cloud — zero sixth hosting providers, external queues, or billing services introduced.

---

## 2. Exact Files Changed / Added in Final Remediation

| File | Change Summary |
|---|---|
| [models.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/models.py#L302-L392) | Added `LiveKitPendingCleanup` (`db_table = "call_pending_livekit_cleanups"`), `chk_pending_lk_op_type`, `chk_pending_lk_status`, `chk_pending_lk_target_shape`, active partial unique constraints (`uq_pending_lk_remove_active`, `uq_pending_lk_delete_active`), and `(status, next_retry_at)` due-job index (`idx_pending_lk_status_due`) |
| [0006_livekitpendingcleanup.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/migrations/0006_livekitpendingcleanup.py) | Django schema migration creating `LiveKitPendingCleanup` table, constraints, and index |
| [0007_livekit_cleanup_rls_and_fn_hardening.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/migrations/0007_livekit_cleanup_rls_and_fn_hardening.py) | PostgreSQL RLS & `SECURITY DEFINER` hardening migration enabling `FORCE ROW LEVEL SECURITY` on `call_pending_livekit_cleanups` (`app.allow_call_cleanup = 'on'` only), hardening `can_access_audio_call(UUID)`, `is_active_group_member(UUID)`, `is_active_group_admin(UUID)`, and `share_active_group_or_request(UUID)` (`SET search_path = pg_catalog, public`, excluding `pg_temp`), revoking `EXECUTE` from `PUBLIC`/`anon`/`authenticated`, and granting least-privilege `EXECUTE` to `pmp_app_runtime` |
| [postgres_least_privilege_role.sql](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/scripts/postgres_least_privilege_role.sql) | Revoked `CREATE ON SCHEMA public` from `PUBLIC` and `pmp_app_runtime`, granted `SELECT, INSERT, UPDATE` on `call_pending_livekit_cleanups`, and added explicit `REVOKE ... FROM PUBLIC` + `GRANT EXECUTE ... TO pmp_app_runtime` on all 4 RLS helper functions |
| [livekit_gateway.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/livekit_gateway.py) | Added `_is_livekit_not_found()`; updated `CloudLiveKitGateway.delete_room()` and `remove_participant()` so non-`404`/`not_found` upstream failures raise `LiveKitUnavailableError` rather than being swallowed quietly |
| [recovery.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/recovery.py) | Implemented durable cleanup queue engine: `compute_backoff_seconds()`, `enqueue_pending_livekit_cleanup()`, `execute_livekit_participant_eviction()`, `execute_livekit_room_cleanup()`, and `process_pending_livekit_cleanups()` |
| [services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/services.py) | Wired `_safe_delete_livekit_room()`, `_mark_call_missed_in_tx()`, `_mark_call_terminated_on_block_in_tx()`, `_finalize_stale_call_in_tx()`, and `process_livekit_webhook()` through durable recovery helpers; fixed `with transaction.atomic():` outer nesting around `rls_elevated_scope("app.allow_call_cleanup")` and `rls_elevated_scope("app.allow_call_webhook")`; wired `expire_overdue_calls(include_stale_active=True)` to process due LiveKit cleanups |
| [group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py) | Replaced manual removal/deletion blocks in `_end_group_call_in_tx()`, `leave_group_call()`, `revoke_member_from_group_calls()`, and `_handle_block_in_group_call_tx()` with `execute_livekit_room_cleanup()` and `execute_livekit_participant_eviction()` |
| [cleanup_stale_calls.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/management/commands/cleanup_stale_calls.py) | Updated command output to include resolved/rescheduled/exhausted LiveKit cleanup counts returned by `expire_overdue_calls(include_stale_active=True)` |
| [recover_livekit_cleanups.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/management/commands/recover_livekit_cleanups.py) | Created dedicated management command (`--batch-size`, `--force`) for Render Cron scheduling or manual operator cleanup recovery |
| [test_group_calls_livekit.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/tests/test_group_calls_livekit.py) | Added `test_durable_livekit_revocation_recovery_backoff_exhaustion_and_restart`, `test_removed_participant_unused_token_and_connected_sfu_exposure`, and `test_postgresql_0007_rls_security_definer_and_least_privilege_sql` |

---

## 3. Root Causes Identified & Fixed

1. **Pending LiveKit Operations Were Write-Only Audit Records (Plus Swallowed Cloud Errors):**
   - **Root Cause:** Group removal/end/block handlers previously wrote immutable `AudioCallEvent` rows (`livekit_revocation_pending` / `livekit_room_cleanup_pending`), while `_mark_call_terminated_on_block_in_tx()` and late-join removal inside `process_livekit_webhook()` ignored `LiveKitUnavailableError`. Furthermore, `CloudLiveKitGateway.delete_room()` and `remove_participant()` caught `Exception` globally with `logger.info`, preventing failed cloud HTTP calls from triggering fallback recovery. No worker or queue existed to retry pending evictions or room deletions across restarts.
   - **Fix:** Differentiated `404`/`not_found` from real upstream errors in `CloudLiveKitGateway`, added persistent `LiveKitPendingCleanup` rows preserving append-only `call_events`, and wired every Phase 08 & 09 teardown/revocation path to enqueue and process retries durably.
2. **PostgreSQL `PUBLIC` `EXECUTE` & Mutable Search-Path / Removed-Member Edge Cases:**
   - **Root Cause:** Migration `0005_group_calls_postgresql_rls.py` revoked `EXECUTE` on `can_access_audio_call(UUID)` only from `anon` and `authenticated` while leaving default `PUBLIC` `EXECUTE` in place and omitting explicit `GRANT EXECUTE ... TO pmp_app_runtime`; `groups/0002` helpers also used `SET search_path = public` without `pg_catalog` first or `PUBLIC` revoke, and `can_access_audio_call()` did not explicitly exclude `cp_rem.state = 'removed'` on group calls or verify `g.is_deleted = FALSE`.
   - **Fix:** Kept existing applied migrations untouched and added `0007_livekit_cleanup_rls_and_fn_hardening.py` + `postgres_least_privilege_role.sql` updates.
3. **Autocommit Local-Setting Reset Before `transaction.atomic()`:**
   - **Root Cause:** `expire_overdue_calls()`, `process_livekit_webhook()`, and `cleanup_stale_calls.py` entered `rls_elevated_scope(...)` before opening `transaction.atomic()`, which would allow PostgreSQL `set_config(..., is_local=true)` to expire on autocommit prior to the atomic block.
   - **Fix:** Wrapped `rls_elevated_scope("app.allow_call_cleanup")` and `rls_elevated_scope("app.allow_call_webhook")` cleanly inside `with transaction.atomic():`.

---

## 4. Durable LiveKit Recovery Implementation Details

- **Model & Concurrency (`LiveKitPendingCleanup` / `recovery.py`):**
  - Partial unique constraints prevent duplicate active/exhausted records per `(operation_type, target_room_name, target_livekit_identity)` or `(operation_type, target_room_name)`.
  - `process_pending_livekit_cleanups()` selects due `PENDING` rows ordered by `(next_retry_at, created_at, id)` and acquires per-row locks via `SELECT ... FOR UPDATE SKIP LOCKED` (when supported on PostgreSQL) inside per-item savepoints + `rls_elevated_scope("app.allow_call_cleanup")`.
- **Bounded Exponential Backoff & Exhaustion Alerting:**
  - Initial failure sets `attempt_count = 1` and schedules `next_retry_at = now + 15s` (`compute_backoff_seconds()` = `min(cap, base * 2**(attempt-1))`; defaults: `base = 15s`, `cap = 300s`, giving `15s -> 30s -> 60s -> 120s -> 240s` before `max_attempts = 6`).
  - Intermediate failures log privacy-safe `logger.warning` notices; hitting `max_attempts` transitions `status` to `EXHAUSTED`, appends `AudioCallEvent(event_type="livekit_cleanup_exhausted")`, and emits `logger.error("ALERT: LiveKit cleanup exhausted ...")` (contains `op`, `call_ref=id[:8]`, `attempts`, `err` — zero phone numbers, auth IDs, tokens, or raw room names).
- **Safety Guards:**
  - `process_pending_livekit_cleanups()` locks the associated `AudioCall`, verifies `call.livekit_room_name == item.target_room_name` and confirms no other call uses `target_room_name`, and refuses `delete_room` if the call is not in `TERMINAL_STATUSES` (preventing accidental deletion of a different or active room).
  - Recovery never modifies `AudioCallParticipant.is_active` or `state` — revoked access stays permanently revoked in PostgreSQL even while cleanup retries are pending, delayed, or exhausted.
- **Render Execution Path:** Runs inside `python manage.py cleanup_stale_calls` (`expire_overdue_calls(include_stale_active=True)`) and standalone `python manage.py recover_livekit_cleanups [--batch-size N] [--force]`. *Cloud Render Cron scheduling remains a deployment step outside this local workspace.*

---

## 5. Token Exposure & Residual Access Risk Assessment

All LiveKit tokens (`mint_strict_audio_access_token`) are microphone-only (`canPublish=True`, `canPublishSources=["microphone"]`, `canPublishData=False`) with `exp - nbf == 90` seconds (`LIVEKIT_TOKEN_TTL_SECONDS = 90`).

| Scenario | Immediate Behavior & Residual Risk | Fail-Closed Guarantees |
|---|---|---|
| Removed participant holds an unused `<= 90s` JWT | Stateless LiveKit JWTs cannot be individually blacklisted at the SFU before redemption up to `exp` (`<= 90s`). | On connection within the `<= 90s` window, `participant_joined` webhook finds `part.state == REMOVED`, blocks DB resurrection, and immediately calls `execute_livekit_participant_eviction()` (enqueueing durable retry on failure). |
| Removed participant already connected to LiveKit | When reachable, `remove_participant()` kicks immediately. Instant disconnect is **not guaranteed** if LiveKit Control API fails during a network outage. | Audio media exposure stays bounded until recovery worker retry succeeds or room expires; DB denies `POST /token/`, `POST /join/`, `POST /connection/`, and call history (`403`). |
| Eviction API request fails | External SFU session may linger briefly until retry succeeds or `empty_timeout` / room teardown occurs. | `AudioCallParticipant` commits `state=REMOVED, is_active=False`; `LiveKitPendingCleanup(remove_participant)` persists in PostgreSQL and retries automatically. |
| Room deletion API request fails | LiveKit room instance may persist until retry succeeds or `empty_timeout` triggers. | Database commits terminal status immediately, denies new tokens/joins (`403`/`409`), queues `LiveKitPendingCleanup(delete_room)` with strict room/terminal verification, and deletes on late `participant_joined` webhooks. |

---

## 6. PostgreSQL `SECURITY DEFINER` & RLS Audit

- **Hardened Helpers (`0007` + `postgres_least_privilege_role.sql`):**
  - `public.can_access_audio_call(UUID)`, `public.is_active_group_member(UUID)`, `public.is_active_group_admin(UUID)`, and `public.share_active_group_or_request(UUID)` declare `SET search_path = pg_catalog, public` (no `pg_temp`) and schema-qualify all table and `pg_catalog.*` references.
  - `REVOKE CREATE ON SCHEMA public FROM PUBLIC` (guarded safely in migration `DO $$`) and `REVOKE CREATE ON SCHEMA public FROM pmp_app_runtime` prevent untrusted object creation/shadowing.
  - `REVOKE ALL ON FUNCTION ... FROM PUBLIC` plus explicit `anon` and `authenticated` revokes and conditional `GRANT EXECUTE ... TO pmp_app_runtime` apply least privilege across all 4 functions.
  - `call_pending_livekit_cleanups`: `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY`, gated solely to `pg_catalog.current_setting('app.allow_call_cleanup', true) = 'on'`, with `SELECT, INSERT, UPDATE` only for `pmp_app_runtime` (zero `DELETE`).
  - Append-only `call_events` (`SELECT` + `INSERT` only, no `UPDATE`/`DELETE`) remains preserved; group call access requires `g.is_deleted = FALSE` and `gp.status = 'active'` and excludes `cp_rem.state = 'removed'`.

---

## 7. Verification Results & Explicit Gaps

| Check | Result | Test Conditions / Scope |
|---|---|---|
| `ruff check .` | **PASS (`All checks passed!`)** | Full backend directory after final backend edit |
| `manage.py check --settings=config.settings.test` | **PASS (`0` issues)** | Django test settings |
| `manage.py makemigrations --check --dry-run` | **PASS (`No changes detected`)** | Verified migrations `0006` & `0007` consistent with models |
| `pytest -v` | **PASS (`87 passed, 0 failed`, `10.13s`)** | SQLite DB, `InMemoryFakeRedis`, in-memory/fault-injected `LiveKitGateway`; includes all 3 new remediation tests |
| `npm run typecheck` (`tsc -b --noEmit`) | **PASS (`0` errors)** | Frontend TypeScript |
| `npm run lint` (`eslint .`) | **PASS (`0` errors)** | Frontend ESLint |
| `npm test` (`vitest run`) | **PASS (`10` files, `67` tests passed, `11.05s`)** | Includes 13 `axe-core` accessibility checks |
| `npm run build` (`tsc -b && vite build`) | **PASS (`1.28s`)** | Production Vite bundle |
| Live PostgreSQL `NOBYPASSRLS` Runtime Proof | **`NOT VERIFIED`** | Neither `psql`, Docker PostgreSQL, nor `backend/.env` Postgres connection is available locally; SQLite does NOT execute Postgres RLS/grants (`0007` & `postgres_least_privilege_role.sql` verified via static SQL inspection assertions only) |
| Live LiveKit Cloud SFU Network Eviction | **`NOT VERIFIED`** | No `LIVEKIT_URL` / API keys in local workspace (`CloudLiveKitGateway` `not_found` classification unit-checked; live SFU WebRTC & Twirp HTTP eviction pending staging) |

**Final Recommendation:** **`READY FOR OWNER REVIEW`** — Waiting for owner approval before starting **PHASE 10 — End-to-End Encryption & Privacy Security**.
