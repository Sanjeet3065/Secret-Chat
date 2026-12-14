# PHASE 07 IMPLEMENTATION REPORT — MEDIA SHARING & FILE MANAGEMENT

**Project:** Privacy Messaging Platform (neutral working title)  
**Phase:** PHASE 07 — Media Sharing & File Management  
**Governance Status:** `READY FOR OWNER REVIEW` (Phase 07 is **NOT** `OWNER APPROVED`; Phase 08 has **NOT** started)

---

## 1. Executive Summary

Phase 07 implements secure, private media sharing, voice notes, document/video/audio attachments, and group photos across both **Direct Messaging (Phase 05)** and **Group Messaging (Phase 06)** using the fixed approved stack: **React + TypeScript + Vite + Tailwind CSS**, **Django + Django REST Framework + Django Channels (ASGI)**, **Supabase PostgreSQL**, **Supabase Auth**, **Supabase Storage (private buckets)**, and **Upstash Redis**.

All local automated checks passed after the final code edit:
- **Backend:** `ruff check .` passed (`All checks passed!`), `manage.py check --settings=config.settings.test` reported `0 issues`, `manage.py makemigrations --check --dry-run --settings=config.settings.test` reported `No changes detected`, and `pytest -v` passed **66/66 tests** in `7.12s`.
- **Frontend:** `npm run typecheck` (`0` errors), `npm run lint` (`0` errors), `npm test` (**8 test files / 61 tests passed** in `10.79s`, including automated `axe-core` returning `0` violations across routes and media/workspace DOM), and `npm run build` (`2406 modules transformed`, built in `1.04s`) all passed.
- **Live Cloud Infrastructure (`NOT VERIFIED`):** No Supabase project URL, service-role storage key, Supabase PostgreSQL connection, or Upstash Redis `rediss://` credentials are configured locally; therefore real Supabase Storage bucket uploads/signed URLs, live PostgreSQL RLS execution, live Auth JWT JWKS verification, and distributed Upstash Channels fanout remain **`NOT VERIFIED`**.

---

## 2. Roadmap & Phase Boundary Compliance

- **Phase 07 Only:** No Phase 08 (1:1 audio calling), Phase 09 (group audio calling), Phase 10 (client-side E2EE), or Phase 11 (push notifications / stories / status) features were started.
- **Strict Audio-Only Calling Compliance:** Video support added in Phase 07 is strictly limited to **ordinary video file attachments** (`mp4`, `webm`, `mov`). No live video calling, webcam streaming, screen sharing, or camera `capture` inputs exist.
- **Explicit Microphone Consent:** `VoiceRecorderControl` requests `navigator.mediaDevices.getUserMedia({ audio: true })` exclusively when the user clicks the microphone button — never on route load or chat selection.
- **Honest Encryption & Malware-Scanning Boundaries:** `MediaAttachment.encryption_scheme` defaults to `server_managed_storage_v1` with `key_epoch` metadata prepared for Phase 10 client-side key wrapping; Phase 07 explicitly documents that objects are protected in transport (HTTPS/WSS) and private Supabase Storage buckets rather than client-held E2EE keys. When `MEDIA_SCANNER_BACKEND="disabled"`, uploads are marked `scan_status="skipped_no_scanner"` (never falsely labeled `clean`).
- **Neutral Product Identity:** No legacy branding, phase labels, or development reports appear inside the user-facing web UI.

---

## 3. Repository Inspection Summary

Before implementing Phase 07, existing modules and docs (`DEVELOPMENT_ROADMAP.md`, `DATABASE_DESIGN.md`, `PHASE_04_*`, `PHASE_05_IMPLEMENTATION_REPORT.md`, `PHASE_06_IMPLEMENTATION_REPORT.md`, `backend/config/*`, `backend/apps/messaging/*`, `backend/apps/groups/*`, `backend/apps/common/*`, `src/modules/chats/*`, `src/modules/groups/*`, `src/lib/*`) were inspected and extended directly without duplicating messaging engines:
- Reused `SupabaseJWTAuthentication`, `rls_user_atomic()`, `rls_elevated_scope()`, `enforce_rate_limit()` / `check_rate_limit()`, `scrub_sensitive_text()`, and `AuthWebsocketConsumer`.
- Extended `DirectMessage` and `GroupMessage` `message_type` choices and blank-content validation when at least one ready attachment belongs to the message.
- Enabled `GroupConversationDto.photo_upload_supported = True` and replaced the Phase 06 deferred notice in `GroupSettingsDrawer` with real group photo management while keeping `GET /api/v1/groups/<id>/members/` strictly `{ "display_name": ... }` only.

---

## 4. Architecture & Files Created / Modified

### Backend (`backend/`)
- **Dependencies & Configuration:**
  - `backend/requirements.txt`: added `pillow==13.0.0` (verified installed in `backend/.venv`).
  - `backend/config/settings/base.py`: registered `apps.media`, added `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET_MEDIA` (`private-media`), `SUPABASE_STORAGE_BUCKET_GROUP_PHOTOS` (`private-group-photos`), `MEDIA_UPLOAD_URL_TTL_SECONDS`, `MEDIA_DOWNLOAD_URL_TTL_SECONDS`, `MEDIA_MAX_FILE_SIZE_BYTES` (`25 MB`), `MEDIA_MAX_IMAGE_SIZE_BYTES` (`15 MB`), `MEDIA_MAX_GROUP_PHOTO_SIZE_BYTES` (`5 MB`), `MEDIA_MAX_IMAGE_PIXELS` (`25,000,000`), `MEDIA_ORPHAN_EXPIRY_MINUTES` (`60`), `MEDIA_SCANNER_BACKEND` (`disabled`), `MEDIA_REQUIRE_MALWARE_SCAN` (`False`), `MEDIA_SCANNER_WEBHOOK_URL`.
  - `backend/config/env.py`: validated `<= 50 MB` file cap and `https://` scanner webhook enforcement in production.
  - `backend/.env.example`: documented all Phase 07 environment keys.
  - `backend/apps/common/logging.py`: redacts Supabase Storage signed URL `token=` and `apikey=` query parameters from logs.
  - `backend/apps/common/db_context.py`: registered `"app.allow_media_cleanup"` in `_ALLOWED_RLS_SCOPE_FLAGS`.
  - `backend/config/urls.py`, `backend/apps/common/ws_auth.py`: mounted `apps.media.urls` under `/api/v1/` and routed `PHASE07_WS_FRAME_TYPES`.
- **Media App (`backend/apps/media/`):**
  - `__init__.py`, `apps.py`, `admin.py` (masks raw storage keys from ordinary admin listings)
  - `models.py` (`MediaAttachment` model linking `direct_conversation` / `group`, `direct_message` / `group_message`, lifecycle status, scan status, SHA-256 checksum, sanitized dimensions, EXIF flag, thumbnail object key, and Phase 10 `encryption_scheme` / `key_epoch` / `client_crypto_header`)
  - `validators.py` (filename sanitization & path traversal prevention, `.svg`/`.html`/executable blocklist, Pillow `DecompressionBombError` & magic-byte checks, EXIF/GPS metadata stripping, `480px` WebP thumbnail generation, OOXML ZIP XML-root inspection for `.docx`/`.xlsx`/`.pptx`, anti-HTML sniffing on `.txt`/`.csv`, header inspection on PDF/MP4/WebM/MOV/MP3/WAV/M4A/OGG)
  - `scanner.py` (`evaluate_media_scan`: honest `skipped_no_scanner`, fail-closed when `MEDIA_REQUIRE_MALWARE_SCAN=True`, HTTPS webhook verdict support)
  - `storage.py` (`SupabaseStorageGateway` over stdlib `urllib.request`, `InMemoryStorageGateway` for automated local testing, fail-closed `StorageUnavailableError` when storage secrets are missing)
  - `serializers.py`, `services.py`, `views.py`, `urls.py`, `ws_handlers.py`, `management/commands/cleanup_orphaned_media.py`
  - `migrations/0001_initial.py`, `migrations/0002_enable_media_postgresql_rls.py`
- **Messaging & Groups Integration:**
  - `backend/apps/messaging/`: `migrations/0003_alter_directmessage_content_and_more.py`, `models.py`, `serializers.py`, `services.py`, `realtime.py`, `views.py`, `ws_handlers.py` (multi-attachment send validation, isolated object cloning on message forwarding so deleting source does not break forwarded copies, `scope="everyone"` storage revocation & deletion).
  - `backend/apps/groups/`: `migrations/0003_groupconversation_photo_attachment_and_more.py`, `models.py`, `serializers.py`, `services.py`, `views.py`, `ws_handlers.py` (group photo persistence/replacement/removal, active-member authorization with immediate removed-member revocation, preserved `display_name`-only ordinary roster).
- **Database & Storage Security SQL Scripts (`backend/scripts/`):**
  - `backend/scripts/postgres_least_privilege_role.sql` (includes `public.media_attachments` grants for `pmp_app_runtime` alongside `NOBYPASSRLS`)
  - `backend/scripts/supabase_storage_setup.sql` (new: provisions `private-media` [`25 MB`, `public = false`] & `private-group-photos` [`5 MB`, `public = false`] and `storage.objects` policies blocking direct `anon`/`authenticated` PostgREST access)
- **Backend Tests (`backend/tests/`):**
  - `backend/tests/test_media_security.py` *(new: 4 tests covering RLS SQL, image EXIF stripping & thumbnails, magic-byte/XSS/OOXML spoofing, scanner policies, orphan expiry cleanup, 503 fail-closed storage, blocking enforcement, forwarding isolation, WS media frames, group photos, and removed-member access revocation)*
  - `backend/tests/test_groups_api_privacy.py` *(updated line 156 expectation `photo_upload_supported is True`)*

### Frontend (`src/`)
- **API & Types:**
  - `src/lib/apiClient.ts` *(added `MediaAttachmentDto`, `MediaCategory`, `MediaUploadSessionResponseDto`, `MediaDownloadResponseDto`, `GroupConversationDto` photo fields, `attachment_ids` on direct/group sends, and `createMediaUploadSession`, `completeMediaUploadSession`, `cancelMediaUploadSession`, `getMediaDownloadUrl`, `getGroupPhotoUrl`, `removeGroupPhoto`)*
  - `src/modules/chats/types.ts`, `src/modules/groups/types.ts` *(added `attachment_ids` to outbox types & Phase 07 `media.*` WS server event types)*
  - `src/components/ui/DropdownMenu.tsx` *(added `placement?: 'bottom' | 'top'` so composer attach menu opens cleanly upward without clipping)*
- **Reusable Media Module (`src/modules/media/`):**
  - `types.ts` *(category validation rules matching backend `25 MB` / `15 MB` / `5 MB` limits, dangerous extension rejection, byte/duration formatters, `summarizeMessagePreview`, and `ALLOWED_MEDIA_CATEGORIES` export compatibility)*
  - `uploadManager.ts` *(real `XMLHttpRequest` PUT uploader with upload progress tracking, abort cancellation, 2 bounded exponential retries on transient/5xx failures, and short-lived signed attachment download trigger)*
  - `useAttachmentQueue.ts` *(shared queue hook managing validation, concurrent XHR upload state, abort/cancel cleanup on thread switch, retries, and WS error updates)*
  - `components/AttachmentComposerBar.tsx` *(accessible file picker menu + staged progress/retry/remove tray)*
  - `components/VoiceRecorderControl.tsx` *(click-triggered audio-only `MediaRecorder` with timer, stop/cancel, empty/permission error states, playback preview before attaching, and hardware track cleanup)*
  - `components/MessageAttachments.tsx` *(lazy thumbnail preview, full-size lightbox `Dialog` + EXIF badge + original download, explicit `<video controls>` player without call UI, XSS-safe document cards, audio/voice player with `1x`/`1.25x`/`1.5x`/`2x` speed toggle, and pending-scan/unavailable states)*
  - `components/GroupPhotoControl.tsx` *(`GroupPhotoAvatar` & `GroupPhotoSettingsSection` with preview before upload, progress bar, replace/remove flows, and role gating)*
- **Chat & Groups Integration:**
  - `src/modules/chats/components/MessageBubble.tsx` *(renders `MessageAttachments` cleanly when message is active)*
  - `src/modules/chats/ChatsWorkspacePage.tsx` *(drag-and-drop + composer picker/voice controls + attachment-only send support + deleted-message attachment purge + replaced obsolete `MediaFoundationDrawer` trigger)*
  - `src/modules/groups/GroupsPage.tsx` *(shared queue integration, drag-and-drop, `GroupPhotoAvatar` in list/header, `photo_updated` sync, attachment previews)*
  - `src/modules/groups/components/GroupSettingsDrawer.tsx` *(replaces Phase 06 placeholder with `GroupPhotoSettingsSection`)*
- **Frontend Tests (`src/test/`):**
  - `src/test/mediaSharing.test.tsx` *(new: 4 tests covering validation, XHR progress & transient retry, WS `message.send`, lightbox & download, mic permission/recorder/preview/attach flow, audio playback speed toggle, video attachment player, XSS filename escaping, group photo preview/upload/remove, strict display-name roster preservation, and `axe-core` audit)*
  - `src/test/contactsGroups.test.tsx` *(updated Group Settings photo expectation from Phase 06 placeholder to Phase 07 `Stored privately for active group members only` + hidden `Upload photo` button for ordinary members)*

---

## 5. Security, Storage & Validation Design

1. **Zero Public Buckets & Opaque Paths:** All objects reside in `private-media` and `private-group-photos` (`public = false`). Storage object keys use random server-generated UUID paths under target prefixes (`direct/...`, `group/...`, `group-photo/...`), never exposing user display names, phone numbers, emails, raw Auth UUIDs, or raw filenames in path authorization.
2. **Signed Upload -> Server Verification -> Ready Flow:**
   - Client requests session (`POST /api/v1/media/upload-sessions/`) -> backend authorizes conversation/group membership, checks blocks (`UserBlock`), checks rate limit, validates extension/MIME/size, stores `MediaAttachment(status="pending_upload")`, and returns a `300s` signed PUT upload target.
   - Client uploads bytes via XHR PUT directly to signed URL.
   - Client requests completion (`POST /api/v1/media/upload-sessions/<id>/complete/`) -> backend executes `head_object`, verifies non-zero size matching authorized session, inspects prefix or full bytes (magic bytes + Pillow `verify()` + OOXML zip check + text XSS check), strips EXIF/GPS tags on images, writes an isolated WebP thumbnail, runs configured scanner policy, and marks `READY` (or persists `REJECTED`/`FAILED`/`EXPIRED` cleanly outside transaction rollback).
3. **Authorization & Removal Revocation:**
   - `GET /api/v1/media/<id>/download/` (`120s` signed URL TTL) validates active session, active `UserProfile`, block status, message visibility floor (`joined_at` / `cleared_before_seq` / `hidden` / `is_deleted`), and active group membership.
   - `GET /api/v1/groups/<id>/photo/` restricts retrieval strictly to active `GroupParticipant` members.
   - Removed/departed group members immediately receive `403` on new download requests for group attachments or group photos (`_cleanup_storage_blobs` also deletes storage blobs on message `delete scope="everyone"`, upload cancel, group photo replacement/removal, and `cleanup_orphaned_media`).
4. **PostgreSQL RLS & Role Hardening:** `apps/media/migrations/0002_enable_media_postgresql_rls.py` revokes `anon`/`authenticated` table privileges, activates `ENABLE` & `FORCE ROW LEVEL SECURITY` on `public.media_attachments`, and reuses `public.is_active_group_member` / `public.is_active_group_admin` to avoid policy recursion.

---

## 6. Local Verification Results (Observed After Final Edit)

### A. Backend Commands (`backend/`)
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit code `0`)
- `.\.venv\Scripts\python.exe manage.py check --settings=config.settings.test` -> `System check identified no issues (0 silenced).` (exit code `0`)
- `.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings.test` -> `No changes detected` (exit code `0`)
- `.\.venv\Scripts\pytest.exe -v` -> **66 passed, 2 warnings in 7.12s** (exit code `0`; the 2 warnings are `daphne` Python 3.16 `WindowsSelectorEventLoopPolicy` deprecation notices)

### B. Frontend Commands (repository root)
- `npm run typecheck` (`tsc -b --noEmit`) -> exit code `0` (`0` errors)
- `npm run lint` (`eslint .`) -> exit code `0` (`0` errors, `0` warnings)
- `npm test` (`vitest run`) -> **Test Files 8 passed (8), Tests 61 passed (61)** in `10.79s` (`components.test.tsx` [9], `apiClient.test.tsx` [5], `mediaSharing.test.tsx` [4], `chatsMessaging.test.tsx` [5], `contactsGroups.test.tsx` [4], `auth.test.tsx` [10], `privacyAndRoutes.test.tsx` [11], `accessibility.test.tsx` [13]; `axe-core` reported `0` violations)
- `npm run build` (`tsc -b && vite build`) -> exit code `0` (`2406 modules transformed`, `✓ built in 1.04s`)

### C. Local Phase 07 Media Performance Benchmark
Measured prior to the frontend-only `25 MB` client limit alignment (same unchanged backend image/storage/DB paths) in an isolated `tempfile.TemporaryDirectory()` SQLite DB + `InMemoryStorageGateway` + `InMemoryFakeRedis` (`20` iterations each; synthetic `640×480` RGB JPEG with GPS EXIF tag):

| Operation | Samples | Min | p50 | p95 | Max |
|---|---:|---:|---:|---:|---:|
| `validate_and_process_uploaded_bytes` (640×480 JPEG EXIF strip + WebP thumb) | 20 | 13.48 ms | 14.50 ms | 34.12 ms | 69.45 ms |
| `POST /api/v1/media/upload-sessions/` | 20 | 9.21 ms | 11.13 ms | 26.02 ms | 75.14 ms |
| `POST /api/v1/media/upload-sessions/<id>/complete/` | 20 | 25.00 ms | 28.67 ms | 50.68 ms | 52.27 ms |
| `POST /api/v1/groups/<id>/messages/` (media attachment + WS dispatch) | 20 | 17.72 ms | 19.20 ms | 38.16 ms | 41.02 ms |
| `GET /api/v1/media/<id>/download/?variant=thumbnail` | 20 | 4.51 ms | 5.21 ms | 11.40 ms | 11.63 ms |

*Condition disclosure:* Single-host SQLite and in-memory storage/Redis benchmarks measure CPU/serialization/ORM overhead only; live TLS round-trips to Supabase Storage, Supabase PostgreSQL, and Upstash Redis will add network latency.

---

## 7. Verification Matrix & Manual Cloud Provisioning Checklist

| Area | Local Automated Status | Live Cloud Status |
|---|---|---|
| Upload authorization, opaque keys, rate limiting, fail-closed `503` unconfigured storage | **PASS** | `NOT VERIFIED` |
| File validation (magic bytes, Pillow bomb guard, EXIF/GPS strip, WebP thumbnail, OOXML/CSV/TXT XSS guard) | **PASS** | `NOT VERIFIED` |
| Configurable malware scan hook (`disabled` -> `skipped_no_scanner`, `require_scan=True` fail-closed, webhook verdicts) | **PASS** | `NOT VERIFIED` |
| Direct + Group chat attachments, isolated forwarding clones, `delete everyone` blob purge, WS events | **PASS** | `NOT VERIFIED` |
| Group photo preview, upload, replace, delete, active-member authorization & display-name roster privacy | **PASS** | `NOT VERIFIED` |
| Voice recorder mic-on-click, permission/empty error handling, speed selector, document/video UI & `axe-core` | **PASS** | `NOT VERIFIED` |
| Real Supabase Storage private buckets, Supabase PostgreSQL RLS + `pmp_app_runtime`, Upstash `rediss://`, Supabase Auth JWKS | SQL scripts & migration files verified statically | `NOT VERIFIED` |

### Owner/DBA Steps Required When Connecting Live Supabase Environment
1. Configure `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` in Render/backend `.env` (never expose service-role key in `VITE_*` frontend variables).
2. Run `python manage.py migrate` against Supabase PostgreSQL (applies `messaging/0003`, `media/0001`, `media/0002`, `groups/0003`).
3. Execute `backend/scripts/postgres_least_privilege_role.sql` and `backend/scripts/supabase_storage_setup.sql` in the Supabase SQL Editor to enforce `pmp_app_runtime` `NOBYPASSRLS` table grants, private bucket creation (`private-media`, `private-group-photos`), and `storage.objects` direct client denial.
4. Schedule `python manage.py cleanup_orphaned_media` periodically (e.g., hourly cron/worker) to expire stale pending sessions and purge orphaned unattached blobs.

---

## 8. Known Limitations

1. **Live Cloud Services Untested Locally:** Real Supabase Storage signed URL CORS headers, bucket MIME/size enforcement, PostgreSQL `FORCE ROW LEVEL SECURITY` under Supavisor transaction pooling, and multi-worker Upstash Redis WebSocket fanout require cloud credentials to verify end-to-end.
2. **Previously Downloaded Copies:** Removing a group member or deleting a message prevents generating new signed download URLs (and purges server blobs on `delete scope="everyone"`), but copies already saved locally to a recipient device prior to revocation cannot be remotely erased.
3. **Antivirus Hook:** No built-in ClamAV binary or external scanner SaaS is provisioned in this phase; set `MEDIA_SCANNER_BACKEND=webhook`, `MEDIA_SCANNER_WEBHOOK_URL=https://...`, and `MEDIA_REQUIRE_MALWARE_SCAN=True` when connecting an external scanning service in production.
4. **Full Video Binary Processing:** To avoid excessive memory pressure on web workers, `.mp4`/`.webm`/`.mov` files inspect file headers (`64 KB` prefix) and size rather than transcoding video streams; browser playback depends on codec support in the client browser (`H.264/AAC` MP4, VP8/VP9 WebM).
5. **Interactive Browser Visual Check:** Phase 07 responsive/UI behavior and `axe-core` WCAG compliance were verified in Vitest + JSdom with mocked XHR/MediaRecorder; live multi-device visual inspection against running Vite + Daphne + live cloud endpoints remains pending cloud setup.
