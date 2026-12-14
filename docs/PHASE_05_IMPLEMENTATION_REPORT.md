# PHASE 05 — Personal Real-Time Chat Implementation & Verification Report

**Project Working Identity:** Privacy Messaging Platform  
**Phase:** `PHASE 05 — Personal Real-Time Chat`  
**Previous Phase:** `PHASE 04 — Backend, Database & API Integration`  
**Execution Date & Timezone:** `2026-12-13` (`UTC+05:30`)  
**Final Status:** **`READY FOR OWNER REVIEW`**  
*(Governance Notice: Phase 05 is NOT self-marked `OWNER APPROVED`. Explicit Owner review and approval are required before starting `PHASE 06 — Contacts & Group Chat`. Live cloud services—Supabase PostgreSQL with `pmp_app_runtime` RLS, live Supabase Auth JWKS, and Upstash Redis `rediss://`—remain `NOT VERIFIED` until staging/production credentials are configured.)*

---

## 1. Executive Summary & Phase Boundaries

Phase 05 implements the complete **one-to-one (1:1) real-time personal messaging** capability across Django REST Framework, Django Channels WebSockets, PostgreSQL models/RLS migrations, Upstash Redis coordination (typing TTL + rate limits), and the React/TypeScript frontend (`ChatsWorkspacePage`).

### Strict Phase Governance Compliance
- **Implemented in Phase 05:** Authorized 1:1 conversations, persistent message storage with monotonic server sequence numbering (`seq_num`), idempotent retry (`client_message_id`), REST cursor pagination (`before_seq` / `after_seq`), real-time WebSocket send/ACK/fan-out, multi-device sync, delivered/read receipts (respecting `PrivacySettings.read_receipts_enabled`), Redis-only typing indicators (`5s` TTL, `2s` emit throttle), replies, edits within configurable window (`900s`), delete-for-me / delete-for-everyone tombstones, forwarding without source conversation leaks, validated emoji reactions, pin/archive/mute conversation preferences, unread counts, and optimistic frontend outbox with reconnect catch-up.
- **Strictly Excluded (Deferred to Approved Future Phases):**
  - Contacts discovery, search directory, contact requests, invites, blocking/reporting -> **Phase 06**
  - Group conversations and group roster -> **Phase 06**
  - Media/image/document uploads and voice notes -> **Phase 07**
  - Audio calling / LiveKit integration (zero video/camera/screen-share) -> **Phases 08–09**
  - Client-side Signal / Double-Ratchet End-to-End Encryption -> **Phase 10**
  - Status updates and Web Push notifications -> **Phase 11**

---

## 2. Existing Architecture Inspected Before Implementation

- **Documentation:** [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md), [PRIVACY_REQUIREMENTS.md](PRIVACY_REQUIREMENTS.md), [DATABASE_DESIGN.md](DATABASE_DESIGN.md), [REALTIME_MESSAGING_ARCHITECTURE.md](REALTIME_MESSAGING_ARCHITECTURE.md), [PHASE_04_BACKEND_ARCHITECTURE.md](PHASE_04_BACKEND_ARCHITECTURE.md), [PHASE_04_EXECUTION_REPORT.md](PHASE_04_EXECUTION_REPORT.md).
- **Backend Phase 04 Foundations Reused:**
  - `backend/apps/common/authentication.py` (`SupabaseJWTAuthentication`, `SupabasePrincipal`)
  - `backend/apps/common/db_context.py` (`rls_user_atomic`)
  - `backend/apps/common/rate_limit.py` (`check_rate_limit`, `enforce_rate_limit`)
  - `backend/apps/common/redis_client.py` (`get_redis_client`, `build_redis_key`, `hash_identifier`)
  - `backend/apps/common/ws_auth.py` (`AuthWebsocketConsumer` single-use ticket + origin + connection cap foundation)
  - `backend/apps/privacy/models.py` (`PrivacySettings`) & `backend/apps/profiles/models.py` (`UserProfile`)
- **Frontend Phase 02–04 Foundations Reused:**
  - `src/app/routes.tsx`, `src/app/layouts/AppShell.tsx`, `src/styles/tokens.css`
  - `src/components/ui/*` (`Avatar`, `Badge`, `Button`, `ConfirmationDialog`, `Drawer`, `DropdownMenu`, `EmptyState`, `ErrorState`, `IconButton`, `ListRowSkeleton`, `SearchField`, `Tabs`, `Tooltip`)
  - `src/lib/apiClient.ts`, `src/lib/env.ts`, `src/modules/media/MediaFoundationDrawer.tsx`

---

## 3. Database Schema, Constraints & PostgreSQL RLS (`apps.messaging`)

### 3.1 Models ([models.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/messaging/models.py))
| Model | Table | Key Constraints, Indexes & Privacy Design |
|---|---|---|
| `DirectConversationAuthorization` | `direct_conversation_authorizations` | Pairwise permission prerequisite (`user_low_auth_id < user_high_auth_id`, unique `pair_hash`, `revoked_at`) preventing arbitrary client `user_id` conversation creation prior to Phase 06 Contacts. |
| `DirectConversation` | `direct_conversations` | Canonical 1:1 thread (`participant_low_auth_id < participant_high_auth_id`, `uq_direct_conv_pair`, `direct_pair_hash`), monotonic `last_seq`, `last_message_at`, `idx_dc_recent_activity`. |
| `ConversationParticipant` | `conversation_participants` | Opaque per-conversation UUID `id` exposed to peers (never exposing `user_auth_user_id`), `last_delivered_seq`, `last_read_seq`, `is_pinned`, `pinned_at`, `archived_at`, `muted_until`, `idx_cp_user_inbox`, `idx_cp_conv_user`. |
| `DirectMessage` | `direct_messages` | `uq_direct_msg_conv_seq` `(conversation, seq_num)`, `uq_direct_msg_idempotency` `(conversation, sender_auth_user_id, client_message_id)`, `idx_direct_msg_conv_seq_desc` / `asc`, optional self-FK `reply_to_message` (`SET_NULL`), `is_forwarded`, `edited_at`, `deleted_for_everyone_at`. |
| `MessageUserHide` | `message_user_hides` | Per-user `Delete for me` ledger synced across the user's devices (`uq_msg_hide_user`). |
| `MessageReceipt` | `message_receipts` | Recipient-owned delivery/read timestamps (`uq_msg_receipt_recipient`, `idx_rcpt_conv_recip_seen`, `idx_rcpt_conv_recip_deliv`). |
| `MessageReaction` | `message_reactions` | One validated emoji per user per message (`uq_msg_reaction_user`, `idx_msg_reaction_msg`). |

*Note:* `MESSAGE_MAX_LENGTH = 4000`, `MESSAGE_EDIT_WINDOW_SECONDS = 900`, `RECIPIENT_TOKEN_TTL_SECONDS = 3600` configured in [base.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/config/settings/base.py). `DirectConversationAdmin` ([admin.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/messaging/admin.py)) is superuser-only metadata (`DirectMessage` content is deliberately never registered in Django Admin).

### 3.2 Migrations & Least-Privilege PostgreSQL RLS
- `backend/apps/messaging/migrations/0001_initial.py`: Creates all 7 tables, check constraints, unique constraints, and pagination/unread indexes.
- `backend/apps/messaging/migrations/0002_enable_messaging_postgresql_rls.py`:
  - Revokes `anon` and `authenticated` PostgREST table grants and applies `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` across all 7 messaging tables.
  - Uses non-recursive membership predicates directly on `direct_conversations` (`participant_low_auth_id` / `participant_high_auth_id`) matched against `NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid`.
  - Enforces append-only `direct_messages` (**no `DELETE` policy**; updates restricted to sender), owner-scoped `message_user_hides`, recipient-only writes on `message_receipts`, and extends `user_profiles` `FOR SELECT` safely to active direct conversation/authorization peers while keeping `INSERT`/`UPDATE` strictly owner-only.
  - Full `reverse_code` rollback included.
- [postgres_least_privilege_role.sql](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/scripts/postgres_least_privilege_role.sql): Grants `pmp_app_runtime` (`NOBYPASSRLS`) `SELECT, INSERT, UPDATE` (no `DELETE`) on `direct_messages` and CRUD on the remaining 6 messaging tables.

---

## 4. REST API Implementation (`/api/v1/`)

All routes require `IsSupabaseAuthenticated` (`SupabaseJWTAuthentication`), execute inside `rls_user_atomic(principal.auth_user_id)`, enforce server-side membership/ownership and Redis rate limits, and scrub phone numbers/JWTs/tokens:

| Endpoint | Method(s) | Purpose & Key Guardrails |
|---|---|---|
| `/api/v1/conversations/` | `GET`, `POST` | `GET`: batch-loads active/pinned/archived direct threads (`filter=all\|pinned\|archived`, `q`), zero N+1 queries (`SafePageNumberPagination`). `POST`: validates strict `CreateDirectConversationSerializer` allowing **only** server-signed actor-bound HMAC `recipient_token` (rejects raw IDs/phones with `400`; rejects forged/expired/ungranted tokens with `403`); returns `201` on creation or `200` on dedup match. |
| `/api/v1/conversations/<uuid:conversation_id>/` | `GET` | Returns thread detail for authorized participants (`403` for non-participants). |
| `/api/v1/conversations/<uuid:conversation_id>/preferences/` | `PATCH` | Per-participant pin, archive, mute/clear-mute (`ConversationPreferencesSerializer`); broadcasts `conversation.updated` to caller's user channel group. |
| `/api/v1/conversations/<uuid:conversation_id>/messages/` | `GET`, `POST` | `GET`: cursor pagination via `before_seq` (older pages) or `after_seq` (reconnect/gap recovery), excluding `MessageUserHide` rows and redacting deleted content. `POST`: persists message cleanly (commit-before-broadcast), supports `client_message_id` idempotency (`200` on duplicate, `201` on new), validates `reply_to_message_id` inside the **same** conversation, clears typing state, and broadcasts `message.sent` + `message.created`. |
| `/api/v1/conversations/<uuid:conversation_id>/delivered/` | `POST` | Recipient acknowledges delivery (`up_to_seq`), broadcasts `message.delivered` to sender sessions. |
| `/api/v1/conversations/<uuid:conversation_id>/read/` | `POST` | Advances caller's `last_read_seq` and clears caller unread badge across devices (`conversation.updated`); writes `seen_at` and emits `message.read` to peer **only if** caller's `PrivacySettings.read_receipts_enabled` is `True`. |
| `/api/v1/messages/<uuid:message_id>/` | `PATCH` | Sender edits own non-deleted message within `MESSAGE_EDIT_WINDOW_SECONDS` (`900s`, `400` validation error if expired); emits `message.updated`. |
| `/api/v1/messages/<uuid:message_id>/delete/` | `POST` | `scope="me"` creates caller `MessageUserHide` row (`user_<uid>` event); `scope="everyone"` (sender-only) blanks stored `content`, sets `deleted_for_everyone_at`, removes reactions/reply previews cleanly, and emits `message.deleted`. |
| `/api/v1/messages/<uuid:message_id>/forward/` | `POST` | Forwards eligible non-deleted message into an authorized `target_conversation_id` (`is_forwarded=True`, stripped source metadata/origin IDs, idempotent `client_message_id`). |
| `/api/v1/messages/<uuid:message_id>/reactions/` | `POST`, `DELETE` | Sets/toggles validated emoji (`SUPPORTED_REACTIONS`: `👍`, `❤️`, `😂`, `😮`, `😢`, `🙏`, `🔥`, `🎉`, `✅`, `👀`) or removes via `DELETE` / `emoji=null`; emits `message.reaction.updated`. |

*REST Rate Limits (`apps/messaging/views.py`):* `conv_list` `120/60s`, `conv_create` `30/60s`, `conv_detail` `120/60s`, `conv_prefs` `60/60s`, `msg_history` `120/60s`, `msg_send` `60/60s`, `msg_receipt` `120/60s`, `msg_edit` `60/60s`, `msg_delete` `60/60s`, `msg_react` `120/60s`.

---

## 5. WebSocket Protocol Contract (`/ws/v1/connect/`)

Built directly on Phase 04 `AuthWebsocketConsumer` ([ws_auth.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/common/ws_auth.py)) + [ws_handlers.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/messaging/ws_handlers.py) + [realtime.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/messaging/realtime.py):

- **Transport & Security Boundaries Retained:** URL query tokens rejected (`4400`), Origin checked against `WS_ALLOWED_ORIGINS` (`4403`), single-use SHA-256 ticket via first frame `auth.authenticate` (`4401` on invalid/replayed/timeout), `16384`-byte (`WS_MAX_FRAME_BYTES`) frame cap (`payload_too_large`), max 5 sockets/user (`4429`). Legacy Phase 04 `msg.send` continues returning `unsupported_phase_operation`.
- **Channel Subscriptions:** Authenticated sockets auto-join `user_<auth_user_id>` (multi-device sync) and every authorized `conv_<conversation_id>` group. Viewer-relative `is_from_self` and `reacted_by_me` fields are computed inside `messaging_event()` per connected user without embedding global peer UUIDs.
- **Client -> Server Events (`protocol_version = 1`):**
  - `conversation.sync` (rate limit `60/60s`)
  - `message.send` (rate limit `30/10s`)
  - `message.delivered` / `message.read` (shared scope `ws_msg_receipt`, `60/10s`)
  - `message.edit` / `message.delete` (`ws_msg_mutate`, `30/10s`)
  - `message.react` (`ws_msg_mutate`, `60/10s`)
  - `message.typing` / `message.typing.stop` (`ws_typing`, `20/10s`; Redis TTL `5s`, emit throttle `2s`, zero SQL writes for typing state, auto-cleared on disconnect and message send)
- **Server -> Client Events:**
  - `auth.ready`, `connection.ready`, `message.sent`, `message.created`, `message.delivered`, `message.read`, `message.updated`, `message.deleted`, `message.reaction.updated`, `typing.started`, `typing.stopped`, `conversation.updated`, `pong`, `error`.

---

## 6. Security, Privacy & Encryption Boundary Transparency

1. **Phone-Number & Identity Privacy (`PASS`):**
   - Phone numbers never enter Phase 05 tables, REST serializers, WebSocket events, typing frames, or frontend chat state.
   - Peer identity across REST/WS uses opaque per-conversation UUIDs (`self_participant_id`, `peer_participant_id`, `sender_participant_id`) and display names (`peer_display_name`) only. Raw `auth_user_id` UUIDs are omitted from peer payloads, and no `@handle` or public lookup exists.
2. **XSS-Safe Rendering (`PASS`):**
   - All message bodies render via React text nodes (`MessageBubble.tsx`, `whitespace-pre-wrap break-words`) with zero `dangerouslySetInnerHTML`. Verified in Vitest that `<script>alert("xss")</script>` renders literally as harmless text.
3. **Encryption Boundary Honesty:**
   - **Verified/Active Architecture:** Transport encryption (`HTTPS` / `WSS` TLS in deployment, TLS DB connection options, TLS `rediss://` Redis policy) + PostgreSQL RLS tenant isolation.
   - **Not Implemented in Phase 05:** Server-stored `DirectMessage.content` is readable by authorized database/backend services because client-side Signal / Double-Ratchet E2EE is scoped to **Phase 10**. UI wording in `ChatsWorkspacePage.tsx` accurately states `"Direct thread · Transport secured (HTTPS/WSS)"` and never falsely claims E2EE.

---

## 7. Frontend Implementation (`src/modules/chats/` & `src/lib/apiClient.ts`)

- [apiClient.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/lib/apiClient.ts): Extended cleanly with `'DELETE'` + `204` support and 13 typed Phase 05 methods (`getWsTicket`, `getConversations`, `createOrGetConversation`, `getConversationDetail`, `updateConversationPreferences`, `getConversationMessages`, `sendMessageRest`, `ackConversationDelivered`, `ackConversationRead`, `editMessage`, `deleteMessage`, `forwardMessage`, `toggleMessageReaction`).
- [wsClient.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/chats/wsClient.ts): Manages ticket minting, `ws://`/`wss://` URL building without query tokens, first-frame `auth.authenticate`, `conversation.sync`, `25s` `ping` heartbeat, bounded exponential backoff with jitter (`500ms`–`30s`), `online` event recovery, and immediate halt on `4401` / `4403`.
- [ChatsWorkspacePage.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/chats/ChatsWorkspacePage.tsx), [MessageBubble.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/chats/components/MessageBubble.tsx), [ForwardMessageDialog.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/chats/components/ForwardMessageDialog.tsx):
  - Preserves Phase 02 visual identity, light/dark CSS tokens, single-level responsive mobile/desktop split pane (`hidden lg:flex` list toggle + `"Back to conversations"` button), keyboard shortcuts (`Enter` send, `Escape` cancel), ARIA `role="img"` status indicators (`Sending`, `Sent`, `Delivered`, `Read`, `Failed to send`), offline outbox flush on `connection.ready`, and `after_seq` sequence gap recovery.
  - Displays honest unconfigured state (`"Backend API URL pending"`) when `VITE_API_BASE_URL` is absent, with zero fake sample threads.

---

## 8. Files Created & Modified

### Created Files
- Backend App `backend/apps/messaging/`:
  - `__init__.py`, `apps.py`, `models.py`, `admin.py`, `serializers.py`, `services.py`, `realtime.py`, `views.py`, `urls.py`, `ws_handlers.py`
  - `migrations/__init__.py`, `migrations/0001_initial.py`, `migrations/0002_enable_messaging_postgresql_rls.py`
- Backend Tests:
  - `backend/tests/test_messaging_api.py`
  - `backend/tests/test_messaging_realtime.py`
- Frontend Modules & Tests:
  - `src/modules/chats/types.ts`
  - `src/modules/chats/wsClient.ts`
  - `src/modules/chats/components/MessageBubble.tsx`
  - `src/modules/chats/components/ForwardMessageDialog.tsx`
  - `src/test/chatsMessaging.test.tsx`
- Documentation:
  - `docs/PHASE_05_IMPLEMENTATION_REPORT.md`

### Modified Files
- `backend/config/settings/base.py` (registered `"apps.messaging"`, added `MESSAGE_MAX_LENGTH`, `MESSAGE_EDIT_WINDOW_SECONDS`, `RECIPIENT_TOKEN_TTL_SECONDS`)
- `backend/config/urls.py` (mounted `apps.messaging.urls` under `/api/v1/`)
- `backend/apps/common/ws_auth.py` (added `WS_MAX_FRAME_BYTES`, group subscriptions, and delegation of Phase 05 WS frames + disconnect cleanup)
- `backend/scripts/postgres_least_privilege_role.sql` (added `pmp_app_runtime` grants for all 7 Phase 05 tables)
- `backend/tests/conftest.py` (added `.set(ex, nx)` support to `InMemoryFakeRedis`)
- `src/lib/apiClient.ts` (added Phase 05 DTOs and messaging/WS-ticket methods)
- `src/modules/chats/ChatsWorkspacePage.tsx` (replaced Phase 02 shell with live real-time messaging workspace)

*No new npm or Python dependencies were installed in Phase 05.*

---

## 9. Verification Commands & Observed Results

Every command below ran **after** the final source-code edit in this session with zero skipped or relaxed assertions:

| Command (Working Directory) | Scope | Result | Details |
|---|---|---|---|
| `.\.venv\Scripts\ruff.exe check .` (`backend/`) | Static lint across all Python files | **PASS** | `All checks passed!` (`0` errors) |
| `.\.venv\Scripts\python.exe manage.py check --settings=config.settings.test` (`backend/`) | Django system check | **PASS** | `System check identified no issues (0 silenced).` |
| `.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings.test` (`backend/`) | Migration consistency | **PASS** | `No changes detected` |
| `.\.venv\Scripts\pytest.exe -v` (`backend/`) | Full backend regression (`test_messaging_api.py`, `test_messaging_realtime.py`, + Phase 04 suites) | **PASS** | **`53 passed`** in `2.65s` (Daphne Python 3.14 `WindowsSelectorEventLoopPolicy` deprecation warning only) |
| `npm run typecheck` (repo root) | Strict TypeScript (`tsc -b --noEmit`) | **PASS** | `0` errors |
| `npm run lint` (repo root) | ESLint (`eslint .`) | **PASS** | `0` errors, `0` warnings |
| `npm test` (repo root) | Full Vitest + jsdom + `axe-core` suite | **PASS** | **`6 / 6` test files, `53 / 53` tests passed** in `8.37s` (`chatsMessaging.test.tsx`: `5/5`, `accessibility.test.tsx`: `13/13`, `auth.test.tsx`: `10/10`, `privacyAndRoutes.test.tsx`: `11/11`, `components.test.tsx`: `9/9`, `apiClient.test.tsx`: `5/5`) |
| `npm run build` (repo root) | Production bundle (`tsc -b && vite build`) | **PASS** | Built in `1.12s` (`2395` modules; `ChatsWorkspacePage` chunk `44.84 kB` / `13.02 kB` gzip; pre-existing Vite >500 kB chunk-size advisory from `@supabase/supabase-js` chunk `534.17 kB`) |

---

## 10. Local Performance Measurements & Test Conditions

Measured in-session against local loopback ASGI (`WebsocketCommunicator`, `InMemoryChannelLayer`), local temp-file SQLite (`Django 5.2.20`, `Python 3.14.7`, Windows), in-process `InMemoryFakeRedis`, and synthetic ECDSA JWT tokens (`warm-up = 1 message`):

| Operation | Sample Size | Min (ms) | Median p50 (ms) | p95 (ms) | Max (ms) | Phase 01 Target Context |
|---|---|---|---|---|---|---|
| WS `message.send` -> DB commit -> `message.sent` ACK | `N = 25` | `10.47` | `11.42` | `12.84` | `13.63` | Target: `p95 <= 300 ms` (local loopback only — does not include internet/cloud RTT) |
| WS `message.send` -> Peer `message.created` delivery | `N = 25` | `11.05` | `12.07` | `13.47` | `14.46` | Same local caveat applies |
| REST `GET /api/v1/conversations/<id>/messages/?limit=50` | `N = 20` | `9.61` | `11.78` | `18.65` | `22.17` | Local SQLite baseline |
| REST `GET /api/v1/conversations/` | `N = 20` | `8.63` | `13.20` | `17.53` | `18.52` | Batch query baseline |

*Important Caveat:* These timings confirm minimal application/ORM/serialization overhead on localhost; they do **NOT** prove production network latency over Upstash TLS (`rediss://`), Supavisor PostgreSQL, or Render/Vercel public links.

---

## 11. Local Development Run & Test Instructions

1. **Backend:**
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe manage.py migrate --settings=config.settings.development
   .\.venv\Scripts\pytest.exe -v
   .\.venv\Scripts\uvicorn.exe config.asgi:application --host 127.0.0.1 --port 8000
   ```
   *(Configure `backend/.env` from `backend/.env.example` with Supabase PostgreSQL, `PHONE_HMAC_SECRET`, `SUPABASE_URL`, `UPSTASH_REDIS_URL` before live runs.)*
2. **Frontend:**
   ```powershell
   npm install
   npm test
   npm run dev
   ```
   *(Set `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, and `VITE_API_BASE_URL` in `.env` for live backend testing.)*

---

## 12. External Cloud Verification Status & Known Limitations

| Area | Verification Status | Reason / Remaining Requirement |
|---|---|---|
| Local backend unit, API, RLS SQL, WS multi-device, typing TTL, rate-limit tests | **`PASS`** | Executed via `pytest -v` (`53 / 53` passed) against SQLite + `InMemoryFakeRedis` + `InMemoryChannelLayer`. |
| Frontend TypeScript, ESLint, unit/integration UI tests, XSS check, `axe-core` audit, Vite build | **`PASS`** | Executed across `tsc`, `eslint`, `vitest run` (`53 / 53` passed), `vite build`. |
| Live Supabase PostgreSQL RLS (`pmp_app_runtime` `NOBYPASSRLS` & `FORCE ROW LEVEL SECURITY`) | **`NOT VERIFIED`** | No live Supabase DB credentials are present in this workspace. Owner must run `manage.py migrate` + `postgres_least_privilege_role.sql` on staging/prod Postgres. |
| Live Supabase Auth JWKS network fetch & session checks | **`NOT VERIFIED`** | No live Supabase project credentials/SMS provider active locally. |
| Live Upstash Redis TLS (`rediss://`) & multi-worker `channels_redis` fan-out | **`NOT VERIFIED`** | No live Upstash Redis credentials present; tested locally with `InMemoryChannelLayer` and `InMemoryFakeRedis`. |
| **Phase 06 Dependency (Known Product Limitation)** | **`OPEN HANDOFF`** | Because public user directories, `@handles`, and phone searches are forbidden and Contacts belongs to **Phase 06**, `POST /api/v1/conversations/` only accepts server-signed `recipient_token` backed by `DirectConversationAuthorization`. The UI `/chats` sidebar cleanly lists authorized 1:1 threads and links uninitiated users to `/contacts`, awaiting Phase 06 contact requests/invitations to mint tokens end-to-end. |

---

**FINAL PHASE 05 STATUS:** **`READY FOR OWNER REVIEW`**
