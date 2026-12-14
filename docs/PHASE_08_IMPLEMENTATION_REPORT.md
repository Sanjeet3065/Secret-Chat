# PHASE 08 — INDIVIDUAL AUDIO CALLING
## Final Audit, Remediation, LiveKit Integration, Security & Verification Report

**Project:** Privacy Messaging Platform  
**Phase:** PHASE 08 — Individual Audio Calling  
**Report Date:** December 13, 2026  
**Governance Status:** `READY FOR OWNER REVIEW` *(Not OWNER APPROVED — Phase 09 not started)*

---

## 1. Executive Audit Summary & Governance

A strict verification and remediation audit was executed against the existing Phase 08 individual audio-calling implementation across backend models, migrations, services, LiveKit gateway/webhooks, WebSocket signaling, structured log scrubbing, React/TypeScript call coordination, and pinned dependencies.

Strict governance boundaries were maintained:
- **Phase 08 only:** Zero Phase 09 group audio calling, zero Phase 10 SFrame/media E2EE key distribution, and zero Phase 11 notification/status features were added.
- **Strictly audio-only:** Database constraints, server-side LiveKit token grants, and frontend WebRTC media constraints permit microphone audio only (`video: false`, `can_publish_sources=["microphone"]`) with zero camera, video, or screen-share UI controls.
- **Fixed 5-provider stack preserved:** Vercel (frontend), Render (Django backend), Supabase (Auth, PostgreSQL, Storage), Upstash (Redis), and LiveKit Cloud (WebRTC SFU).

---

## 2. Audit Findings Matrix (Defects Confirmed vs Already Satisfied)

### A. Confirmed Defects Remediated in This Pass

1. **CRITICAL — Concurrent Call Initiation Serialization & DB Active-Participant Exclusivity (`backend/apps/calls/models.py`, `backend/apps/calls/services.py`, `0003`):**
   - *Defect found:* Under Read Committed isolation, simultaneous `POST /api/v1/calls/` or WebSocket `call.initiate` requests targeting the same callee (or parallel double-initiations with different `client_call_id`s) checked `.exists()` without row-level mutual exclusion locks or a DB-level uniqueness constraint on active call participation, and could leave an orphaned LiveKit room if token signing or post-room commits raised.
   - *Fix implemented:*
     - Added `_lock_user_pair_ordered()` locking both participants' `UserProfile` rows in deterministic canonical sorted UUID order (`low_uid < high_uid`) inside `rls_elevated_scope("app.allow_call_cleanup")` to serialize concurrent initiations without deadlocks.
     - Added `AudioCallParticipant.is_active` (`default=True`) and database partial unique constraint `uq_call_participant_one_active` (`UNIQUE (auth_user_id) WHERE is_active = TRUE`) in migration `0003_audiocall_disconnected_at_and_more.py`, catching `IntegrityError` cleanly as `CallConflictError` (`409`).
     - Added automatic `_safe_delete_livekit_room()` rollback cleanup whenever room provisioning or token signing raises before transaction commit.

2. **HIGH — LiveKit Webhook Idempotency, Out-of-Order Join Guards & Terminal Protection (`backend/apps/calls/services.py`, `livekit_gateway.py`, `models.py`):**
   - *Defect found:* `process_livekit_webhook()` ignored `parsed["id"]`, allowing duplicate webhook deliveries to create redundant `AudioCallEvent` rows, and processed `participant_joined` unconditionally even on terminal calls or out-of-order after `participant_left`.
   - *Fix implemented:*
     - Exposed `created_at` unix timestamp from `CloudLiveKitGateway.verify_webhook()`.
     - Added `AudioCallEvent.external_event_id` with partial unique constraint `uq_call_event_external_id`. Duplicate webhook event IDs now short-circuit cleanly with `duplicate: True`.
     - Ignored `participant_joined` / `participant_left` once a call is terminal, blocked stale `participant_joined` when `event_ts < participant.left_at` (or `LEFT` without newer timestamp), and guarded `room_finished` strictly to `ACTIVE_STATUSES`.

3. **HIGH — Stale Accepted/Reconnecting Timeout Enforcement & Connected Duration Accuracy (`backend/apps/calls/services.py`, `config/settings/base.py`, `models.py`):**
   - *Defect found:* `AUDIO_CALL_RECONNECT_WINDOW_SECONDS` (`30s`) existed in settings without enforcement, accepted calls that never connected WebRTC (`connected_at is None`) remained active for `14400s` (`4h`), `update_call_connection_state()` accepted `connected=True` on unaccepted `RINGING` calls, and `RECONNECTING` periods inflated `duration_seconds`.
   - *Fix implemented:*
     - Added `AUDIO_CALL_CONNECT_TIMEOUT_SECONDS` (`45s`, min `15s`) and wired both connect-timeout and `AUDIO_CALL_RECONNECT_WINDOW_SECONDS` into `expire_overdue_calls()` (with per-call savepoints, deterministic `.order_by("id")`, `skip_locked` where supported, safe `call_ref` logging, and `is_active=False` cleanup).
     - Rejected `/connection/` updates on `INITIATED`/`RINGING` calls (`400`).
     - Added `AudioCall.disconnected_at`, `AudioCall.disconnected_seconds`, and shared `_compute_connected_duration_seconds(call, now)` excluding both ringing time and disconnected/reconnecting periods.

4. **HIGH — Block-Reason Privacy Masking & Terminal Block-Check Ordering (`backend/apps/calls/services.py`):**
   - *Defect found:* Calling `accept` / `token` / `connection` on an already-terminated blocked call ran `_mark_call_terminated_on_block_in_tx(..., actor_auth_user_id=None)` before `TERMINAL_STATUSES`, overwriting `ended_by_auth_user_id` to `None`; furthermore, `serialize_call_for_viewer()` checked `and call.ended_by_auth_user_id`, exposing `"blocked"` to the blocked peer whenever `ended_by_auth_user_id` was `None` or over WS.
   - *Fix implemented:* Checked `TERMINAL_STATUSES` before block termination, always masked `end_reason="blocked"` to neutral `"unavailable"` whenever `call.ended_by_auth_user_id != viewer_auth_user_id`, and emitted `"reason": "unavailable"` to the blocked peer over WS. Also added missing `ws_handlers.py` `"forbidden"` error frame when `call.connected`/`call.reconnecting` is block-rejected.

5. **HIGH — Frontend WebSocket Reconnect Churn on Incoming Busy Call (`src/modules/calls/CallContext.tsx`):**
   - *Defect found:* Including `incomingWhileBusy?.id` inside `handleServerCallEvent` dependency array caused `CallProvider`'s WebSocket `useEffect` to disconnect and re-open `/ws/v1/connect/` whenever a second incoming call arrived or cleared.
   - *Fix implemented:* Moved busy-call inspection onto `incomingWhileBusyRef.current`, added terminal/missing handling in `call.state.sync`, prevented stale finished-call banner timers across switched calls, and verified multi-device `call.accepted` dismissal never touches the microphone on secondary tabs.

6. **MEDIUM — Sensitive Room/Identity Log Scrubbing & Exact Frontend Pinning (`backend/apps/common/logging.py`, `package.json`, `package-lock.json`):**
   - *Fix implemented:* Extended `scrub_sensitive_text()` and `PiiRedactingFilter` to redact `pmp-c-...` room strings, `livekit_room_name`, `livekit_identity`, and `livekit_token`. Pinned `"livekit-client": "2.26.3"` in `package.json` cleanly via `npm install --save-exact livekit-client@2.26.3`.

---

### B. Security & Architecture Controls Verified Already Sound (No Functional Rewrite Required)

| Requirement | Verified Source Evidence |
|---|---|
| Strict 1:1 audio-only DB constraints | `backend/apps/calls/models.py`: `chk_audio_call_scope_individual`, `chk_audio_call_audio_only`, `chk_audio_call_distinct_users` |
| Strict LiveKit token grants & ephemeral identity | `backend/apps/calls/livekit_gateway.py`: `mint_strict_audio_access_token()` sets `room_create=False`, `room_list=False`, `room_record=False`, `room_admin=False`, `can_publish_data=False`, `can_publish_sources=["microphone"]`, `sub=participant.livekit_identity`, `name=display_name`, `metadata=""`, TTL `90s` (`<= 300s` in `config/env.py`) |
| Pre-accept callee token block | `backend/apps/calls/services.py`: `mint_call_token_for_participant()` raises `PermissionDenied` (`403`) if callee is still `INITIATED`/`RINGING` |
| Admin PII & room redaction | `backend/apps/calls/admin.py`: `AudioCallAdmin.exclude = ("livekit_room_name", "caller_auth_user_id", "callee_auth_user_id")` |
| PostgreSQL RLS & least-privilege grants SQL | `0002_enable_calls_postgresql_rls.py`: `ENABLE/FORCE ROW LEVEL SECURITY` on `audio_calls`, `call_participants`, `call_events`, append-only `call_events`; matching grants in `postgres_least_privilege_role.sql` |
| Explicit mic gating & lazy SDK chunking | `src/modules/calls/livekitAudioAdapter.ts`, `CallContext.tsx`: `{ audio: ..., video: false }`, lazy `import('livekit-client')`, mic never requested on mount or `call.incoming` |

---

## 3. Stale Call Cleanup & Operational Scheduling Policy

### Lifecycle Timeout Policies (`backend/config/settings/base.py` & `services.py`)
1. **Expired Ringing Calls (`INITIATED` / `RINGING` past `ring_expires_at`, default `35s`):** Marked `MISSED` (`end_reason="ring_timeout"`, `duration=0`, `is_active=False`); LiveKit room deleted; both participants notified.
2. **Accepted Calls Never Connecting (`ACCEPTED` with `connected_at is None` past `AUDIO_CALL_CONNECT_TIMEOUT_SECONDS`, default `45s`):** Marked `FAILED` (`end_reason="connect_timeout"`, `duration=0`, `is_active=False`); LiveKit room deleted.
3. **Temporary Network Interruptions & Reconnecting Calls (`RECONNECTING` past `AUDIO_CALL_RECONNECT_WINDOW_SECONDS`, default `30s`):** Brief drops preserve original `AudioCall` + `livekit_identity`; if recovery exceeds `30s`, marked `FAILED` (`end_reason="reconnect_timeout"`, net connected duration preserved excluding disconnect window, `is_active=False`), room deleted.
4. **Abandoned Long Active Calls (`ACCEPTED` with `connected_at` set past `AUDIO_CALL_STALE_ACTIVE_TIMEOUT_SECONDS`, default `14400s`):** Marked `ENDED` (`end_reason="stale_timeout"`, `is_active=False`), room deleted.
5. **Permanent Disconnects / Left Rooms:** When both joined participants emit `participant_left` webhook cleanly while `ACCEPTED`, server enters `RECONNECTING` immediately; LiveKit `empty_timeout` (`60s`) triggers `room_finished`, closing un-ended rooms cleanly.
6. **Post-Termination Stray Rooms:** Every terminal transition invokes `_safe_delete_livekit_room()`, and cleanup uses per-call savepoints + exception isolation so a single transient LiveKit deletion failure does not block database finalization or subsequent calls.

### Operational Deployment Scheduling (Not Yet Provisioned in Hosted Cron)
- Management command: `python manage.py cleanup_stale_calls` (runs inside `rls_elevated_scope("app.allow_call_cleanup")`).
- *Deployment requirement:* Configure a Render Cron Job (or external worker scheduler) running every `1` minute:
  `cd backend && python manage.py cleanup_stale_calls`
- **Honesty Note:** Lazy inline cleanup executes automatically on call initiation, `/calls/active/`, and `/calls/history/`, whereas background periodic scheduling in Render Cron is **documented here only and NOT yet provisioned/configured in hosted infrastructure**.

---

## 4. Files Created & Modified Across Phase 08

### Created
- `backend/apps/calls/__init__.py`, `apps.py`, `models.py`, `livekit_gateway.py`, `serializers.py`, `services.py`, `views.py`, `urls.py`, `ws_handlers.py`, `admin.py`
- `backend/apps/calls/migrations/0001_initial.py`, `0002_enable_calls_postgresql_rls.py`, `0003_audiocall_disconnected_at_and_more.py`
- `backend/apps/calls/management/commands/cleanup_stale_calls.py`
- `backend/tests/test_calls_livekit.py`
- `src/modules/calls/callContextDef.ts`, `CallContext.tsx`, `CallOverlay.tsx`, `livekitAudioAdapter.ts`
- `src/test/audioCalling.test.tsx`
- `docs/PHASE_08_IMPLEMENTATION_REPORT.md`

### Modified
- `backend/requirements.txt`, `backend/.env.example`, `.env.example`, `package.json` (`"livekit-client": "2.26.3"`), `package-lock.json`
- `backend/config/settings/base.py`, `backend/config/env.py`, `backend/config/urls.py`
- `backend/apps/common/logging.py`, `backend/apps/common/db_context.py`, `backend/apps/common/ws_auth.py`
- `backend/apps/contacts/services.py`
- `backend/scripts/postgres_least_privilege_role.sql`
- `src/lib/apiClient.ts`, `src/modules/chats/types.ts`, `src/modules/calls/types.ts`, `src/modules/calls/CallsPage.tsx`
- `src/modules/chats/ChatsWorkspacePage.tsx`, `src/app/layouts/AppShell.tsx`, `src/app/routes.tsx`

---

## 5. Verification Results (Observed After Final Code Edits)

### Backend (`backend/`)
| Command | Observed Outcome |
|---|---|
| `.\.venv\Scripts\ruff.exe check .` | **PASS** — `All checks passed!` (`0` errors) |
| `.\.venv\Scripts\python.exe manage.py check --settings=config.settings.test` | **PASS** — `System check identified no issues (0 silenced).` |
| `.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings.test` | **PASS** — `No changes detected` |
| `.\.venv\Scripts\pytest.exe -v` | **PASS** — **`73 passed, 2 warnings in 8.92s`** *(Python 3.14 Daphne `WindowsSelectorEventLoopPolicy` deprecation warnings)* |

Phase 08 backend test coverage (`backend/tests/test_calls_livekit.py`, 7 tests):
- `test_calls_rls_and_least_privilege_sql`: RLS policies, append-only `call_events`, `postgres_least_privilege_role.sql`, `AudioCallAdmin` redactions.
- `test_call_initiation_token_security_busy_and_auth`: `401` unauth, `503` unconfigured LiveKit, `403` outsider, idempotent `client_call_id`, strict decoded LiveKit JWT claims, pre-accept `/token/` `403`, busy `409`, wrong-role guards.
- `test_call_lifecycle_duration_cleanup_constraints_and_history_privacy`: ringing vs connected duration, reject/cancel/`MISSED`, cursor pagination (`+00:00` URL encoding), `IntegrityError` DB scope/media check constraints, secret redaction.
- `test_ws_call_signaling_blocking_cutoff_and_webhook_reconciliation`: dual-user Channels WS initiation/acceptance, LiveKit `participant_joined` & `room_finished`, mid-call block termination with neutral `"unavailable"` reason to blocked peer.
- `test_concurrent_initiations_room_rollback_and_db_active_exclusivity`: concurrent WS initiation race against same callee yielding 1 ringing call + 1 `call_conflict`, DB `uq_call_participant_one_active` `IntegrityError`, and rollback room cleanup + HTTP `500` sanitization on token-signing exception.
- `test_block_races_connection_guards_and_privacy_masking`: block vs accept race, ringing `/connection/` `400` rejection, block vs reconnect & `/token/` race, history/WS `"unavailable"` masking for blocked party.
- `test_webhook_duplicate_out_of_order_and_stale_cleanup_policies`: duplicate `external_event_id` idempotency, out-of-order `participant_joined` protection, reconnect `livekit_identity` preservation, `disconnected_seconds` exclusion from call duration, delayed `room_finished` no-op, hung `connect_timeout` cleanup, and room-name / LiveKit-identity log scrubbing.

### Frontend
| Command | Observed Outcome |
|---|---|
| `npm run typecheck` (`tsc -b --noEmit`) | **PASS** — `0` errors |
| `npm run lint` (`eslint .`) | **PASS** — `0` errors, `0` warnings |
| `npm test` (`vitest run`) | **PASS** — **`9` test files passed, `63` tests passed in `11.64s`** |
| `npm run build` (`tsc -b && vite build`) | **PASS** — Built cleanly in `1.14s`; lazy chunk `dist/assets/livekit-client.esm-CuNWup30.js` (`613.08 kB` / `161.28 kB` gzip) |

---

## 6. Local Performance Benchmark & Exact Test Conditions

Executed isolated script `scratch/benchmark_phase08_calls.py` after final remediation (`n = 20` runs across 4 seeded pairs; temporary single-host SQLite DB, `InMemoryLiveKitGateway`, `InMemoryFakeRedis`, `Channels InMemoryChannelLayer`):

| Operation (`n = 20`) | Min (ms) | p50 (ms) | p95 (ms) | Max (ms) |
|---|---|---|---|---|
| `POST /api/v1/calls/` | `36.84` | `46.04` | `79.44` | `198.29` |
| `POST /api/v1/calls/<id>/accept/` | `31.96` | `37.57` | `43.70` | `48.87` |
| `POST /api/v1/calls/<id>/end/` | `25.28` | `29.64` | `45.18` | `45.64` |
| `GET /api/v1/calls/history/?limit=25` | `8.61` | `10.90` | `12.88` | `13.98` |
| WS `call.initiate` → `call.incoming` | `37.81` | `49.04` | `58.59` | `77.11` |

*Condition notice:* Measurements isolate local Django ORM +Channels + in-memory JWT signing overhead only; real end-to-end WebRTC audio establishment time (`p95 <= 3s` engineering target) and WAN jitter/packet loss cannot be measured locally without live LiveKit Cloud SFU and STUN/TURN relays.

---

## 7. Verification Scope & Cloud Verification Matrix

| Verification Scope | Classification | Evidence / Dependency |
|---|---|---|
| API validation, state machine, DB constraints, JWT grants, webhook dedup, log scrub, React UI & `axe-core` | **Locally Verified & Integration Tested** | `pytest` (`73/73`), `vitest` (`63/63`), `ruff`, `tsc`, `eslint`, `vite build` |
| LiveKit JWT signing (`AccessToken`), `WebhookReceiver` SHA-256 verification, Channels WebSocket signaling | **Mock / In-Memory Verified (SDK-backed)** | Real `livekit-api==2.0.1` + `InMemoryLiveKitGateway` + `InMemoryFakeRedis` + `InMemoryChannelLayer` |
| LiveKit Cloud SFU media routing, STUN/TURN audio playback, live microphone/speaker hardware & SFU server grant rejection | **`NOT VERIFIED`** | Requires owner `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` and two real WebRTC browsers |
| LiveKit Cloud HTTPS webhook delivery | **`NOT VERIFIED`** | Requires deployed public HTTPS Render backend URL registered in LiveKit Cloud |
| Supabase PostgreSQL runtime `pmp_app_runtime` (`NOBYPASSRLS`) & `FORCE ROW LEVEL SECURITY` execution | **`NOT VERIFIED`** | Requires live Supabase PostgreSQL instance with migrations + `postgres_least_privilege_role.sql` applied |
| Live Supabase Auth JWKS verification & Upstash `rediss://` multi-worker Channels fanout | **`NOT VERIFIED`** | Requires live Supabase Auth & Upstash Redis credentials |
| Scheduled background execution of `cleanup_stale_calls` | **`NOT VERIFIED`** | Requires Render Cron Job configuration in deployment environment |

---

## 8. Remaining Limitations & Next-Phase Boundaries

1. **Application-Layer Audio E2EE (`ExternalE2EEKeyProvider` / SFrame):** Phase 08 uses WebRTC DTLS-SRTP transport security (`dtls_srtp_transport`); end-to-end encrypted media frames are deferred to Phase 10.
2. **Group Audio Calling:** Excluded via `chk_audio_call_scope_individual`; deferred to Phase 09.
3. **Browser Hardware Audio Quality:** Real echo cancellation, jitter adaptation, and TURN fallback require staging verification against LiveKit Cloud.

---

## 9. Recommendation

**Status:** **`READY FOR OWNER REVIEW`**  
Phase 08 audit findings are remediated and verified locally. Awaiting explicit owner review and approval before beginning **PHASE 09 — Group Audio Calling**.
