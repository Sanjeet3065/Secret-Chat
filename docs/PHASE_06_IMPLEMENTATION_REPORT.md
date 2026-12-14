# PHASE 06 IMPLEMENTATION REPORT — CONTACTS & GROUP CHAT

**Project:** Privacy Messaging Platform (neutral working title)  
**Phase:** PHASE 06 — Contacts & Group Chat  
**Governance Status:** `READY FOR OWNER REVIEW` (Phase 06 is **NOT** `OWNER APPROVED`; Phase 07 has **NOT** started)

---

## 1. Executive Summary

Phase 06 implements consent-based contact management, revocable/QR contact invitations, privacy-preserving opt-in discovery, private local nicknames, backend-enforced blocking and confidential reporting, full group lifecycle & admin governance, strict display-name-only ordinary group rosters, and real-time multi-member group messaging over Django REST Framework, Django Channels WebSockets, and Upstash-compatible Redis typing coordination.

All local automated verification passed after the final edits:
- **Backend:** `ruff check .` passed, Django system checks passed (`0 issues`), `makemigrations --check --dry-run` detected no unmigrated changes, and `pytest` passed **62/62 tests**.
- **Frontend:** `npm run typecheck`, `npm run lint` (`0 errors`), `npm test` (**7 test files / 57 tests passed**, including `axe-core` accessibility audits), and `npm run build` (`vite build` in `1.05s`) all passed.
- **Cloud Services (`NOT VERIFIED`):** Live Supabase PostgreSQL RLS execution, live Supabase Auth JWKS verification, and live Upstash Redis `rediss://` / multi-instance `channels_redis` fanout remain **NOT VERIFIED** locally because real cloud credentials are not configured in this environment.

---

## 2. Roadmap & Phase Boundary Compliance

- Implemented **Phase 06 ONLY** inside the approved 12-phase roadmap without renaming, reordering, skipping, or merging phases.
- **No Phase 07 media uploads:** `GroupConversationDto.photo_upload_supported` is `false`; the Group Settings drawer explicitly notes that group photo uploads are unavailable pending secure media storage.
- **No Phase 08–09 audio/video calls, Phase 10 E2EE, or Phase 11 push/status:** Calling controls remain deferred; `GroupConversation.current_key_epoch`, `GroupParticipant.joined_epoch`, and `GroupMessage.key_epoch` are structural metadata placeholders for future key rotation, and messages currently remain server-readable in PostgreSQL until Phase 10 client-side E2EE.
- **Neutral UI identity:** No `"Vespera"` branding, phase labels, developer reports, or WhatsApp/Telegram/Signal/Discord UI cloning appear in the user-facing application.

---

## 3. Repository Inspection & Architectural Alignment

Inspected and reused Phase 01–05 foundations:
- **Shared Capabilities:** Extracted HMAC-SHA256 timed capability token utilities (`derive_capability_signing_key`, `sign_capability_token`, `verify_capability_token`) into `backend/apps/common/capability_tokens.py` and refactored `backend/apps/messaging/services.py` to share them without altering recipient authorization semantics.
- **PostgreSQL Transaction-Local RLS Helpers:** Preserved `set_rls_user_context()` and added `rls_elevated_scope(*flag_names)` in `backend/apps/common/db_context.py` for narrowly scoped transaction-local operations (`app.allow_invite_lookup`, `app.allow_privacy_eval`, `app.allow_discovery_search`, `app.allow_block_check`, `app.allow_contact_sync`, `app.allow_group_invite_lookup`).
- **WebSocket Session Infrastructure:** Reused `AuthWebsocketConsumer` (`/ws/v1/connect/`), single-use ticket exchange (`POST /api/v1/ws/ticket/`), origin checks, per-user connection caps, and `ChatWebSocketClient` (extended with optional `initialSyncEvent` while preserving `ChatsWorkspacePage` defaults).
- **UI & Messaging Primitives:** Reused `AppShell`, design tokens, `Button`, `Dialog`, `ConfirmationDialog`, `Drawer`, `DropdownMenu`, `Tabs`, `SearchField`, `Avatar`, `Badge`, `EmptyState`, `ErrorState`, shared chat utilities (`src/modules/chats/utils.ts`), and `MessageBubble`.

---

## 4. Files Created & Modified

### Backend (`backend/`)
- **Shared Common & Messaging Integration:**
  - `backend/apps/common/capability_tokens.py` *(new)*
  - `backend/apps/common/db_context.py` *(modified)*
  - `backend/apps/common/ws_auth.py` *(modified: group subscription hook, Phase 06 frame routing, viewer personalization, post-removal non-member `group.*` consumer guard & `group_deleted` cleanup)*
  - `backend/apps/messaging/services.py` *(modified: capability token reuse + bidirectional `UserBlock` enforcement across 1:1 creation, reads, writes, forwards, and participant resolution)*
  - `backend/apps/messaging/realtime.py` *(modified: `group_channel_name` & parameterized Redis typing namespaces)*
  - `backend/apps/messaging/ws_handlers.py` *(modified: dynamic block check in `_handle_typing`)*
  - `backend/config/settings/base.py`, `backend/config/urls.py` *(modified: registered `apps.contacts`, `apps.groups`, mounted routes under `/api/v1/`, added `CONTACT_*` & `GROUP_*` settings)*
  - `backend/scripts/postgres_least_privilege_role.sql` *(modified: preserved Phase 04 `audit_events` grant and added least-privilege Phase 06 grants for `pmp_app_runtime`)*
- **Contacts & Safety (`backend/apps/contacts/`):**
  - `__init__.py`, `apps.py`, `models.py`, `admin.py`, `serializers.py`, `services.py`, `urls.py`, `views.py`
  - `migrations/0001_initial.py`, `migrations/0002_enable_contacts_postgresql_rls.py`
- **Groups & Group Messaging (`backend/apps/groups/`):**
  - `__init__.py`, `apps.py`, `models.py`, `admin.py`, `serializers.py`, `services.py`, `urls.py`, `views.py`, `ws_handlers.py`
  - `migrations/0001_initial.py`, `migrations/0002_enable_groups_postgresql_rls.py`
- **Backend Tests (`backend/tests/`):**
  - `test_contacts_safety.py` *(new)*
  - `test_groups_api_privacy.py` *(new)*
  - `test_groups_realtime.py` *(new)*
  - `test_phone_privacy.py` *(modified: asserts `/api/v1/users/search/` & `/api/v1/directory/` return `404` while `/api/v1/contacts/` returns `401` unauthenticated)*

### Frontend (`src/`)
- **API, Chat Utilities & WebSocket Client:**
  - `src/lib/apiClient.ts` *(modified: Contacts, Invitations, Discovery, Blocks, Reports, Groups, Ordinary/Admin Rosters, Join Requests, Group Messages DTOs & methods)*
  - `src/modules/chats/types.ts` *(modified: Phase 06 `group.*` server WebSocket event union types)*
  - `src/modules/chats/utils.ts` *(new: shared `mergeSortedMessages`, `getApiErrorMessage`, `formatConversationDate`, `connectionStatusBadge`)*
  - `src/modules/chats/wsClient.ts` *(modified: optional `initialSyncEvent` option)*
  - `src/modules/chats/components/MessageBubble.tsx` *(modified: optional `onForward`, `showSenderName`, `canDeleteEveryone`)*
  - `src/modules/chats/ChatsWorkspacePage.tsx` *(modified: reuses `utils.ts`, supports `?conv=` query handoff from Contacts)*
- **Contacts Module (`src/modules/contacts/`):**
  - `types.ts`, `components/SafetyDialogs.tsx` (`InviteTokenRevealBox`, `ReportUserDialog`), `ContactsPage.tsx`
- **Groups Module (`src/modules/groups/`):**
  - `types.ts`, `GroupRosterDrawer.tsx`, `components/CreateGroupDialog.tsx`, `components/GroupInvitesModal.tsx`, `components/GroupSettingsDrawer.tsx`, `GroupsPage.tsx`
- **Frontend Tests (`src/test/`):**
  - `contactsGroups.test.tsx` *(new)*
  - `chatsMessaging.test.tsx` *(modified: compatible full-client mock spread)*

### Documentation (`docs/`)
- `docs/PHASE_06_IMPLEMENTATION_REPORT.md` *(this report)*

---

## 5. Contact Management & Consent Workflow

Implemented models in `backend/apps/contacts/models.py`:
- `ContactInvitation`: High-entropy URL-safe tokens hashed via SHA-256 (`token_hash`, plaintext returned once at creation with `pmp://invite/contact?token=...` QR payload), `label`, `max_uses`, `use_count`, `expires_at`, `revoked_at`.
- `ContactRequest`: Lifecycle states (`pending`, `accepted`, `rejected`, `cancelled`), `source` (`invite`, `discovery`, `group`), optional `intro_note`, `cooldown_until` spam guard, and conditional partial unique constraint preventing duplicate pending pairs.
- `ContactRelationship`: Bidirectional edge creation on accept (only recipient may accept; only requester may cancel), owner-private `local_nickname` (`PATCH /api/v1/contacts/<id>/` returns `effective_name` without altering the peer's profile or leaking to the peer), opaque `recipient_token` for `/api/v1/conversations/`, and mutual removal (`DELETE /api/v1/contacts/<id>/`).

---

## 6. Privacy-Preserving User Discovery

- **No public directory or `@handle`:** `/api/v1/users/search/` and `/api/v1/directory/` remain unmounted (`404`).
- **Opt-in discovery (`GET /api/v1/contacts/discover/?q=`):** Requires authenticated caller, minimum 3-character query, active account with `PrivacySettings.contact_discovery_enabled=True`, excludes self, existing contacts, and blocked pairs, and returns only short-lived signed `discovery_token`, `display_name`, and anonymized `disambiguation_hint`.
- Raw user UUIDs (`user_id`, `auth_user_id`, `target_user_id`, `recipient_id`, `phone`, `phone_number`) are explicitly rejected by request serializers.

---

## 7. Blocking & Reporting Security Boundaries

- **`UserBlock` (`GET/POST /api/v1/blocks/`, `DELETE /api/v1/blocks/<id>/`):** Supports polymorphic opaque targets (`contact`, `contact_request`, `direct_conversation`, `group_participant` + `group_id`). Blocking is enforced server-side across:
  - Contact requests and invitation redemptions.
  - Direct conversation creation (`create_or_get_direct_conversation`), REST sends/edits/deletes/reactions/forwarding, and live WebSocket `message.send` / `typing` handlers.
  - Group creation (`_add_contacts_under_policy`), adding members, direct group invite acceptance, and join-request approval.
  - Neutral error responses omit block disclosure wording (`"blocked"` never appears in refusal payloads).
- **`UserReport` (`POST /api/v1/reports/`):** Validates categories (`spam`, `harassment`, `impersonation`, `abusive_behavior`, `suspicious_activity`, `other`), forbids self-reporting, deduplicates open reports within a cooldown window, runs `scrub_sensitive_text()` over descriptions before storage, restricts ORM/PostgreSQL `pmp_app_runtime` privileges to `INSERT` only, and gates `UserReportAdmin` strictly behind `is_superuser`.

---

## 8. Group Chat Architecture, Privacy-Strict Rosters & Admin Lifecycle

Implemented in `backend/apps/groups/`:
- **Strict Ordinary Roster (`GET /api/v1/groups/<id>/members/` and WS `group.roster.sync`):** Returns `{"group_id": ..., "members": [{"display_name": ...}]}` sorted alphabetically — **zero** phone numbers, avatars, roles, emails, handles, or participant/auth IDs. Frontend `GroupRosterDrawer.tsx` mirrors this exact constraint.
- **Strictly Separated Admin Roster (`GET /api/v1/groups/<id>/admin/members/`):** Enforces `role == 'admin'` (`403` for ordinary members) and returns opaque per-group `participant_id`, `display_name`, `role`, `joined_at`, `is_self`.
- **Group Controls & Consent:** Respects peer `PrivacySettings.group_add_permission` (`nobody`, `contacts`, `invite_only`) during creation and `POST /api/v1/groups/<id>/members/`. Enforces `who_can_add_members`, `who_can_edit_info`, `join_approval_required`, and `invite_links_enabled`. Supports admin transfer (`POST /api/v1/groups/<id>/transfer-admin/`), mandatory successor enforcement when the sole admin leaves (or permanent soft deletion when the sole remaining member leaves), group deletion, pin/archive/mute preferences, revocable `link`/`qr`/`direct` invitations, and admin join-request approval queues.

---

## 9. Real-Time Group Messaging, WebSockets & Live Removal Cutoff

- Implemented real-time handlers in `backend/apps/groups/ws_handlers.py` and `backend/apps/common/ws_auth.py` on `/ws/v1/connect/`:
  - **Client frames:** `group.subscribe`, `group.sync`, `group.message.send`, `group.message.delivered`, `group.message.read`, `group.message.edit`, `group.message.delete`, `group.message.react`, `group.typing`, `group.typing.stop`.
  - **Server frames:** `group.ready`, `group.message.sent`, `group.message.created`, `group.message.delivered`, `group.message.read`, `group.message.updated`, `group.message.deleted`, `group.message.reaction.updated`, `group.roster.sync`, `group.member.added`, `group.member.removed`, `group.member.left`, `group.admin.changed`, `group.updated`, `group.typing.started`, `group.typing.stopped`, `group.error`.
- **Per-group sequence numbering & visibility floor:** `GroupConversation.last_seq` advances transactionally inside `select_for_update()`. Re-joining or newly added members receive `min_visible_seq` preventing prior message disclosure, and `GroupMessageUserHide` supports `Delete for me` vs `Delete for everyone` (`sender` or `admin`).
- **Ephemeral typing:** Stored solely in Redis (`gtyping` namespace) with short TTL and zero SQL queries per typing tick.
- **Immediate removal cutoff:** When a member is removed or leaves, `user_<uid>` receives `group.member.removed` (`self_removed: true`), clears `self.group_participants[gid]` and calls `channel_layer.group_discard(...)`, while `AuthWebsocketConsumer.messaging_event()` additionally drops any queued `group.*` frames if `grp_id not in self.group_participants`. Subsequent WS sends return `group.error` (`forbidden_group`).

---

## 10. Database Migrations, PostgreSQL RLS & Least-Privilege Grants

- Migrations created and verified clean (`makemigrations --check --dry-run` -> `No changes detected`):
  - `contacts/migrations/0001_initial.py`
  - `contacts/migrations/0002_enable_contacts_postgresql_rls.py`
  - `groups/migrations/0001_initial.py`
  - `groups/migrations/0002_enable_groups_postgresql_rls.py`
- Non-recursive RLS on PostgreSQL uses `SECURITY DEFINER` helpers (`is_active_group_member`, `is_active_group_admin`, `share_active_group_or_request`) paired with `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` across all 14 new Phase 06 tables.
- Updated `backend/scripts/postgres_least_privilege_role.sql` preserving Phase 04 `audit_events` `SELECT, INSERT` and granting `pmp_app_runtime` strictly scoped Phase 06 privileges (`user_reports` `INSERT` only; `group_membership_audit_events` `SELECT, INSERT` only).

---

## 11. Local Verification Results (Observed After Final Code Edits)

### A. Backend Commands (`backend/`)
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit code `0`)
- `.\.venv\Scripts\python.exe manage.py check --settings=config.settings.test` -> `System check identified no issues (0 silenced).` (exit code `0`)
- `.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings.test` -> `No changes detected` (exit code `0`)
- `.\.venv\Scripts\pytest.exe -v` / `-q` -> **62 passed, 2 warnings in 5.04s** (exit code `0`; warnings are `daphne` Python 3.16 `WindowsSelectorEventLoopPolicy` deprecation notices)

### B. Frontend Commands (repository root)
- `npm run typecheck` (`tsc -b --noEmit`) -> exit code `0` (`0` errors)
- `npm run lint` (`eslint .`) -> exit code `0` (`0` errors, `0` warnings)
- `npm test` (`vitest run`) -> **Test Files 7 passed (7), Tests 57 passed (57)** in `8.94s` (`components.test.tsx`, `apiClient.test.tsx`, `chatsMessaging.test.tsx`, `contactsGroups.test.tsx`, `auth.test.tsx`, `privacyAndRoutes.test.tsx`, `accessibility.test.tsx`; automated `axe-core` returned `0` violations across all tested routes and Phase 06 workspaces)
- `npm run build` (`tsc -b && vite build`) -> exit code `0` (`2401 modules transformed`, built in `1.05s`)

---

## 12. Local Performance Benchmark Results

Measured in an isolated `tempfile.TemporaryDirectory()` SQLite file + local ASGI `WebsocketCommunicator` + `InMemoryChannelLayer` + `LocalFakeRedis` + local ES256 JWT minting (`20` measured samples per endpoint after warm-up; single-host non-cloud test condition):

| Operation | Samples | p50 | p95 | Min | Max |
|---|---:|---:|---:|---:|---:|
| `GET /api/v1/contacts/` | 20 | 2.62 ms | 4.15 ms | 2.16 ms | 4.16 ms |
| `GET /api/v1/groups/` | 20 | 7.15 ms | 9.82 ms | 5.78 ms | 11.11 ms |
| `GET /api/v1/groups/<id>/messages/` | 20 | 7.93 ms | 11.71 ms | 6.45 ms | 12.77 ms |
| WS `group.message.send` ACK | 20 | 12.55 ms | 20.26 ms | 10.78 ms | 20.86 ms |
| WS group peer fanout delivery | 20 | 13.27 ms | 21.21 ms | 11.51 ms | 21.95 ms |

*Note:* All local measurements satisfy `p95 <= 300 ms` under local single-host SQLite/in-memory conditions; production network/Upstash/Supabase PostgreSQL latency cannot be extrapolated from local numbers.

---

## 13. Feature Verification Matrix (Local vs Cloud)

| Capability | Local Automated Status | Live Cloud Status |
|---|---|---|
| Contacts, requests, invites, discovery, nicknames | **PASS** (REST, RLS SQL checks, React/Vitest) | `NOT VERIFIED` |
| Blocking & confidential reporting | **PASS** (REST, live WS block cutoff, admin checks, frontend) | `NOT VERIFIED` |
| Group creation, strict ordinary roster, admin separation | **PASS** (REST, RLS SQL checks, React/Vitest) | `NOT VERIFIED` |
| Real-time group WS messaging, receipts, typing TTL, removal cutoff | **PASS** (Channels + FakeRedis + React/Vitest) | `NOT VERIFIED` |
| PostgreSQL `pmp_app_runtime` `NOBYPASSRLS` + Supabase Auth + Upstash TLS | Migration SQL & scripts syntax/grant checked locally | `NOT VERIFIED` |

---

## 14. Known Limitations & Remaining Unverified Items

1. **PostgreSQL & Upstash Cloud Verification (`NOT VERIFIED`):** SQLite unit tests do not execute PostgreSQL `ENABLE/FORCE ROW LEVEL SECURITY` policies, `SECURITY DEFINER` PL/pgSQL functions, or Supavisor transaction pooling; `LocalFakeRedis` and `InMemoryChannelLayer` stand in locally for Upstash `rediss://` and `channels_redis`.
2. **Server-Readable Message Content Until Phase 10:** `GroupMessage.content` and `DirectMessage.content` remain plaintext in database storage prior to Phase 10 client-side E2EE (epoch tracking fields are in place for forward compatibility).
3. **Media / Group Photo Deferred to Phase 07:** `photo_upload_supported` is `false` with an explicit informational notice in Group Settings and zero fake upload buttons.
4. **Live Browser Rendering Screenshots:** Phase 06 UI responsiveness, XSS sanitization, keyboard accessibility, and role separation were verified in Vitest + JSdom + `axe-core`; interactive live-browser walkthrough against deployed Vercel/Render endpoints waits for cloud provisioning.

---

## 15. Phase 07 Handoff Notes

1. **Media Attachments & Group Photos (Phase 07):** Integrate encrypted Supabase Storage attachment flows for 1:1 messages, group messages, and `GroupConversation` photo updates once Phase 06 receives explicit owner approval.
2. **Live Cloud Smoke Run (Recommended Pre-Production):** Before public launch, run Phase 04–06 migrations, `postgres_least_privilege_role.sql`, and multi-worker Channels verification against live Supabase PostgreSQL, Supabase Auth, and Upstash Redis (`rediss://`).
3. **Phase 06 Sign-Off:** Awaiting explicit owner review and approval prior to beginning Phase 07.
