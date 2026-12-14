# PHASE 10 — FINDINGS AND REMEDIATION LOG

**Document ID:** `PHASE_10_FINDINGS_AND_REMEDIATION`  
**Audit Date:** December 13, 2026  
**Audited Target:** Privacy Messaging Platform (Phase 10 E2EE)  
**Verdict:** **NEEDS CORRECTIONS**

---

## Summary Table

| ID | Severity | Area | Short Title | Status |
|---|---|---|---|---|
| **F-01** | **HIGH** | RLS / SFrame Calls | Missing PostgreSQL `FOR DELETE` / `FOR UPDATE` RLS policies on `audio_call_e2ee_keys` | Verified (Static) / Live PG Unverified |
| **F-02** | **HIGH** | Safety Numbers / MITM | Python vs TypeScript safety-number mismatch & UI trusts server-computed codes | **Verified (Empirical Repro)** |
| **F-03** | **HIGH** | Threat Model / MLS Auth | Server-supplied `devices` array enables malicious-server key substitution despite PoP | Verified (Static) |
| **F-04** | **HIGH** | SFrame Audio Calling | Concurrent group `key_epoch` race, unencrypted mic startup window & silent DTLS-SRTP downgrade | Partially Verified (Static + Fallback Test) |
| **F-05** | **HIGH** | MLS Sync & Blocks | `applyMissingCommitsLocked` breaks across historical churn & group block splits MLS tree | Verified (Static) |
| **F-06** | **HIGH** | Device Registration | Concurrent first-device enrollment TOCTOU race & in-place key swap keeps `ACTIVE` trust | Verified (Static) |
| **F-07** | **HIGH** | MLS Rekey Lifecycle | `e2ee.rekey_required` does not auto-commit; join-approval omits WS emit; lost `STORE_MLS` bricks chats | Verified (Static) |
| **F-08** | **MEDIUM** | Key Storage / XSS | Same-origin XSS reads `IndexedDB` via non-extractable handle; missing CSP; secrets persist on logout | Verified (Static) |
| **F-09** | **MEDIUM** | Attachment Privacy | Silent EXIF-strip fallback (`GIF`/decode error), side-channel metadata & pre-E2EE binding gap | Partially Verified (Static + jsdom log) |
| **F-10** | **MEDIUM** | WebSocket / Reliability | `WS_MAX_FRAME_BYTES` (16 KB) < REST limit (49 KB) & WS E2EE errors leave messages stuck `sending` | Verified (Static) |
| **F-11** | **MEDIUM** | Key Backup / Recovery | Encrypted backup excludes MLS sessions/pins, preventing session/history recovery on new device | Verified (Static) |
| **F-12** | **MEDIUM** | KeyPackages & Provisioning | Exhaustive KeyPackage consumption per claim; transient `getDevices` error loop; unused provisioning | Verified (Static) |
| **F-13** | **MEDIUM** | Call Key Lifecycle | Historical SFrame envelope exposure, SFU eviction-failure window & late-joiner missing keys | Verified (Static) |
| **F-14** | **MEDIUM** | Test & Verification Gaps | Zero Python↔TS vector tests, SQLite skips PG RLS, dummy MLS backend fixtures & mocked UI context | **Verified (Test Runs)** |
| **F-15** | **LOW** | Protocol & UX Metadata | Unaudited `ts-mls@2.0.0`, no group safety-number UI, and plaintext server graph/timing metadata | Verified (Static) |

---

## Detailed Findings & Remediation Specifications

### F-01 [HIGH]: Missing PostgreSQL RLS `FOR DELETE` and `FOR UPDATE` Policies on `audio_call_e2ee_keys`
- **Severity:** `HIGH`
- **Location:**
  - [0002_enable_e2ee_postgresql_rls.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/migrations/0002_enable_e2ee_postgresql_rls.py#L215-L234)
  - `revoke_e2ee_device()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py#L554-L556)
  - `store_call_sframe_key_envelopes()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py#L1507)
  - `leave_group_call()`, `revoke_member_from_group_calls()`, `revoke_blocked_pair_from_group_calls()` in [backend/apps/calls/group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py#L1022,L1573,L1712)
- **Implementation Evidence:** Migration `0002_enable_e2ee_postgresql_rls.py` enables `FORCE ROW LEVEL SECURITY` on `audio_call_e2ee_keys` with a comment `-- audio_call_e2ee_keys (append-only call media key envelopes)` and defines ONLY `rls_call_e2ee_keys_select` (`FOR SELECT`) and `rls_call_e2ee_keys_insert` (`FOR INSERT`). No `FOR UPDATE` or `FOR DELETE` policy exists.
- **Reproduction / Test Evidence:** In `test_e2ee_media_encryption_and_call_sframe_keys`, `AudioCallE2eeKeyEnvelope.objects.filter(...).delete()` succeeds only because pytest runs on SQLite where `0002_enable_e2ee_postgresql_rls.py` is a no-op (`vendor != "postgresql"`). In live PostgreSQL as `pmp_app_runtime` (`NOBYPASSRLS`), PostgreSQL applies default-deny (`false`) to `DELETE` (silently deleting 0 rows) and denies `UPDATE` on `update_or_create()` (`42501` RLS violation -> `IntegrityError`/`409`).
- **Security Impact:** Removed group members, callers leaving a call, blocked peers, and revoked devices keep stale wrapped SFrame key envelopes in PostgreSQL, and concurrent/retried `publishCallE2eeKeys` overwrites fail in production.
- **Required Correction:**
  1. Add a new PostgreSQL migration defining explicit `FOR UPDATE` and `FOR DELETE` policies on `audio_call_e2ee_keys` (permitting `sender_auth_user_id = current_auth_user_id`, or `recipient_auth_user_id`, or scoped `app.allow_call_cleanup = 'on'` for administrative call/group revocation and block purges).
  2. Replace `update_or_create()` with conflict-free epoch increment or savepoint-safe upsert consistent with the `FOR UPDATE` policy, and test against a real PostgreSQL instance with `pmp_app_runtime`.
- **Verification Status:** Verified (Static code & SQL inspection); runtime PostgreSQL failure Unverified due to absence of a live PostgreSQL instance in this audit environment.

---

### F-02 [HIGH]: Incompatible Python vs. TypeScript Safety-Number Algorithms & Blind Server Trust
- **Severity:** `HIGH`
- **Location:**
  - `compute_pair_safety_numbers()` in [backend/apps/e2ee/crypto_utils.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/crypto_utils.py#L160-L202)
  - `computeDeterministicSafetyNumber60()` in [webCryptoHelpers.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/webCryptoHelpers.ts#L34-L91)
  - [SecurityDetailsDrawer.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/components/SecurityDetailsDrawer.tsx#L45-L65) & `verifyConversationPeerAction()` in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L719-L729)
- **Implementation Evidence:**
  - Python initializes `seed = f"pmp-safety-v1:{pairs[0][1]}:{pairs[1][1]}"` (no UIDs inside the seed), runs `digest = hashlib.sha512(digest).digest()` 1024 times, formats 12 space-separated 5-digit blocks, and generates `qr_payload = "pmp-verify:v1:" + sha256("pmp-qr-v1:{fp0}:{fp1}")[:32]`.
  - TypeScript initializes `prefix || uid0 || fp0 || uid1 || fp1` (with UIDs), appends `prefix` (`"pmp-safety-v1"`) on every single iteration `SHA-512(acc || prefix)` across 1024 iterations, outputs unspaced 60 digits, and generates `qrPayload = "pmp-verify:v1:{fp0[:32]}:{fp1[:32]}"`.
  - `SecurityDetailsDrawer.tsx` displays `conversationStatus?.verification?.safety_number_60` directly from the backend and echoes that exact string back to `/verify/`. `computeDeterministicSafetyNumber60()` is never invoked outside `e2eeCryptoVectors.test.ts`.
- **Reproduction / Test Evidence:** Direct CLI execution on identical inputs (`user-a`, `"aa"*32`, `user-b`, `"bb"*32`):
  - Python returned `06825 45528 70595 63087 28895 62167 85070 79040 61996 77994 08041 16270` and `pmp-verify:v1:a9b094ca8a8ef87fedcd88c9aa94a920`.
  - TypeScript/Node returned `667123054484866387448536080215511327199413206347626794155377` and `pmp-verify:v1:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`.
- **Security Impact:** Under the Malicious Server threat model, a compromised backend can substitute public keys and serve matching fabricated `safety_number_60` strings to both endpoints, completely defeating out-of-band MITM verification. Furthermore, [PHASE_10_IMPLEMENTATION_REPORT.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_IMPLEMENTATION_REPORT.md#L106) erroneously claims byte-for-byte cross-language parity.
- **Required Correction:**
  1. Standardize a single cross-language specification (using raw `pmp-safety-v1` + sorted `(authUserId, sorted device key bytes)` with identical SHA-512 iteration logic and QR payload schema) and verify via cross-language test vectors.
  2. Compute the safety number **locally on the client** inside `SecurityDetailsDrawer` / `E2eeContext` from the device public keys (`signing_public_key_b64`, `identity_public_key_b64`) and client-persisted `STORE_PINS` in IndexedDB (`savePeerPin`/`loadPeerPin`) rather than displaying or trusting server-computed digits.
- **Verification Status:** Verified (Static inspection & reproducible Python/Node execution proof).

---

### F-03 [HIGH]: Server-Supplied `devices` Lists Allow Malicious-Server Identity Substitution
- **Severity:** `HIGH`
- **Location:**
  - `createPinnedAuthenticationService()` in [mlsEngine.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/mlsEngine.ts#L76-L118)
  - `processPendingWelcomesLocked()`, `syncTargetSessionLocked()`, `handleWsE2eeEvent()` in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L161-L173,L405-L413)
  - `register_e2ee_device()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py)
- **Implementation Evidence:** Proof-of-Possession checks only that an enrolled keypair signed its own registration challenge. Every MLS operation (`joinGroup`, `processMessage`, `createCommit`) initializes `createPinnedAuthenticationService(status.devices)` directly from the fresh REST response `GET /e2ee/(conversations|groups)/<id>/status/` without checking against client-stored IndexedDB peer pins (`STORE_PINS` is never populated by `E2eeContext.tsx`!).
- **Reproduction / Test Evidence:** Static analysis of `E2eeContext.tsx` (`savePeerPin` / `loadPeerPin` are imported only in tests, never in `E2eeContext.tsx`).
- **Security Impact:** If the Django/Supabase backend is compromised (threat scenario A), it can enroll a rogue device under Bob's `auth_user_id`, emit `rekey_required`, return the rogue device in `status.devices`, and Alice's client will blindly pin the rogue credential in `createPinnedAuthenticationService`, encrypting future messages and SFrame call keys to the attacker.
- **Required Correction:** Persist TOFU/verified peer device-key fingerprints locally inside IndexedDB (`STORE_PINS`) on first observation and verification; hard-block silent credential additions or changes when `status.devices` diverges from local pins until the user explicitly confirms out-of-band safety numbers or signed cross-device endorsement (`Key Transparency` / device-signed `KeyList`).
- **Verification Status:** Verified (Static inspection).

---

### F-04 [HIGH]: SFrame Group Key Epoch Collisions, Startup Unencrypted Audio Race & Silent DTLS-SRTP Downgrade
- **Severity:** `HIGH`
- **Location:**
  - `provisionOrFetchCallSframeKey()`, `connectRoomForCall()`, WS handlers in [CallContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/calls/CallContext.tsx#L232-L298,L395-L500,L828-L834,L880-L886,L952-L958)
  - `connectAudioOnly()` in [livekitAudioAdapter.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/calls/livekitAudioAdapter.ts#L181-L196,L335-L342)
  - `store_call_sframe_key_envelopes()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py#L1452-L1542)
  - `initiate_audio_call()` in [backend/apps/calls/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/services.py#L727) & `initiate_group_call()` in [backend/apps/calls/group_services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/calls/group_services.py#L428)
- **Implementation Evidence:**
  1. **Multi-Sender Epoch Race:** When a participant leaves or is removed, backend sends `call_e2ee_rotate_required: true` to *all* active group call participants (`group_services.py:1008,1565,1704`) and `call.e2ee_rotate_required` (`e2ee/services.py:579`). In `CallContext.tsx` (`833, 884, 955`), every recipient independently invokes `provisionOrFetchCallSframeKey(..., forceRotate = true)`, generating distinct 32-byte random keys for the same `nextEpoch = current + 1` and calling `POST /calls/<id>/e2ee-keys/`. Because `store_call_sframe_key_envelopes()` checks `key_epoch < call.sframe_key_epoch` (`<` instead of `<=`) and calls `update_or_create()`, concurrent rotations collide or silently overwrite each other's envelopes while callers install different local keys.
  2. **Unencrypted Microphone Startup:** `connectAudioOnly()` connects to LiveKit and immediately enables microphone capture (`setMicrophoneEnabled(true)` at line 337) *before* `provisionOrFetchCallSframeKey()` completes (`void provisionOrFetchCallSframeKey()` inside `onConnected` and after `connectAudioOnly`).
  3. **Silent Downgrade to `dtls_srtp_transport`:** Both backend `AudioCall` creators initialize calls as `DTLS_SRTP_TRANSPORT`. If SFrame is unsupported (`CallContext.tsx:235-242`), E2EE device is unready (`244-251`), or `distributeCallSframeKey` throws (`287-295`), the call proceeds without SFrame E2EE.
- **Reproduction / Test Evidence:** `e2eeIntegration.test.tsx:550-635` confirms downgrade behavior when `isSframeSupported()` returns `false`. Multi-client race & initial-packet SFU leak confirmed statically (live SFU unverified).
- **Required Correction:**
  1. Designate a deterministic key-rotation leader (or enforce strict CAS `expected_sframe_key_epoch == call.sframe_key_epoch` on `POST /e2ee-keys/`, rejecting concurrent duplicate epoch writes with `409` so losers fetch the winning epoch).
  2. Set initial SFrame key on `ExternalE2EEKeyProvider` *before* calling `setMicrophoneEnabled(true)` / publishing audio tracks when E2EE is enabled.
  3. Refuse silent downgrade when conversation/group `e2ee_enabled=True` unless the user explicitly acknowledges a warning banner before joining transport-only audio.
- **Verification Status:** Partially Verified (Static inspection across call/adapter/backend files + Vitest unsupported fallback test; live LiveKit cloud race Unverified).

---

### F-05 [HIGH]: Multi-Epoch Catchup Failure on Historical Churn & Group Block Tree Split
- **Severity:** `HIGH`
- **Location:**
  - `applyMissingCommitsLocked()` in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L365-L394,L427-L435)
  - `createPinnedAuthenticationService()` & `buildRekeyMlsCommit()` in [mlsEngine.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/mlsEngine.ts#L76-L118,L324-L359)
  - `get_group_e2ee_state()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py)
- **Implementation Evidence:**
  1. `applyMissingCommitsLocked()` applies historical commits `c` (`local.epoch < c.epoch <= current_mls_epoch`) passing `deviceBundles: status.devices` — which reflects **only currently active non-removed devices at the final epoch**. If an intermediate commit added or was signed by a device that was subsequently removed, revoked, or rotated keys before catchup, `createPinnedAuthenticationService(status.devices)` rejects that intermediate commit (`"Device credential dev:... is unpinned or revoked"`), permanently halting catchup.
  2. In `get_group_e2ee_state()`, `keys_qs` fetches active keys for all `ACTIVE` `GroupParticipant`s, then filters out `k.auth_user_id in blocked_uids` from the caller's `devices` list. When Alice (who blocked Bob) calls `buildRekeyMlsCommit()`, `existingLeaves` includes Bob's leaf while `activeSet` excludes Bob — prompting Alice to issue an unauthorized MLS `Remove` proposal removing Bob while Bob remains an active group member, and causing non-blocking Carol's vs Alice's `deviceBundles` to disagree.
- **Security Impact:** Offline group members silently brick their MLS sessions whenever multiple membership/device changes occur before reconnecting; mutual user blocks in groups desynchronize group encryption trees or block decryption across innocent third-party members.
- **Required Correction:**
  1. Include historical/epoch-scoped device public keys (or fetch verified `ratchet_tree`/credential metadata tied to each commit epoch + non-revoked leaf changes) so sequential catchup can validate historical commits safely, or issue a fresh Welcome to lagging members after removing them and re-adding cleanly.
  2. Do not omit active group members' E2EE public keys from MLS cryptographic state calculations solely for 1:1 user blocks — group membership defines who holds group cryptographic keys (or explicitly bar blocked interactions via group membership policy).
- **Verification Status:** Verified (Static inspection).

---

### F-06 [HIGH]: First-Device Enrollment TOCTOU Race & Unchecked Key Replacement Under `ACTIVE` Trust
- **Severity:** `HIGH`
- **Location:** `register_e2ee_device()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py)
- **Implementation Evidence:**
  1. `register_e2ee_device()` locks only `UserDevice.objects.select_for_update().filter(id=device_id...)`, then evaluates `has_other_active = E2eeDeviceKey.objects.filter(auth_user_id=auth_user_id, trust_state=ACTIVE...).exclude(device=dev).exists()`. Without locking the user's `UserProfile` row first, two concurrent first-time registrations under PostgreSQL `READ COMMITTED` both observe `has_other_active == False` and both enroll directly as `trust_state = ACTIVE`, bypassing secondary-device approval.
  2. When an existing non-revoked `device_id` receives a different public key (`existing_key is not None and not same_keys`), `register_e2ee_device()` rotates the keys in-place and retains `existing_key.trust_state` (`ACTIVE`) without requiring approval from another device.
- **Security Impact:** Simultaneous logins bypass multi-device trust gating; a session-hijacker possessing an account JWT and an existing `device_id` can silently rotate that active device's identity key into `ACTIVE` state (though peer `E2eePeerVerification` flags `identity_changed` on 1:1 threads).
- **Required Correction:** Acquire `UserProfile.objects.select_for_update()` before querying `has_other_active`, and either require new `device_id`s (`pending_approval`) for key rotations when other active devices exist or require explicit secondary confirmation/demotion to `pending_approval` when replacing an existing device's keys.
- **Verification Status:** Verified (Static inspection).

---

### F-07 [HIGH]: Non-Automatic Rekey Execution, Omitted Join-Approval Broadcast & Permanent Lost-State Bricking
- **Severity:** `HIGH`
- **Location:**
  - `handleWsE2eeEvent()` & `syncTargetSessionLocked()` in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L438-L507,L1004-L1014)
  - `GroupJoinRequestReviewView.post()` in [backend/apps/groups/views.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/groups/views.py#L707-L741)
  - `refreshDeviceStatus()` in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L294-L335)
- **Implementation Evidence:**
  1. When `e2ee.rekey_required` arrives over WS (`E2eeContext.tsx:1004-1014`), the handler clears cached statuses and increments `statusVersion`; subscribers (`ChatsWorkspacePage`/`GroupsPage`) call `getConversationStatus` / `getGroupStatus`, which invokes `syncTargetSessionLocked(..., forceRekeyIfNeeded = false)`. No MLS `Commit` is sent until a user manually clicks rekey or sends a message.
  2. `review_group_join_request()` admits a member via `_admit_user_to_group_locked` (which sets `group.mls_rekey_required = True`), yet `GroupJoinRequestReviewView` never emits an `e2ee.rekey_required` WS event to existing group members.
  3. Inside `attemptCommit` (`E2eeContext.tsx:461-507`), commits execute only when `(current_mls_epoch === 0 && !curLocal)` OR `(curLocal && curLocal.epoch === baseStatus.current_mls_epoch)`. If an encrypted thread has `current_mls_epoch >= 1` and all active participants clear browser storage or restore key backups (which omit `STORE_MLS`), `curLocal` is `null` everywhere, leaving no client able to commit or decrypt forever. Also in `refreshDeviceStatus`, a `pending_approval` device stays gated at line `296` only polling on manual reload.
- **Security Impact:** Extends revocation/removal PCS exposure windows indefinitely until active traffic resumes; mis-synchronizes group join approvals; risks unrecoverable DoS of E2EE threads on multi-browser cache clears.
- **Required Correction:** Trigger debounced automatic rekey commits when online active leaders receive `e2ee.rekey_required`; emit `e2ee.rekey_required` in `GroupJoinRequestReviewView`; design an explicit authenticated epoch-reset/re-bootstrap commit path when all authorized members lack `STORE_MLS` (surfaced transparently to users as a security reset event).
- **Verification Status:** Verified (Static inspection).

---

### F-08 [MEDIUM]: Same-Origin XSS Access to `IndexedDB` Secrets, Missing CSP & Post-Logout Key Persistence
- **Severity:** `MEDIUM`
- **Location:**
  - [cryptoStore.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/cryptoStore.ts#L193-L243,L413-L447)
  - `E2eeProvider` effect in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L355-L362)
  - [index.html](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/index.html#L1-L20) & [production.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/config/settings/production.py#L30-L42)
- **Implementation Evidence:** `cryptoStore.ts` stores a non-extractable `AES-256-GCM` wrapping key in `pmp-e2ee-store-v1` and caches sealed identity private keys, MLS states, private KeyPackages, and decrypted messages (`STORE_DECRYPTED`). On sign-out (`authStatus === 'unauthenticated'`), `E2eeContext.tsx` nulls React refs (`deviceRecordRef`, `identityRef`) without calling `clearAllE2eeLocalData()`. No CSP meta/HTTP header restricts inline scripts or external script origins (`vite.config.ts` / `index.html` / Vercel headers absent in repo).
- **Security Impact:** Any XSS vulnerability in the same origin can invoke `crypto.subtle.decrypt` with the IDB wrapping handle to exfiltrate private signing/HPKE keys and cached messages; shared-device sign-outs leave E2EE secrets and decrypted history persisted in IndexedDB across users/sessions.
- **Required Correction:** Enforce strict Content-Security-Policy headers (script-src `'self'`, object-src `'none'`, frame-ancestors `'none'`) on frontend hosting (`vercel.json`) and backend responses; wipe IndexedDB E2EE caches cleanly upon explicit user logout (`signOut`) once users have opted in or saved backups (while distinguishing explicit logout from transient session refresh).
- **Verification Status:** Verified (Static inspection).

---

### F-09 [MEDIUM]: Silent Client EXIF-Stripping Bypass, Side-Channel Media Metadata & Pre-E2EE Binding Gap
- **Severity:** `MEDIUM`
- **Location:**
  - `stripImageExifAndBuildThumb()` in [webCryptoHelpers.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/webCryptoHelpers.ts#L93-L157)
  - `create_upload_session()`, `complete_upload_session()`, `attach_ready_media_*()` in [backend/apps/media/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/media/services.py#L276-L286,L592,L768-L847)
- **Implementation Evidence:**
  1. `stripImageExifAndBuildThumb()` skips `image/gif` entirely and wraps canvas decoding/re-encoding in `try { ... } catch { return { cleanBlob: file, cleanMime: mimeType, thumbBlob: null } }`. If canvas rendering fails (`toBlob` returns `null` or `Image()` errors), it silently encrypts and uploads the original raw file with GPS/camera EXIF intact, while `complete_upload_session()` unconditionally saves `att.exif_stripped = True` (`line 592`).
  2. Server DB and serialized attachment DTOs store unencrypted `media_category`, exact `actual_size_bytes`, client-supplied `duration_ms`, `has_encrypted_thumbnail`, and `thumbnail_size_bytes`.
  3. `attach_ready_media_to_direct_message` / `attach_ready_media_to_group_message` bind any `READY` attachment owned by the user to an E2EE message without verifying `att.encryption_scheme == CLIENT_E2EE_AES_GCM` when `conv.e2ee_enabled`/`group.e2ee_enabled` became active between upload completion and message send.
- **Reproduction / Test Evidence:** Static code inspection; Vitest runs emit `Not implemented: HTMLCanvasElement's getContext() method`, exercising the silent fallback branch directly.
- **Security Impact:** Potential GPS/device EXIF metadata leakage inside encrypted image blobs under decode edge cases; traffic/media-type side-channel inference; theoretical binding of stale pre-E2EE plaintext `READY` attachments into encrypted threads.
- **Required Correction:** Fail closed (or surface explicit user consent warning) if EXIF stripping fails on JPEG/PNG/WebP/TIFF; pad or coarse-bucket encrypted blobs / scrub `duration_ms` inside `E2eeAppPayloadV1`; validate `att.encryption_scheme == CLIENT_E2EE_AES_GCM` inside `attach_ready_media_*` whenever target E2EE is enabled.
- **Verification Status:** Partially Verified (Static + jsdom fallback execution observed in Vitest stderr).

---

### F-10 [MEDIUM]: WebSocket 16 KB Frame Limit Mismatch & Unrecovered Optimistic E2EE Sends
- **Severity:** `MEDIUM`
- **Location:**
  - [ws_auth.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/common/ws_auth.py#L41,L255) vs `validate_e2ee_message_submission` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py)
  - `submitOutboxEntry()` & WS error handlers in [ChatsWorkspacePage.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/chats/ChatsWorkspacePage.tsx#L454-L476,L833-L839,L1145-L1148) & [GroupsPage.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/groups/GroupsPage.tsx#L451-L470,L821-L831)
- **Implementation Evidence:** `validate_e2ee_message_submission` accepts `ciphertext_b64` up to `49152` raw bytes (~65.5 KB base64) via REST, whereas `AuthWebsocketConsumer.receive` enforces `WS_MAX_FRAME_BYTES = 16384` (16 KB JSON UTF-8). `ChatsWorkspacePage` and `GroupsPage` dispatch messages over WebSocket whenever connected (`if (wsSent) return`). When a multi-attachment E2EE payload exceeds 16 KB or encounters WS `e2ee_rekey_required`/`e2ee_epoch_mismatch`, the server sends `{ type: "error" }` / `{ type: "group.error" }`, and the frontend only pops a toast — without falling back to REST, re-encrypting on epoch conflict, or marking the `'sending'` message `'failed'`.
- **Security Impact:** Valid multi-attachment MLS messages silently stall in `'sending'` state over WebSocket connections, and WS epoch conflicts drop messages instead of triggering automatic rekey+retry cleanly (only the REST path implements `409` retry).
- **Required Correction:** Route oversized frames (>14 KB) directly to REST (`sendMessageRest` / `sendGroupMessageRest`), handle WS `payload_too_large` and `e2ee_*` errors by preserving outbox entries, re-syncing/re-encrypting or failing cleanly to UI retry state.
- **Verification Status:** Verified (Static inspection).

---

### F-11 [MEDIUM]: Zero-Knowledge Backup Excludes MLS Session State & Weak Server KDF Floor
- **Severity:** `MEDIUM`
- **Location:**
  - `uploadEncryptedBackupAction()`, `restoreEncryptedBackupAction()` in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L787-L854)
  - [AccountSettingsPage.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/auth/pages/AccountSettingsPage.tsx#L422-L466)
  - `EncryptedBackupPutSerializer` in [backend/apps/e2ee/serializers.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/serializers.py#L114-L125)
- **Implementation Evidence:** Client encrypts `signing*` + `identity*` keypairs using PBKDF2-SHA256 (`600,000` iterations) + AES-256-GCM, but omits all `STORE_MLS` session blobs, `STORE_PINS`, and `STORE_DECRYPTED` caches from the backup payload. Server accepts `kdf_iterations` down to `200,000`; UI rejects only `passphrase.trim().length < 12`.
- **Security Impact:** Restoring a backup onto a replacement browser recovers only the identity keys; active MLS conversations at `epoch >= 1` remain undecryptable (requiring peer re-welcoming for future epochs, with historical epochs unrecoverable). A rogue client or weak 12-character password leaves server-stored backups vulnerable to offline GPU PBKDF2 cracking if DB leaks (`200k` floor).
- **Required Correction:** Clearly document/design encrypted epoch-key or re-encrypted history synchronization if cross-device history recovery is desired, raise server minimum `kdf_iterations` to `600_000` (or adopt Argon2id), and add passphrase strength/zxcvbn validation in UI.
- **Verification Status:** Verified (Static inspection).

---

### F-12 [MEDIUM]: Exhaustive Per-Claim KeyPackage Consumption, `getDevices()` Failure Reset & Unused Provisioning Envelopes
- **Severity:** `MEDIUM`
- **Location:**
  - `get_direct_conversation_e2ee_state()` & `get_group_e2ee_state()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py)
  - `refreshDeviceStatus()` & `approvePendingDeviceAction()` in [E2eeContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/E2eeContext.tsx#L220-L296,L731-L771)
- **Implementation Evidence:**
  1. `claim_packages=True` claims a one-time KeyPackage from **every** active device in the conversation/group (including self and devices already inside the MLS tree), throwing `409 key_package_exhausted` if *any* idle device hits 0 KeyPackages — and permanently consumes claimed packages if the client crashes before committing.
  2. In `refreshDeviceStatus()`, `api.getDevices().catch(() => null)` yields `matched = undefined`, setting `trust = 'unregistered'` and triggering redundant 25-KeyPackage generation and `registerE2eeDevice()` calls on transient network/5xx errors.
  3. `approvePendingDeviceAction()` searches `convStatusCacheRef` (which never contains `pending_approval` devices because `get_direct_conversation_e2ee_state` filters `trust_state=ACTIVE`), generates a dummy random `nonce_b64` alongside HPKE `sealed`, and nothing in the frontend ever invokes `consume_device_provision_envelope`.
- **Security Impact:** Unnecessary KeyPackage depletion and DoS in large or multi-device groups when one peer device goes offline cleanly without replenishing; dead cross-device provisioning UX.
- **Required Correction:** Support selective KeyPackage claims (`device_ids` not yet in the caller's MLS tree); treat transient `getDevices()` failures as offline/retryable errors instead of `'unregistered'`; wire `/e2ee/devices/<id>/provision/` cleanly using the target's actual HPKE key returned from `/me/devices/`.
- **Verification Status:** Verified (Static inspection).

---

### F-13 [MEDIUM]: Historical SFrame Key Envelope Exposure, SFU Eviction Window & Late-Joiner Missing Keys
- **Severity:** `MEDIUM`
- **Location:**
  - `list_call_sframe_key_envelopes()` in [backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py#L1553-L1604)
  - `group_services.py` call leave/removal cleanup vs LiveKit token TTL ([base.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/config/settings/base.py#L153))
  - `CallContext.tsx` `group_call.participant_joined` handler ([CallContext.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/calls/CallContext.tsx#L810-L850))
- **Implementation Evidence:**
  1. `list_call_sframe_key_envelopes()` returns *all* historical `key_epoch` envelopes stored for the device, and for 1:1 calls does not check `call.status in ACTIVE_STATUSES` (returning historical envelopes even after termination/block until purged).
  2. In group calls, `distributeCallSframeKey()` skips non-call members (`eligible_uids` intersects `AudioCallParticipant`), and when a user joins a call *after* `key_epoch = 1` or approves a new device mid-call, `group_call.participant_joined` does not trigger envelope issuance to the late joiner unless another event triggers rotation.
  3. If LiveKit `remove_participant` / `delete_room` fails temporarily, token expiry (`90s`) does **not** terminate an already-established WebRTC peer connection inside LiveKit SFU; residual media access closes only once pending revocation retries succeed AND senders rotate `sframe_key_epoch` (`F-01`, `F-04`).
- **Required Correction:** Restrict `GET /calls/<id>/e2ee-keys/` to `ACTIVE_STATUSES` and latest active `sframe_key_epoch`; rotate and issue a fresh `sframe_key_epoch` cleanly on mid-call `group_call.participant_joined`.
- **Verification Status:** Verified (Static inspection).

---

### F-14 [MEDIUM]: Insufficient Cryptographic Parity, Real PostgreSQL RLS & Unmocked Integration Testing
- **Severity:** `MEDIUM`
- **Location:**
  - [test_e2ee_security.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/tests/test_e2ee_security.py#L124-L157,L431-L493,L851-L861)
  - [e2eeCryptoVectors.test.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/test/e2eeCryptoVectors.test.ts)
  - [e2eeIntegration.test.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/test/e2eeIntegration.test.tsx#L52-L108)
- **Implementation Evidence:** Backend E2EE tests execute against SQLite (`0002_enable_e2ee_postgresql_rls.py` skips DDL) and assert SQL string literals rather than PostgreSQL RLS enforcement — missing `F-01`. Backend submits placeholder strings (`b"mls-app-ciphertext-hello-world"`) rather than genuine `ts-mls` ciphertext/commit vectors, no test cross-checks Python vs TypeScript safety numbers (`F-02`), and `e2eeIntegration.test.tsx` swaps `E2eeContext` with `makeMockE2eeContext()` rather than testing the real `E2eeProvider` against `ts-mls`.
- **Required Correction:** Add a PostgreSQL integration test gate running `pmp_app_runtime` against all migrations (`SELECT`/`INSERT`/`UPDATE`/`DELETE`), add deterministic cross-language Python↔TypeScript safety-number & PoP test vectors, and add real unmocked `E2eeProvider` multi-device/offline/concurrency tests.
- **Verification Status:** Verified (Observed directly in test source files and test execution runs).

---

### F-15 [LOW]: Unaudited Upstream `ts-mls@2.0.0`, Missing Group Safety Verification UI & Unencrypted Server Metadata
- **Severity:** `LOW`
- **Location:**
  - [node_modules/ts-mls/README.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/node_modules/ts-mls/README.md#L71-L74)
  - [SecurityDetailsDrawer.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/components/SecurityDetailsDrawer.tsx#L141-L244)
  - [backend/apps/e2ee/models.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/models.py)
- **Implementation Evidence:** `ts-mls@2.0.0` explicitly discloses lack of formal security audit. `SecurityDetailsDrawer` offers a 60-digit safety verification action ONLY for `direct_conversation` (`line 141`), leaving group peers without per-member verification buttons. Metadata such as who messaged whom/which group, timestamps, device counts/labels (`"Authorized Device"`), MLS commit schedules, and `E2eePeerVerification` pairs remain unencrypted server-side.
- **Required Correction:** Track upstream audit status / plan `openmls` WASM migration; add per-member safety verification workflows inside group security drawers; minimize unnecessary persistent metadata timestamps/counts where feasible.
- **Verification Status:** Verified (Static inspection).

---

## Live Cloud Verification Limitation Notice

During this audit, **no live Supabase PostgreSQL database, Upstash Redis instance, Supabase Storage bucket, or LiveKit Cloud SFU credentials (`.env` / `backend/.env`) were present**. Accordingly:
- **Static & Local Tests Verified:** Backend `ruff`, `manage.py check`, `makemigrations --check`, `pytest` (`91 passed` on SQLite), frontend `tsc`, `eslint`, `vitest` (`79 passed` on jsdom), `vite build`, `npm audit`, and local Python/Node safety-number execution.
- **Unverified Live Infrastructure:** Real PostgreSQL RLS behavior under `pmp_app_runtime` (`NOBYPASSRLS`), Supavisor connection pooling under concurrent load, real Upstash TLS WebSocket fan-out, real Supabase signed storage uploads/downloads, and live LiveKit SFU `ExternalE2EEKeyProvider` SFrame audio packet decryption across two browsers remain **UNVERIFIED** pending live staging tests.

---

## Final Audit Conclusion

**VERDICT: `NEEDS CORRECTIONS`** *(Historical Audit Baseline Prior to Remediation)*

Phase 10 MUST undergo targeted remediation of **`F-01` through `F-07`** (and recommended Medium fixes `F-08`–`F-14`), followed by live PostgreSQL RLS verification and cross-language vector re-testing, **before** owner approval or transitioning to **Phase 11**.

---

## Subsequent Remediation Update (`F-01` through `F-15`)

All 15 findings **`F-01` through `F-15`** have since been remediated in application code, database migrations (`e2ee.0003`, `e2ee.0004`, `calls.0009`), role SQL grants, HTTP security headers (`vercel.json`), and automated regression suites:
- **Remediation Details & Changed Artifacts:** [PHASE_10_REMEDIATION_REPORT.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_REMEDIATION_REPORT.md)
- **Full Post-Remediation Regression Verification (`98 passed, 1 skipped` backend; `87 passed` frontend):** [PHASE_10_SECURITY_REGRESSION_TEST_REPORT.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_SECURITY_REGRESSION_TEST_REPORT.md)
- **Remaining Technical & Live-Cloud Verification Risks (`TEST_POSTGRES_URL`, LiveKit SFU, Supabase Storage):** [PHASE_10_REMAINING_RISKS.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_REMAINING_RISKS.md)
