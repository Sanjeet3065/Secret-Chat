# PHASE 09 — GROUP AUDIO CALLING
## Final Concurrency, Authorization, Lifecycle Audit & Implementation Report

**Project:** Privacy Messaging Platform  
**Phase:** PHASE 09 — Group Audio Calling  
**Report Date:** December 13, 2026  
**Governance Status:** `READY FOR OWNER REVIEW` *(Not `OWNER APPROVED` — Phase 10 not started)*

---

## 1. Executive Audit Summary & Findings Verified

A focused final concurrency, authorization, LiveKit consistency, webhook ordering, multi-device, and PostgreSQL RLS audit was executed across all Phase 09 modules without rebuilding working functionality or touching Phase 10/11 scope.

Strict governance boundaries were maintained:
- **Phase 09 scope only:** Zero E2EE (`ExternalE2EEKeyProvider` / SFrame) and zero Phase 11 push/status additions.
- **Strictly audio-only:** Enforced in DB constraints (`chk_audio_call_audio_only`), LiveKit grants (`can_publish_sources=["microphone"]`, `room_create=False`, `room_admin=False`), and browser capture constraints (`audio` only, `video: false`).
- **Fixed 5-provider architecture preserved:** Vercel, Render, Supabase (Auth, PostgreSQL, Storage), Upstash Redis, LiveKit Cloud.

### Findings Audited & Verification Disposition
| Audit Area | Outcome | Source Location |
|---|---|---|
| Concurrent initiation lock & idempotent reuse guard | **Defect Confirmed & Fixed** | [group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py) |
| Membership removal vs join/token Read Committed lock race | **Defect Confirmed & Fixed** | [group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py) |
| LiveKit partial failure resilience & revocation/teardown audit events | **Defect Confirmed & Fixed** | [group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py), [services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/services.py) |
| Webhook delayed `participant_left` after rejoin & `participant_joined` resurrection of `LEFT`/`RINGING` | **Defect Confirmed & Fixed** | [services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/services.py), [group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py) |
| Webhook `room_finished` `external_event_id` gap on `RINGING` group calls (`group_missed`) | **Defect Confirmed & Fixed** | [services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/services.py) |
| Multi-device WS self-leave audio session teardown in active secondary tab | **Defect Confirmed & Fixed** | [CallContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/calls/CallContext.tsx) |
| Capacity reservation (`uq_call_participant_one_active`, `max_participants`), `uq_group_call_one_active`, strict audio JWT grants, display-name-only rosters | **Already Satisfied & Re-Verified** | [models.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/models.py), [livekit_gateway.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/livekit_gateway.py) |
| `0005` PostgreSQL RLS non-recursive `SECURITY DEFINER` + append-only `call_events` | **Already Satisfied & Re-Verified (SQL Inspection)** | [0005_group_calls_postgresql_rls.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/migrations/0005_group_calls_postgresql_rls.py) |

---

## 2. Actual Defects Confirmed & Corrections Implemented

1. **Canonical Lock Ordering in `_load_authorized_group_call_for_update()` & `_require_active_group_member_for_call()` ([group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py)):**
   - *Confirmed Defect:* `_load_authorized_group_call_for_update()` read `GroupConversation` / `GroupParticipant` with `for_update=False` before locking `AudioCall`, creating a PostgreSQL `READ COMMITTED` race window where `remove_group_member()` (which locks `GroupConversation` first) could commit removal immediately after the unlocked read, allowing an already-removed member to join or mint a token.
   - *Correction:* Enforced `for_update=True` (locking `GroupConversation` -> `GroupParticipant` -> `AudioCall` -> `AudioCallParticipant`) identically across `initiate_group_call`, `join_group_call`, `decline_group_call`, `leave_group_call`, `end_group_call`, `mint_group_call_token`, and `update_group_call_connection`, matching `backend/apps/groups/services.py` lock order with zero deadlock cycle.
2. **Idempotent `client_call_id` Reuse Guard After Caller Leave/Removal (`initiate_group_call` in [group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py)):**
   - *Confirmed Defect:* Retrying an active call's `client_call_id` re-minted a LiveKit token even if the caller's participant row had already transitioned to `LEFT`/`is_active=False` or `REMOVED`.
   - *Correction:* Restricted token issuance on `client_call_id` retry strictly to `existing.status in ACTIVE_STATUSES and caller_part.is_active and caller_part.state == JOINED`, and rejected `REMOVED` callers with `PermissionDenied`.
3. **Resilient External LiveKit Failure Handling & Explicit Deferred Audit Trail ([group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py) & [services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/services.py)):**
   - *Confirmed Defect:* `_remove_livekit_participant_safe()` and `_safe_delete_livekit_room()` only caught `LiveKitUnavailableError` and silently ignored missing control calls. `leave_group_call` also evicted from LiveKit before finishing all DB updates, and external `LiveKitError` during security cutoffs could abort transaction commits or leave silent cleanup gaps.
   - *Correction:* Updated `_remove_livekit_participant_safe()` and `_safe_delete_livekit_room()` to catch `(LiveKitError, LiveKitUnavailableError)` cleanly with structured warnings, executed DB updates first inside `leave_group_call`, and recorded explicit `AudioCallEvent` entries (`livekit_revocation_pending`, `livekit_room_cleanup_pending`) whenever external SFU eviction or room deletion fails while preserving authoritative DB revocation.
4. **Webhook Anti-Resurrection & Pre-Rejoin Delayed Leave Guard (`process_livekit_webhook` & `join_group_call` in [services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/services.py) & [group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py)):**
   - *Confirmed Defect:* (a) Delayed or un-timestamped `participant_joined` webhooks could reactivate `LEFT`, `DECLINED`, or unjoined `RINGING` group participants (`is_active=True`) without Django authorization; (b) `join_group_call` kept stale `joined_at` across rejoins while clearing `left_at=None`, allowing a delayed `participant_left` webhook from a pre-rejoin disconnect to wrongly mark an active rejoined user `LEFT`; (c) `room_finished` on ringing group calls logged `event_type="group_missed"` which did not match `event_type="missed"` when saving `external_event_id`.
   - *Correction:* Blocked `participant_joined` webhook activation when `call_scope == "group"` and participant lacks `is_active=True` or holds `LEFT`/`DECLINED`/`MISSED`/`REMOVED`; updated `join_group_call` to set `joined_at = now` on rejoin and ignored `participant_left` webhooks with `event_ts < part.joined_at`; fixed `room_finished` to store `external_event_id` on `event_type__in=["missed", "group_missed"]`.
5. **Multi-Device Left Teardown in Active Secondary Session ([CallContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/calls/CallContext.tsx)):**
   - *Confirmed Defect:* Receiving `group_call.participant_left` with `my_participant_state === "left"` while connected on another tab left media teardown solely to LiveKit room departure instead of proactively tearing down local media immediately.
   - *Correction:* Added immediate `teardownMediaSession()` and overlay cleanup when `group_call.participant_left` reports `my_participant_state === "left"` on the connected tab.

---

## 3. Audit Domain Results Matrix

### A. Concurrent Group Initiation Results
- **Test:** `test_concurrent_group_initiation_and_delete_rollback` ([test_group_calls_livekit.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/tests/test_group_calls_livekit.py))
- **Verified Outcomes:**
  - Two simultaneous WS `group_call.initiate` requests in the same group result in strictly `1` active `AudioCall` row, `1` LiveKit room, `group_call.ringing` for the winner, and `error` (`code="call_conflict"`) for the loser.
  - DB partial unique constraint `uq_group_call_one_active` enforces at most one active call per group at the schema level.
  - Idempotent `client_call_id` retry returns `created: False` without extra rooms, and refuses to mint a token once the caller leaves (`is_active=False`).
  - Failed token minting after room provisioning rolls back all DB call rows cleanly and deletes the provisioned LiveKit room cleanly even if `delete_room` raises `LiveKitError`.
  - Group deletion (`delete_group`) prevents subsequent initiation with `PermissionDenied`.
  - Phase 08 individual calls remain unaffected (`test_calls_livekit.py` all passing).

### B. Concurrent Participant Join & Capacity Results
- **Test:** `test_concurrent_join_capacity_idempotency_and_partial_token_failure` + `test_group_call_capacity_ceiling_and_busy_lock`
- **Verified Outcomes:**
  - Setting `GROUP_AUDIO_CALL_MAX_PARTICIPANTS=2` (initiator + 1 free seat) and launching simultaneous WS `group_call.join` requests from two members (`Bob` and `Charlie`) admits **exactly one** (`group_call.joined`) and rejects the other (`call_conflict`), holding total active seats at `2`.
  - Concurrent duplicate `group_call.join` requests from the same already-joined member remain idempotent, keeping `1` participant row, `1` ephemeral `livekit_identity`, and accurate `active_participant_count == 2`.
  - `uq_call_participant_one_active` prevents a user from joining a second group call while active elsewhere (`409 Conflict`).
  - Token minting failure inside `join_group_call` rolls back the participant seat atomically (`active == 2`, zero unauthorized active seats left).

### C. Membership Removal & Blocking Race Results
- **Test:** `test_removal_vs_join_race_and_partial_livekit_eviction` + `test_group_removal_delete_and_block_revocation` + `test_group_call_block_isolation_and_webhooks`
- **Verified Outcomes:**
  - Simultaneous `remove_group_member` vs `group_call.join` serializes deterministically under `GroupConversation` row locking (`for_update=True`). Regardless of winner order, post-race `Bob` holds `is_active=False`, receives `403` on `/token/`, `/join/`, and `/history/`, and cannot restore his seat.
  - Active removal revokes LiveKit participant identity immediately when healthy; when LiveKit control API fails, DB revocation remains atomic and logs explicit `livekit_revocation_pending` / `livekit_room_cleanup_pending` audit events.

### D. Webhook Lifecycle Ordering Results
- **Test:** `test_group_webhook_exhaustive_ordering_and_terminal_protection`
- **Verified Outcomes:**
  - Duplicate `participant_joined`, duplicate `participant_left`, and duplicate `room_finished` (both active `ended` and ringing `group_missed`) return `duplicate: True` without duplicate side effects.
  - `participant_left` followed by delayed earlier-timestamped or un-timestamped `participant_joined` never resurrects `LEFT` or `REMOVED` participants; unjoined `RINGING` members cannot be activated by spoofed webhooks (`stale_inactive_participant`).
  - Explicit Django rejoin followed by a delayed pre-rejoin `participant_left` (`event_ts < part.joined_at`) keeps the rejoined participant active (`stale_out_of_order_leave`).
  - Post-`room_finished` delayed participant webhooks fail closed (`call_already_terminal`).

### E. Multi-Device Participant Policy
- **Policy Implemented:** One user account holds strictly **one participant seat per call** (`uq_call_participant_call_user`) backed by one stable ephemeral `livekit_identity` UUID across reconnections, and at most **one active call seat globally** (`uq_call_participant_one_active`).
- **Behavior Verified:**
  - Joining/initiating sends LiveKit credentials ONLY directly to the requesting socket (`group_call.ringing` / `group_call.joined`); sibling sessions receive token-free WS sync events (`group_call.incoming`, `group_call.participant_joined`, `group_call.declined`, `group_call.participant_left`), dismissing banners or clearing active tabs without passively acquiring microphone access or inflating participant counts.
  - Explicit takeover from a second device reuses the user's single `livekit_identity` (so LiveKit SFU preserves single-seat occupancy and capacity math remains exact).

### F. Partial Failure & Consistency Boundary
- Room provisioned + DB failure / token mint failure -> atomic DB rollback + `_safe_delete_livekit_room`.
- Token issued + client never connects -> initiator/call timeout (`AUDIO_CALL_RING_TIMEOUT_SECONDS = 35s`) or `room_finished` / `expire_overdue_calls` cleans call state.
- LiveKit eviction / room deletion failure during removal/block/end -> authoritative DB state commits (member loses token refresh/rejoin/history access immediately within 0s on backend), LiveKit cleanup failure records explicit `AudioCallEvent` (`livekit_revocation_pending` / `livekit_room_cleanup_pending`), while pre-issued short-lived LiveKit token (`LIVEKIT_TOKEN_TTL_SECONDS = 90s`, capped `300s`) bounds the maximum external SFU residual audio window if control API eviction is unreachable.

### G. PostgreSQL RLS Inspection ([0005_group_calls_postgresql_rls.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/migrations/0005_group_calls_postgresql_rls.py))
- `public.can_access_audio_call(cid UUID)` uses `SECURITY DEFINER`, `STABLE`, `SET search_path = public, pg_temp`, cleanly eliminating circular RLS queries between `audio_calls`, `call_participants`, and `call_events`.
- `anon` and `authenticated` roles have `EXECUTE` explicitly revoked; table-level `ENABLE` + `FORCE ROW LEVEL SECURITY` (`0002`), least-privilege grants (`pmp_app_runtime`, `NOBYPASSRLS` in [postgres_least_privilege_role.sql](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/scripts/postgres_least_privilege_role.sql)), and append-only `call_events` (`SELECT` + `INSERT` only; zero `UPDATE`/`DELETE`) remain intact.
- Delegates group scope visibility to `public.is_active_group_member(c.group_conversation_id)` ([groups/0002](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/groups/migrations/0002_enable_groups_postgresql_rls.py)), hiding both active and historical group calls from removed/departed members at the DB policy layer.

---

## 4. Complete Post-Remediation Verification Results

All checks ran cleanly **after the final code and test edits**:

### Backend Suite
| Check | Scope / Classification | Observed Result |
|---|---|---|
| `.\.venv\Scripts\ruff.exe check .` | Static lint | **PASS** — `All checks passed!` (`0` errors) |
| `.\.venv\Scripts\python.exe manage.py check --settings=config.settings.test` | Django config check | **PASS** — `System check identified no issues (0 silenced).` |
| `.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings.test` | Migration consistency | **PASS** — `No changes detected` |
| `.\.venv\Scripts\python.exe -m pytest -v` | Full regression (Unit, Integration, Concurrency, In-Memory WS/Redis/LiveKit) | **PASS** — **`84 passed, 2 warnings in 13.43s`** *(Python 3.14 Daphne `WindowsSelectorEventLoopPolicy` deprecation warnings only)* |

Test categorization across [test_group_calls_livekit.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/tests/test_group_calls_livekit.py) (`11` tests):
- **Unit / Schema / SQL Inspection (2):** `test_group_calls_rls_and_schema_sql`, `test_group_call_db_constraints`.
- **Integration & Privacy Boundaries (4):** `test_group_call_lifecycle_privacy_and_strict_jwt`, `test_group_call_capacity_ceiling_and_busy_lock`, `test_group_removal_delete_and_block_revocation`, `test_group_call_block_isolation_and_webhooks`.
- **Webhook State Machine Ordering (1):** `test_group_webhook_exhaustive_ordering_and_terminal_protection`.
- **Concurrency, Race & Partial-Failure Recovery (3):** `test_concurrent_group_initiation_and_delete_rollback`, `test_concurrent_join_capacity_idempotency_and_partial_token_failure`, `test_removal_vs_join_race_and_partial_livekit_eviction`.
- **In-Memory Channels WS & Multi-Device (1):** `test_group_call_websocket_signaling_and_multi_device`.

*(Preserved full regression pass across Phase 04–08 suites: `test_calls_livekit.py`, `test_groups_api_privacy.py`, `test_groups_realtime.py`, `test_contacts_safety.py`, `test_messaging_api.py`, `test_messaging_realtime.py`, `test_media_security.py`, `test_websockets.py`, `test_db_security_rls.py`, `test_jwt_auth.py`, `test_phone_privacy.py`, `test_redis_client.py`, `test_profile_api.py`, `test_privacy_api.py`, `test_foundation.py`.)*

### Frontend Suite
| Check | Scope / Classification | Observed Result |
|---|---|---|
| `npm run typecheck` (`tsc -b --noEmit`) | Static TypeScript | **PASS** — `0` errors |
| `npm run lint` (`eslint .`) | Static ESLint | **PASS** — `0` errors, `0` warnings |
| `npm test` (`vitest run`) | Unit + Component UI Integration + `axe-core` Accessibility | **PASS** — **`10` test files, `67` tests passed in `11.46s`** *(4 tests in [groupAudioCalling.test.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/test/groupAudioCalling.test.tsx) + 13 `axe-core` checks `0` violations)* |
| `npm run build` (`tsc -b && vite build`) | Production bundle | **PASS** — `✓ built in 1.37s`; `livekit-client.esm-CuNWup30.js` (`613.08 kB` / `161.28 kB` gzip) |

---

## 5. Remaining Live Infrastructure Gaps (`NOT VERIFIED`)

SQLite + in-memory mocks (`InMemoryLiveKitGateway`, `InMemoryFakeRedis`, `Channels InMemoryChannelLayer`) verify application logic and schema constraints locally, **not** live cloud runtimes:
1. **Live LiveKit Cloud SFU Routing & Capacity Enforcement:** Multi-browser WebRTC audio playback, Opus speech adaptation, STUN/TURN traversal, and live LiveKit SFU `max_participants` / `remove_participant` / `delete_room` network calls are **`NOT VERIFIED`** without `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`.
2. **Live Supabase PostgreSQL RLS & `pmp_app_runtime` Execution:** Runtime PostgreSQL evaluation of `can_access_audio_call(UUID)` + `is_active_group_member(UUID)` under `NOBYPASSRLS` + `FORCE ROW LEVEL SECURITY` (including PostgreSQL-specific concurrency lock behavior vs SQLite) is **`NOT VERIFIED`** without a live Supabase PostgreSQL instance.
3. **Live Upstash Redis `rediss://` Multi-Worker Channels & LiveKit Webhooks:** Cross-worker ASGI Redis pub/sub fanout and live signed HTTPS webhook deliveries to Render remain **`NOT VERIFIED`**.

---

## 6. Final Readiness Recommendation

- **Recommendation:** **`READY FOR OWNER REVIEW`**
- All Phase 09 concurrency, membership-race, webhook ordering, multi-device, partial-failure, privacy, and regression audit checks passed locally. Awaiting explicit owner approval before starting **PHASE 10 — End-to-End Encryption & Privacy Security**.


---

## 7. Final Remediation — LiveKit Revocation Recovery & PostgreSQL RLS Permission Audit

**Audit Status:** `READY FOR OWNER REVIEW` (Phase 09 Complete — Not Marked Owner Approved)

### 7.1 Exact Files Changed / Added in Final Remediation

| File Path | Summary of Change |
|---|---|
| `backend/apps/calls/models.py` | Added `LiveKitPendingCleanup` model (`call_pending_livekit_cleanups`), target shape check constraints, partial active-job unique constraints (`uq_pending_lk_remove_active`, `uq_pending_lk_delete_active`), and `(status, next_retry_at)` due-job index |
| `backend/apps/calls/migrations/0006_livekitpendingcleanup.py` | Django schema migration creating `LiveKitPendingCleanup` and its DB constraints/indexes |
| `backend/apps/calls/migrations/0007_livekit_cleanup_rls_and_fn_hardening.py` | PostgreSQL migration enabling `FORCE ROW LEVEL SECURITY` on `call_pending_livekit_cleanups`, hardening `can_access_audio_call(UUID)`, `is_active_group_member(UUID)`, `is_active_group_admin(UUID)`, and `share_active_group_or_request(UUID)` with `SET search_path = pg_catalog, public`, revoking `EXECUTE` from `PUBLIC`/`anon`/`authenticated`, and granting least-privilege `EXECUTE` to `pmp_app_runtime` |
| `backend/scripts/postgres_least_privilege_role.sql` | Revoked `CREATE ON SCHEMA public` from `PUBLIC` and `pmp_app_runtime`; granted `SELECT, INSERT, UPDATE` on `call_pending_livekit_cleanups`; explicitly revoked `PUBLIC` `EXECUTE` and granted `EXECUTE` to `pmp_app_runtime` on all 4 RLS helper functions |
| `backend/apps/calls/livekit_gateway.py` | Added `_is_livekit_not_found()`; updated `CloudLiveKitGateway.delete_room()` and `remove_participant()` so non-`404`/`not_found` upstream failures raise `LiveKitUnavailableError` instead of being swallowed silently |
| `backend/apps/calls/recovery.py` | Implemented durable cleanup queue: `compute_backoff_seconds()`, `enqueue_pending_livekit_cleanup()`, `execute_livekit_participant_eviction()`, `execute_livekit_room_cleanup()`, and `process_pending_livekit_cleanups()` |
| `backend/apps/calls/services.py` | Routed `_safe_delete_livekit_room()`, `_mark_call_missed_in_tx()`, `_mark_call_terminated_on_block_in_tx()`, `_finalize_stale_call_in_tx()`, and `process_livekit_webhook()` through durable recovery helpers; fixed `transaction.atomic()` outer nesting for `app.allow_call_cleanup` / `app.allow_call_webhook`; wired `expire_overdue_calls(include_stale_active=True)` to drain due LiveKit cleanups |
| `backend/apps/calls/group_services.py` | Replaced silent best-effort removal/deletion blocks in `_end_group_call_in_tx()`, `leave_group_call()`, `revoke_member_from_group_calls()`, and `_handle_block_in_group_call_tx()` with `execute_livekit_room_cleanup()` and `execute_livekit_participant_eviction()` |
| `backend/apps/calls/management/commands/cleanup_stale_calls.py` | Updated output to include resolved/rescheduled/exhausted LiveKit cleanup counts from `expire_overdue_calls(include_stale_active=True)` |
| `backend/apps/calls/management/commands/recover_livekit_cleanups.py` | Added dedicated management command (`--batch-size`, `--force`) for scheduled Render Cron or manual operator recovery |
| `backend/tests/test_group_calls_livekit.py` | Added 3 tests covering durable eviction/room cleanup recovery, exponential backoff & exhaustion alerts, restart persistence, room-mismatch protection, unused `90s` LiveKit token vs SFU exposure, and `0007` RLS/`SECURITY DEFINER` SQL invariants |

### 7.2 Root Causes Identified & Remediated

1. **Unprocessed Append-Only Pending Eviction/Deletion Audit Events + Silent Gateway Catch:**
   - **Root Cause:** Phase 09 previously only inserted immutable `AudioCallEvent` rows (`livekit_revocation_pending` / `livekit_room_cleanup_pending`) when `group_services.py` eviction/deletion failed, Phase 08 `_mark_call_terminated_on_block_in_tx()` and webhook late-join removal silently caught `LiveKitUnavailableError: pass`, and `CloudLiveKitGateway.delete_room()` / `remove_participant()` caught `Exception` globally with `logger.info` even on network/5xx errors. Nothing persisted retry state, backoff schedules, resolution status, or exhaustion alerts, nor re-executed pending cleanups after failures or restarts.
   - **Fix:** Added `CloudLiveKitGateway` error discrimination (`404`/`not_found` treated as idempotent success; transport/5xx errors raise `LiveKitUnavailableError`), persisted queue state in `LiveKitPendingCleanup` (`call_pending_livekit_cleanups`), kept `call_events` strictly append-only (`livekit_revocation_pending` / `livekit_room_cleanup_pending` -> `livekit_cleanup_resolved` / `livekit_cleanup_exhausted`), and wired durable enqueue + worker execution across all Phase 08 & 09 paths.
2. **PostgreSQL `PUBLIC` EXECUTE & `pg_temp` / Schema Object Risks on `SECURITY DEFINER` Helpers:**
   - **Root Cause:** Migration `0005_group_calls_postgresql_rls.py` revoked `EXECUTE` on `can_access_audio_call(UUID)` only from `anon` and `authenticated` without `REVOKE ALL ON FUNCTION ... FROM PUBLIC` (default PostgreSQL `PUBLIC` execute grant remained) and did not explicitly `GRANT EXECUTE ... TO pmp_app_runtime` once restricted; similarly `groups/0002` helpers used `SET search_path = public` without `pg_catalog` first or explicit `PUBLIC` revoke / `pmp_app_runtime` grants, and `can_access_audio_call(cid)` did not exclude `cp_rem.state = 'removed'` on group calls or verify `group_conversations.is_deleted = FALSE`.
   - **Fix:** Preserved applied migrations and added `0007_livekit_cleanup_rls_and_fn_hardening.py` + matching least-privilege statements in `postgres_least_privilege_role.sql`.
3. **Transaction-Local GUC Scope Ordering:**
   - **Root Cause:** `expire_overdue_calls()` and `process_livekit_webhook()` previously entered `rls_elevated_scope(...)` outside `transaction.atomic()`. Under PostgreSQL autocommit mode before `atomic()` opens a transaction, `set_config(..., is_local=true)` resets immediately after the `SELECT set_config` statement.
   - **Fix:** Moved `rls_elevated_scope("app.allow_call_cleanup")` / `rls_elevated_scope("app.allow_call_webhook")` inside `with transaction.atomic():` in `services.py`, `recovery.py`, and `cleanup_stale_calls.py`.

### 7.3 Durable LiveKit Recovery Architecture & Retry Behavior

- **Restart-Safe Queue (`LiveKitPendingCleanup`):** Stores `operation_type` (`remove_participant` | `delete_room`), `target_room_name`, optional `target_livekit_identity`, `status` (`pending` | `resolved` | `exhausted`), `reason`, `attempt_count`, `max_attempts` (default `6`), `next_retry_at`, `last_attempt_at`, `resolved_at`, and sanitized `last_error_code` (exception class name only — zero tokens, room names in logs, auth IDs, or phone numbers).
- **Idempotency & Concurrency:** Partial unique constraints (`uq_pending_lk_remove_active`, `uq_pending_lk_delete_active`) ensure repeated failures on the same live target never duplicate queue entries; `process_pending_livekit_cleanups()` processes bounded batches under `SELECT ... FOR UPDATE SKIP LOCKED` (on PostgreSQL) per-item `transaction.atomic()` savepoints inside `rls_elevated_scope("app.allow_call_cleanup")`.
- **Bounded Exponential Backoff:** Initial enqueue after inline failure records `attempt_count=1` and schedules retry via `compute_backoff_seconds()` (`min(cap, base * 2**(attempt-1))`; defaults: `base = 15s`, `cap = 300s`, yielding `15s -> 30s -> 60s -> 120s -> 240s` across retries 1–5 before exhaustion at `attempt_count >= max_attempts = 6`).
- **Operational Alerting:** Repeated failures log privacy-safe `logger.warning` notices (`call_ref=id[:8]`, `op`, `attempt`, `next_in`, `err`); reaching `max_attempts` sets `status=exhausted`, records `AudioCallEvent(event_type="livekit_cleanup_exhausted")`, and emits `logger.error("ALERT: LiveKit cleanup exhausted ...")` with zero PII or room names.
- **Safety Invariants:**
  - `process_pending_livekit_cleanups()` locks the referenced `AudioCall`, verifies `call.livekit_room_name == item.target_room_name`, verifies no other call owns `target_room_name`, and skips `delete_room` if the call is not in `TERMINAL_STATUSES` — preventing accidental deletion of a different or active room.
  - Recovery NEVER modifies `AudioCallParticipant.is_active` or `state`; revoked participants stay permanently revoked in PostgreSQL even if retries are pending, fail repeatedly, or exhaust.
  - **Execution Model (Existing 5-Provider Stack):** Integrated into `python manage.py cleanup_stale_calls` and dedicated `python manage.py recover_livekit_cleanups [--batch-size N] [--force]` for Render Cron Jobs (without introducing Celery, external queues, or a 6th cloud provider). *Note: Automated Render Cron scheduling must be configured in the live Render service dashboard/blueprint during deployment and was not executed in cloud here.*

### 7.4 Existing Token Exposure & Residual Access Risk Review

- **Token TTL:** All LiveKit participant JWTs (`mint_strict_audio_access_token`) are strictly scoped (`room`, `canPublish=True`, `canPublishSources=["microphone"]`, `canPublishData=False`, zero video/screen-share claims) with `exp - nbf == 90` seconds (`LIVEKIT_TOKEN_TTL_SECONDS = 90`).
- **Residual Access Risk Matrix (Explicit Boundaries):**
  1. **Removed participant holding an unused `<= 90s` LiveKit JWT:** Because LiveKit SFU validates stateless JWTs offline up to `exp`, an unredeemed token issued *before* membership/call removal cannot be individually blacklisted at the SFU prior to connection. **Mitigation:** Token lifetime is bounded to `<= 90s`, and if redeemed before `exp`, LiveKit's `participant_joined` webhook arrives at `POST /api/v1/webhooks/livekit/`, finds `part.state == REMOVED`, refuses seat resurrection (`ignored="removed_participant"`), and triggers `execute_livekit_participant_eviction()` (with durable queue fallback on API failure).
  2. **Removed participant already connected to LiveKit:** When LiveKit Control API is healthy, Django invokes `remove_participant()` immediately during removal/block/leave. Instant SFU disconnect is **NOT guaranteed** if the LiveKit Control API call is slow or fails during a network/service outage — residual audio media stays open up to room termination or successful durable retry (within backoff windows / room timeout).
  3. **Eviction API request fails:** Database immediately marks `AudioCallParticipant(state=REMOVED, is_active=False)`; Django denies token refresh (`POST /token/` -> `403`), rejoin (`POST /join/` and WS `group_call.join` -> `403`), connection state updates (`POST /connection/` -> `403`), and call history/state (`403`), while `LiveKitPendingCleanup(remove_participant)` retries SFU eviction automatically until resolved or exhausted.
  4. **Room deletion API request fails:** Database commits terminal call status immediately (`ENDED`/`CANCELLED`/`MISSED`/`FAILED`), blocks new joins/tokens (`403`/`409`), and queues `LiveKitPendingCleanup(delete_room)` with strict room-name/terminal guards until LiveKit confirms deletion or reports `not_found`. Any late `participant_joined` webhook on a terminal room also invokes `_safe_delete_livekit_room()` cleanly.

### 7.5 PostgreSQL `SECURITY DEFINER` & RLS Hardening Verification Scope

- **`can_access_audio_call(UUID)` & Group Helpers (`0007` + `postgres_least_privilege_role.sql`):**
  - Immutable `SET search_path = pg_catalog, public` (excludes `pg_temp`); all tables and built-ins (`pg_catalog.nullif`, `pg_catalog.current_setting`, `public.*`) explicitly schema-qualified.
  - `REVOKE CREATE ON SCHEMA public FROM PUBLIC` (guarded for managed ownership in migration + explicit in role script) and `REVOKE CREATE ON SCHEMA public FROM pmp_app_runtime` so untrusted roles cannot shadow schema objects.
  - Unconditional `REVOKE ALL ON FUNCTION ... FROM PUBLIC` plus `anon`/`authenticated` revokes and conditional `GRANT EXECUTE ... TO pmp_app_runtime` on `can_access_audio_call(UUID)`, `is_active_group_member(UUID)`, `is_active_group_admin(UUID)`, and `share_active_group_or_request(UUID)`.
  - `call_pending_livekit_cleanups`: `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY`; restricted solely to `app.allow_call_cleanup = 'on'`; `pmp_app_runtime` holds `SELECT, INSERT, UPDATE` only (no `DELETE`).
  - Append-only `call_events` (`SELECT` and `INSERT` policies only; `REVOKE UPDATE, DELETE`) remains intact.
  - Group branch requires `g.is_deleted = FALSE` and `gp.status = 'active'` AND excludes `cp_rem.state = 'removed'`, preventing removed group members or kicked call participants from accessing past or active group call records.

### 7.6 Verification Results & Local Environment Boundaries

| Check | Result | Scope & Conditions |
|---|---|---|
| Backend Lint (`ruff check .`) | **PASS (0 errors)** | Local workspace after final backend edits |
| Django System Check (`manage.py check --settings=config.settings.test`) | **PASS (0 issues)** | Test settings (`SQLite` + in-memory cache/channels) |
| Migration Check (`makemigrations --check --dry-run`) | **PASS (`No changes detected`)** | Verified `0006` + `0007` match models |
| Backend Regression Suite (`pytest -v`) | **87 passed, 0 failed** (`10.13s`) | SQLite in-memory/test DB, `InMemoryFakeRedis`, mocked/in-memory `LiveKitGateway` (`84` prior + `3` new Phase 09 remediation tests) |
| Frontend TypeScript (`npm run typecheck`) | **PASS (0 errors)** | `tsc -b --noEmit` |
| Frontend Lint (`npm run lint`) | **PASS (0 errors)** | `eslint .` |
| Frontend Tests (`npm test`) | **10 files, 67 tests passed** (`11.05s`) | Vitest + React Testing Library + axe-core |
| Frontend Production Build (`npm run build`) | **PASS (`1.28s`)** | `tsc -b && vite build` |
| Live PostgreSQL Runtime `NOBYPASSRLS` & `0007` Execution | **NOT VERIFIED** | Neither `psql`, Docker PostgreSQL, nor `backend/.env` PostgreSQL connection exists locally; RLS SQL & role script verified statically via automated inspection tests (`test_postgresql_0007_rls_security_definer_and_least_privilege_sql`), NOT executed against a live Postgres `NOBYPASSRLS` session |
| Live LiveKit Cloud SFU Network Eviction & Room Teardown | **NOT VERIFIED** | `LIVEKIT_URL` / API keys are absent locally; `CloudLiveKitGateway` error-classification logic unit-checked (`_is_livekit_not_found`) and `InMemoryLiveKitGateway` outage injection tested, live SFU WebRTC / Twirp HTTP execution pending staging environment |

**Phase 09 Governance Status:** **`READY FOR OWNER REVIEW`** — Waiting for owner review before Phase 10 (End-to-End Encryption & Privacy Security).
