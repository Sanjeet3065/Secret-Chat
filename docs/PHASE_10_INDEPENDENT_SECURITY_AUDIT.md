# PHASE 10 — INDEPENDENT SECURITY AUDIT

**Document ID:** `PHASE_10_INDEPENDENT_SECURITY_AUDIT`  
**Project:** Privacy Messaging Platform  
**Audit Scope:** Phase 10 — End-to-End Encryption & Privacy Security (Strictly Audit Only)  
**Audit Date:** December 13, 2026  
**Final Verdict:** **NEEDS CORRECTIONS**

---

## 1. Executive Summary & Audit Verdict

An independent, code-first cryptographic and application-security review of **Phase 10 — End-to-End Encryption & Privacy Security** was conducted across backend modules, PostgreSQL Row-Level Security (RLS) migrations, WebSocket consumers, frontend `ts-mls` / WebCrypto modules, IndexedDB key storage, attachment encryption pipelines, and LiveKit SFrame call key distribution.

The core architectural foundation aligns with modern E2EE principles:
- It adopts **IETF RFC 9420 Messaging Layer Security (`ts-mls@2.0.0`, `MLS_128_DHKEMP256_AES128GCM_SHA256_P256`)** for unified multi-device 1:1 and group confidentiality, **ephemeral 256-bit `AES-256-GCM` + `SHA-256`** client-side encryption for attachments, **HPKE P-256** envelopes for SFrame call keys and device provisioning, **PBKDF2-HMAC-SHA256 + `AES-256-GCM`** for encrypted key backups, and **`display_name`-only group rosters**.
- The server-side storage boundary properly rejects plaintext messages once `e2ee_enabled=True`, wipes `ciphertext_b64` on `delete(scope="everyone")`, scrubs `reply_to.excerpt` on encrypted messages, rejects server-side forwarding, anonymizes encrypted attachment filenames/MIME types (`encrypted.bin` / `application/octet-stream`), and filters sensitive cryptographic fields from logs and Django Admin.

However, direct code inspection, SQL policy review, and empirical cross-language tests identified **15 actionable defects (7 High, 7 Medium, 1 Low)** that materially weaken security guarantees or cause runtime failures on live cloud infrastructure:

1. **PostgreSQL RLS Missing `FOR UPDATE` & `FOR DELETE` Policies on `audio_call_e2ee_keys` (`F-01`, HIGH):** Under `pmp_app_runtime` (`NOBYPASSRLS` + `FORCE ROW LEVEL SECURITY`), deletion of SFrame key envelopes on participant removal/leave/block/revocation and `update_or_create()` overwrites cannot succeed as intended because SQLite-based pytest skipped PostgreSQL RLS DDL execution.
2. **Incompatible Safety-Number Algorithms & Server-Trusted Verification (`F-02`, HIGH):** Backend Python (`compute_pair_safety_numbers`) and frontend TypeScript (`computeDeterministicSafetyNumber60`) produce completely different 60-digit numbers and QR strings, and `SecurityDetailsDrawer` renders and verifies server-returned numbers without client-side recomputation.
3. **Malicious-Server Key Substitution Gap via Server-Controlled `devices` Lists (`F-03`, HIGH):** Proof-of-Possession prevents client key spoofing against an honest server, NOT identity substitution by a malicious server injecting rogue device entries into `status.devices` consumed by `createPinnedAuthenticationService`.
4. **LiveKit SFrame Epoch Race, Unencrypted Startup Media, and Silent Downgrade (`F-04`, HIGH):** All remaining call participants race on `key_epoch = current + 1` upon peer departure, initial mic capture starts before `setSframeEncryptionKey`, and unsupported/failed clients fall back silently to `dtls_srtp_transport`.
5. **MLS Offline Multi-Epoch Catchup Breakage & Group Block Inconsistency (`F-05`, HIGH):** `applyMissingCommitsLocked` verifies historical commits against *current* `status.devices`, failing if an intermediate member left or rotated keys; excluding blocked peers from `get_group_e2ee_state.devices` diverges group MLS trees across non-blocking members.
6. **First-Device Enrollment TOCTOU Race & Unchecked Key Rotation Trust (`F-06`, HIGH):** Concurrent first logins can both activate as `ACTIVE` without cross-device approval, and key rotation on an existing `device_id` retains `ACTIVE` trust without re-approval.
7. **Non-Automatic Rekey Execution & Session Bricking (`F-07`, HIGH):** `e2ee.rekey_required` only clears caches, `GroupJoinRequestReviewView` fails to broadcast `e2ee.rekey_required`, and sessions become unrecoverable when all clients lose local `STORE_MLS` state while `current_mls_epoch >= 1`.
8. Additional Medium/Low weaknesses in **XSS/IndexedDB persistence across logout (`F-08`)**, **silent EXIF stripping fallback (`F-09`)**, **WS 16 KB frame limit mismatches (`F-10`)**, **non-session-recovering backups (`F-11`)**, **excessive KeyPackage consumption & unused provisioning (`F-12`)**, **SFrame envelope retention & connected SFU windows (`F-13`)**, **test suite mocking gaps (`F-14`)**, and **unaudited `ts-mls` + metadata exposure (`F-15`)**.

**Verdict:** **`NEEDS CORRECTIONS`** — Phase 10 acceptance criteria are not yet satisfied. Do **not** proceed to Phase 11 until all High findings (and blocking Medium findings) are remediated and verified, including live PostgreSQL RLS execution.

---

## 2. Documentation & Artifact Inspection Summary

Inspected documents:
- [ENCRYPTION_ARCHITECTURE.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/ENCRYPTION_ARCHITECTURE.md) (`E2EE-ARCH-001`)
- [PHASE_10_THREAT_MODEL_AND_PROTOCOL.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_THREAT_MODEL_AND_PROTOCOL.md)
- [PHASE_10_IMPLEMENTATION_REPORT.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_IMPLEMENTATION_REPORT.md)

### Documentation vs. Reality Discrepancies
1. **Safety Number Parity Claim Contradicted (`PHASE_10_IMPLEMENTATION_REPORT.md:106`):** The report states deterministic 60-digit safety number calculation *"matches byte-for-byte between Python (`backend/apps/e2ee/crypto_utils.py`) and TypeScript (`webCryptoHelpers.ts`)"*. Empirical execution proves they diverge completely (`06825 45528...` vs `6671230544...`).
2. **SFrame Key Distribution / Exclusion Claim Overstated:** Docs state removed/revoked members are excluded from future audio frames and PostgreSQL RLS purges their envelopes; code inspection reveals `audio_call_e2ee_keys` lacks PostgreSQL `DELETE`/`UPDATE` policies, remaining participants race on the same `key_epoch`, and already-connected SFU peers retain transport connectivity if LiveKit eviction fails.
3. **EXIF Stripping Claim Overstated (`ENCRYPTION_ARCHITECTURE.md:58`):** Re-encoding silently falls back to the raw unstripped `file` on GIFs, non-browser environments, or decode failures, while backend unconditionally saves `exif_stripped=True`.
4. **Ciphersuite Documentation Distinction (`F-01`–Check #10):** [PHASE_10_THREAT_MODEL_AND_PROTOCOL.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_THREAT_MODEL_AND_PROTOCOL.md) correctly distinguishes **MLS (`AES-128-GCM` inside `MLS_128_DHKEMP256_AES128GCM_SHA256_P256`)** from **client attachments/backups (`AES-256-GCM`)**, avoiding conflation between the two AEAD key lengths.

---

## 3. Audit Across All 15 Mandatory Security Areas

### Area 1: MLS RFC 9420 Implementation Correctness & Protocol Configuration
- **Observed Implementation:** [mlsEngine.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/mlsEngine.ts) selects ciphersuite `MLS_128_DHKEMP256_AES128GCM_SHA256_P256` with `nobleCryptoProvider`, uses RFC 9420 `ratchetTreeExtension: true` inside `createCommit`, encodes opaque basic credentials as `dev:<device_uuid>`, and executes commit/welcome/application flows off-thread in [mls.worker.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/mls.worker.ts). Backend `commit_mls_epoch()` ([backend/apps/e2ee/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/services.py)) enforces strict CAS ordering (`expected_epoch == current_ep`) under `SELECT ... FOR UPDATE`.
- **Verification Evidence:** Static inspection + `e2eeCryptoVectors.test.ts` (Vite/Vitest real `ts-mls` lifecycle test).
- **Assessment / Weaknesses:** Backend treats `commit_b64` and `welcome_b64` as opaque blobs beyond base64 bounds (`16..262144` bytes); client `createPinnedAuthenticationService` enforces leaf credential checks strictly against whatever `devices` array the server returns (`F-03`, `F-05`).

### Area 2: `ts-mls` Dependency Security & Known Limitations
- **Observed Implementation:** [package.json](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/package.json) pins exact version `ts-mls: "2.0.0"` (MIT license) alongside `@noble/curves: "2.4.0"`, `@noble/ciphers: "2.4.0"`, and `@noble/hashes: "2.4.0"`.
- **Verification Evidence:** `npm audit --json` returned `0` known advisories across 312 packages. However, [node_modules/ts-mls/README.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/node_modules/ts-mls/README.md#L71-L74) explicitly states: *"This library has not undergone a formal security audit."*
- **Assessment / Weaknesses:** `F-15` (LOW) — Production readiness warrants tracking formal third-party audit status or migrating to an audited MLS core (e.g., OpenMLS WASM) as planned behind the `mlsWorkerClient` abstraction.

### Area 3: Device Identity, Key Generation, Registration & Provisioning
- **Observed Implementation:** `generateDeviceIdentityRecord()` ([mlsEngine.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/mlsEngine.ts#L120-L155)) creates P-256 ECDSA and DHKEM(P-256) keypairs locally and signs `pmp-e2ee-device-register-v1:<uid>:<devId>:<ciphersuite>:<keyVer>:<sigSha>:<idSha>`. `verify_device_proof_of_possession()` ([crypto_utils.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/crypto_utils.py)) verifies signatures via `cryptography==51.0.1` handling 33B/65B EC points and DER/P1363 signatures. Secondary devices land in `pending_approval`.
- **Verification Evidence:** Static inspection + `test_device_pop_approval_provisioning_and_revocation` (passing).
- **Assessment / Weaknesses:** `F-06` (HIGH) concurrent first-device TOCTOU on `has_other_active` and in-place key replacement preserving `ACTIVE` trust; `F-12` (MEDIUM) incomplete/broken frontend `provision_envelope` flow (never consumed by client, random garbage `nonce_b64`, reads from wrong cache where pending devices aren't even returned); missing automatic re-check loop if `getDevices()` fails transiently (`trust === 'unregistered'`).

### Area 4: KeyPackage Consumption, Welcome Processing & Epoch Synchronization
- **Observed Implementation:** KeyPackages validate uniqueness by `package_hash_sha256`, expire after configurable TTL (`KEY_PACKAGE_EXPIRY_DAYS`), and atomically mark `consumed_at` / `consumed_by_auth_user_id` under `transaction.atomic()`. Welcomes use `ratchetTreeExtension: true` and match `KeyPackageRef` via `makeKeyPackageRef()`. Client replenishes KeyPackages below `MIN_KP_THRESHOLD = 8` up to `INITIAL_KP_BATCH = 25`.
- **Verification Evidence:** Static inspection + `test_e2ee_security.py` + `e2eeCryptoVectors.test.ts`.
- **Assessment / Weaknesses:** `F-12` (MEDIUM) `get_direct_conversation_e2ee_state(claim_packages=True)` & `get_group_e2ee_state(claim_packages=True)` unconditionally consume a KeyPackage from *every* active member device (even devices already inside the tree and self), failing `409 key_package_exhausted` if any idle device reaches 0 KeyPackages; `F-05` (HIGH) multi-epoch `applyMissingCommitsLocked` catchup failure.

### Area 5: Forward Secrecy, Post-Compromise Security & Replay Protection
- **Observed Implementation:** MLS `SecretTree` ratchets per message, advancing keys in IndexedDB; tampering/replay of prior epoch/generation ciphertexts rejects inside `processMessage()`. Commits advance epoch secrets across TreeKEM updates, adds, and removes.
- **Verification Evidence:** Verified in browser-style Vitest (`e2eeCryptoVectors.test.ts:164-198,253-295`), confirming replay rejection and post-removal exclusion of Charlie at epoch 3.
- **Assessment / Weaknesses:** `F-07` (HIGH) PCS is *not* immediate on revocation/membership change because `e2ee.rekey_required` does not trigger automatic MLS commits; offline revoked devices retain usable `epoch <= E` MLS session state until a remaining device connects and commits `E+1`.

### Area 6: Group Membership Changes & Device Revocation
- **Observed Implementation:** `add_members_to_group`, `remove_group_member`, `leave_group`, `redeem_group_invitation` ([backend/apps/groups/services.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/groups/services.py)), `register_e2ee_device` rotation, `approve_pending_device`, and `revoke_e2ee_device` mark affected sessions `mls_rekey_required = True`. Ordinary rosters expose strictly `{"display_name"}` (`test_mls_commits_anti_downgrade_verification_and_group_roster_privacy:581-588`).
- **Verification Evidence:** Static inspection + `test_e2ee_security.py` + `e2eeIntegration.test.tsx`.
- **Assessment / Weaknesses:** `F-07` (HIGH) `GroupJoinRequestReviewView` ([backend/apps/groups/views.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/groups/views.py#L707-L741)) sets `mls_rekey_required=True` via `_admit_user_to_group_locked` but fails to broadcast `e2ee.rekey_required` over WebSocket; `F-05` (HIGH) excluding blocked group members from `devices` splits group tree verification.

### Area 7: Safety-Number Correctness & MITM Resistance
- **Observed Implementation:** Python derives `safety_number_60` and `qr_payload` via `compute_pair_safety_numbers()` ([crypto_utils.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/e2ee/crypto_utils.py#L160-L202)) and pins peer fingerprints in `E2eePeerVerification`. TypeScript defines `computeDeterministicSafetyNumber60()` ([webCryptoHelpers.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/webCryptoHelpers.ts#L34-L91)).
- **Verification Evidence:** Direct static diff + live Python/Node execution proof.
- **Assessment / Weaknesses:** `F-02` (HIGH) algorithms do not match (`'06825 45528...'` vs `'6671230544...'`), and `SecurityDetailsDrawer` never runs client derivation — trusting and echoing server values; `F-15` (LOW) no group peer verification / safety-number UI.

### Area 8: Attachment Encryption, Integrity & Metadata Leakage
- **Observed Implementation:** `encryptAttachmentClientSide()` ([webCryptoHelpers.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/webCryptoHelpers.ts#L159-L208)) uses a fresh 256-bit `AES-GCM` CEK and 96-bit IVs (`blobIvB64`, `thumbIvB64`), puts CEK/IV/plaintext filename/MIME inside MLS `E2eeAppPayloadV1`, computes `SHA-256(ciphertext)`, and uploads `"encrypted.bin"` (`application/octet-stream`) verified by backend `complete_upload_session()`. Server blocks plaintext media uploads on E2EE targets and blocks server forwarding of encrypted attachments.
- **Verification Evidence:** Static inspection + `test_e2ee_media_encryption_and_call_sframe_keys` + `e2eeCryptoVectors.test.ts:329-368`.
- **Assessment / Weaknesses:** `F-09` (MEDIUM) silent unstripped EXIF fallback on GIFs / canvas errors while server marks `exif_stripped=True`; unencrypted metadata columns (`media_category`, exact `size_bytes`, `duration_ms`, `thumbnail_size_bytes`) exposed to server/DB; `attach_ready_media_*` does not reject pre-E2EE `server_managed_storage` ready drafts attached after E2EE activates.

### Area 9: IndexedDB Key Storage & XSS Exposure
- **Observed Implementation:** `cryptoStore.ts` stores a non-extractable 256-bit `AES-GCM` `CryptoKey` in IndexedDB (`meta:device-wrapping-key`) via structured cloning and wraps identities, MLS session blobs, private KeyPackages, and decrypted message caches; `localStorage` and `sessionStorage` remain empty (`e2eeCryptoVectors.test.ts:468-502`).
- **Verification Evidence:** Static inspection + Vitest (`e2eeCryptoVectors.test.ts`, using in-memory headless fallback due to jsdom lacking `indexedDB`).
- **Assessment / Weaknesses:** `F-08` (MEDIUM) non-extractable keys provide zero protection against same-origin XSS calling `crypto.subtle.decrypt`, no CSP headers exist in `index.html` or Django `production.py`, and `clearAllE2eeLocalData()` is never called upon user logout (`authStatus === 'unauthenticated'`).

### Area 10: Zero-Knowledge Backup & Recovery Security
- **Observed Implementation:** `encryptZeroKnowledgeKeyBackup()` ([webCryptoHelpers.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/webCryptoHelpers.ts#L237-L307)) derives a 256-bit `AES-GCM` key from passphrase via `PBKDF2-HMAC-SHA256` (600,000 iterations client default; 200k–5M server accepted bounds). Backend stores only salt, iteration count, nonce, and ciphertext (`E2eeEncryptedBackup`).
- **Verification Evidence:** Static inspection + `test_device_pop_approval_provisioning_and_revocation:318-352` + `e2eeCryptoVectors.test.ts:437-466`.
- **Assessment / Weaknesses:** `F-11` (MEDIUM) backups only save the single device's keypair (`signing*`/`identity*`), NOT `STORE_MLS` sessions or pins — so restoring onto a lost/new browser still cannot read historical messages or advance existing epoch>0 MLS sessions without peer rekey; server allows `200_000` KDF downgrade; client enforces only `length >= 12` without entropy checking.

### Area 11: LiveKit SFrame Encryption, Key Distribution & Rotation
- **Observed Implementation:** `createBrowserLiveKitAdapter()` ([livekitAudioAdapter.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/calls/livekitAudioAdapter.ts#L181-L212)) initializes `ExternalE2EEKeyProvider({ keySize: 256 })` + `livekit-client/e2ee-worker` when `isE2EESupported()`. SFrame media keys are HPKE P-256 sealed per device (`sealCallKeyForDevice`) with strict AAD binding and uploaded to `POST /api/v1/calls/<id>/e2ee-keys/`.
- **Verification Evidence:** Static inspection + unit AAD checks (`e2eeCryptoVectors.test.ts:402-435`) + UI fallback test (`e2eeIntegration.test.tsx:545-692`). **No live LiveKit Cloud SFU media test was run.**
- **Assessment / Weaknesses:** `F-01` (HIGH) PostgreSQL RLS missing `DELETE`/`UPDATE` on `audio_call_e2ee_keys`; `F-04` (HIGH) concurrent rotation race across all remaining participants (`key_epoch = current + 1`), mic enabled before `setSframeEncryptionKey`, silent fallback downgrade to unencrypted `DTLS-SRTP`; `F-13` (MEDIUM) historical SFrame envelope exposure and late-joiner / SFU-eviction-failure exposure windows.

### Area 12: Plaintext / Private-Key Leakage Across APIs, DB, Redis, Logs, Notifications & Storage
- **Observed Implementation:** `validate_e2ee_message_submission` enforces `content == ""`, wipes `ciphertext_b64` and clears `content` on `delete(scope="everyone")`, blanks `reply_to.excerpt`, and blocks server forwarding; `StrictE2eeSerializer` rejects private key parameter names; `PiiRedactingFilter` ([logging.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/common/logging.py)) masks keys/ciphertexts; `admin.py` excludes sensitive key/commit fields and leaves welcomes/backups/call-envelopes unregistered.
- **Verification Evidence:** Static inspection + `test_e2ee_security.py` + `test_phone_privacy.py`.
- **Assessment / Weaknesses:** Media structural metadata (`media_category`, exact byte size, `duration_ms`) and communication graph/epoch/device metadata remain plaintext on backend; minor `F-09` attachment binding risk.

### Area 13: Multi-Device, Offline, Reconnect, Concurrent-Tab & Race-Condition Handling
- **Observed Implementation:** `withE2eeLock()` ([cryptoStore.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/cryptoStore.ts#L51-L74)) chains local Promise queues inside browser Web Locks (`navigator.locks.request`) per target/device. `outboxCipherCacheRef` caches encrypted `client_message_id` frames across outbox retries to avoid ratcheting twice.
- **Verification Evidence:** Static inspection.
- **Assessment / Weaknesses:** `F-05`, `F-06`, `F-07` (`HIGH`), plus `F-10` (MEDIUM): WebSocket consumer hard-caps incoming frames at `WS_MAX_FRAME_BYTES = 16384` ([ws_auth.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/apps/common/ws_auth.py#L41)), whereas backend REST accepts encrypted payloads up to `49152` raw bytes (~65 KB base64) — `ChatsWorkspacePage` and `GroupsPage` send via WS without REST fallback or optimistic failure recovery on `payload_too_large` or `e2ee_*` WS errors.

### Area 14: Authentication, Authorization, RLS & Server-Side Trust Boundaries
- **Observed Implementation:** Endpoints authenticate via `SupabaseJWTAuthentication` + `IsSupabaseAuthenticated`, wrap mutations in `rls_user_atomic`, and scope elevated cross-user key lookups via `rls_elevated_scope("app.allow_e2ee_lookup")` backed by `can_lookup_user_e2ee_keys(UUID)` (`SECURITY DEFINER SET search_path = pg_catalog, public`, granted solely to `pmp_app_runtime`).
- **Verification Evidence:** Static SQL & Python inspection. **Live PostgreSQL `pmp_app_runtime` execution was NOT verified in this environment.**
- **Assessment / Weaknesses:** `F-01` (HIGH) missing `DELETE`/`UPDATE` RLS policies on `audio_call_e2ee_keys`; `F-03` (HIGH) client `AuthenticationService` trusts server-returned `devices`.

### Area 15: Cryptographic Test Vectors, Negative Tests, Tampering & Cross-Device Integration Tests
- **Observed Implementation:** Backend pytest (`91 passed`) and Frontend Vitest (`12 files, 79 passed`) pass cleanly, including RFC 9420 `ts-mls` lifecycle, tamper/replay rejection, AES-GCM/HPKE AAD failures, and PBKDF2 negative tests.
- **Verification Evidence:** Fresh full execution of `ruff`, `manage.py check`, `makemigrations --check`, `pytest`, `tsc`, `eslint`, `vitest run`, `vite build`, and standalone Python/Node parity script.
- **Assessment / Weaknesses:** `F-14` (MEDIUM) — Zero Python↔TypeScript parity tests (allowing `F-02` mismatch), backend tests run on SQLite skipping all Postgres RLS DDL (`F-01` escaped detection), backend E2EE tests submit dummy ASCII base64 rather than real MLS bytes, and `e2eeIntegration.test.tsx` mocks away `E2eeContext` with `makeMockE2eeContext()`.

---

## 4. Direct Answers to All 10 Mandatory Investigation Questions

1. **Do non-extractable IndexedDB CryptoKeys actually protect against same-origin XSS?**  
   **No.** While non-extractable `CryptoKey` objects prevent exporting raw key bytes (`wrapKey`), same-origin XSS shares the IndexedDB origin and `SubtleCrypto` execution context. Malicious JavaScript in that origin can obtain the `CryptoKey` handle from `pmp-e2ee-store-v1` (`STORE_META`), invoke `crypto.subtle.decrypt` (`openJson`) to recover plaintext ECDSA/HPKE private keys (`STORE_META`), MLS session keys (`STORE_MLS`), private KeyPackages (`STORE_KP`), and decrypted message history (`STORE_DECRYPTED`), or directly read live decrypted state in memory/DOM (`F-08`).

2. **Does device revocation remain secure when the revoked device is offline?**  
   **Partially (Delayed Forward Cutoff, Vulnerable Window Until Rekey).** `revoke_e2ee_device()` immediately revokes server trust, deletes unused KeyPackages and call key envelopes, and sets `mls_rekey_required = True` (`validate_e2ee_message_submission` refuses new messages until rekeyed). However, an offline revoked device retains valid local IndexedDB MLS `epoch = E` secrets and previously received messages (`F-08`). Future epochs `E + 1` become unreadable only **after** another active user commits a `Remove` commit — which is **not** triggered automatically (`F-07`) — and on live PostgreSQL, call SFrame envelope deletion fails due to missing `FOR DELETE` RLS (`F-01`).

3. **Does server-side Proof-of-Possession prevent identity substitution by a malicious server?**  
   **No.** `verify_device_proof_of_possession()` proves only that whoever registered a keypair held its private key at registration time. Under the Malicious Server threat model, the server can register its own keypair under a rogue `device_id` and return it in `GET /api/v1/e2ee/(conversations|groups)/<id>/status/`. Because `createPinnedAuthenticationService()` validates MLS leaves strictly against that server-supplied `devices` response without independent out-of-band key verification or client-pinned safety numbers (`F-02`, `F-03`), a malicious server can execute a silent key-substitution attack.

4. **Does the custom 60-digit safety-number algorithm have sufficient cryptographic security?**  
   **No — Both Broken by Implementation Divergence and Weakened by Server Trust (`F-02`).** Combinatorially, 60 decimal digits provides ~199.3 bits (`10^60`) of output derived from a 512-bit digest (~100-bit preimage/collision difficulty if salted properly). However: (a) Python (`compute_pair_safety_numbers`) and TypeScript (`computeDeterministicSafetyNumber60`) use completely incompatible hash iterations and QR formats, producing different outputs on identical inputs; (b) `SecurityDetailsDrawer` never calls the TypeScript derivation and verifies only the server-supplied string; (c) Python omits account UUIDs from its hash seed (`seed = "pmp-safety-v1:{fp0}:{fp1}"`); and (d) group threads have no safety-number verification UI (`F-15`).

5. **Do MLS group removals actually prevent removed members from accessing future epochs?**  
   **Cryptographically Yes (in `ts-mls`), Operationally Delayed (`F-05`, `F-07`).** `ts-mls@2.0.0` TreeKEM `Remove` proposals exclude removed leaves from `epoch + 1` secrets, proven by `e2eeCryptoVectors.test.ts:287-295`. Operationally, removal marks `mls_rekey_required = True`, blocking new messages until someone rekeys — **but** rekeying is not automated on `e2ee.rekey_required`, and subsequent multi-epoch catchup breaks for offline members once removed leaves vanish from `status.devices` (`F-05`), and excluding blocked group members removes or desynchronizes valid members (`F-05`).

6. **Does `mls_rekey_required` reliably lead to completed MLS commits?**  
   **No (`F-07`, `F-12`).** `E2eeContext.handleWsE2eeEvent` (`1004-1014`) only deletes in-memory status caches and increments `statusVersion`; pages subsequently call `syncTargetSessionLocked(..., forceRekeyIfNeeded = false)`. Thus commits happen **only** when a user manually triggers "Apply Pending Key Rotation Now" or attempts to send a message. Additionally, `GroupJoinRequestReviewView` does not emit `e2ee.rekey_required` on join approval (`backend/apps/groups/views.py:734-741`), `claim_packages=True` fails with `409` if *any* unchanged device in the group has 0 KeyPackages (`F-12`), and if all devices lose local `STORE_MLS` while `current_mls_epoch >= 1`, no commit branch in `attemptCommit` can execute (`F-07`).

7. **Does SFrame key rotation actually exclude removed participants?**  
   **Partially / Unreliably (`F-01`, `F-04`, `F-13`).** Server revocation removes envelopes in SQLite tests and blocks future `GET /calls/<id>/e2ee-keys/` fetches. However: (a) on PostgreSQL `pmp_app_runtime`, `DELETE` and `UPDATE` on `audio_call_e2ee_keys` are blocked by missing RLS policies (`F-01`); (b) remaining group participants simultaneously race on `key_epoch = current + 1` causing key overwrites/mismatches (`F-04`); (c) browsers without encoded streams or failed setups silently downgrade to `dtls_srtp_transport` (`F-04`); and (d) if LiveKit SFU eviction fails temporarily, connected peers retain the SFU stream until pending revocation recovery completes (token TTL expiry does not force-disconnect established WebRTC sessions, `F-13`).

8. **Can attachment metadata and filenames leak through any backend path?**  
   **Filenames & MIME Anonymized; Side-Channel Metadata & Unstripped EXIF Remain (`F-09`).** `original_filename` (`encrypted.bin`), `file_extension` (`bin`), and `mime_type` (`application/octet-stream`) are scrubbed by `media/services.py` and download URLs. **However:** (a) unencrypted structural metadata (`media_category`, exact ciphertext `size_bytes`, client-reported `duration_ms`, `has_encrypted_thumbnail`, `thumbnail_size_bytes`) is stored in PostgreSQL and exposed in API/WS DTOs; (b) `stripImageExifAndBuildThumb()` silently returns the raw unstripped `file` (preserving EXIF/GPS tags) for GIFs or when canvas rendering fails while backend sets `exif_stripped=True`; and (c) `attach_ready_media_*` does not verify `encryption_scheme == client_e2ee_aes_gcm` on pre-existing `READY` drafts when transitioning a thread to E2EE.

9. **Are PBKDF2 backup parameters and recovery flows secure?**  
   **Cryptographically Acceptable Minimum, Architecturally Incomplete Recovery (`F-11`).** Client defaults (`PBKDF2-HMAC-SHA256`, `600,000` iterations, 16-byte random salt, 12-byte random IV, `AES-256-GCM`) align with OWASP 2023 guidance, though backend accepts down to `200,000` iterations (`serializers.py:114`) and frontend enforces only 12 characters with no entropy check (`AccountSettingsPage.tsx:445`). Critically, backup restores **only** the single device's `signing`/`identity` keypair — omitting MLS session states, ratchets, and safety-number pins — meaning device-loss recovery cannot decrypt historical messages or even active `epoch >= 1` sessions without external peer rekeying.

10. **Does MLS cipher-suite documentation correctly distinguish AES-128-GCM from attachment AES-256-GCM?**  
    **Yes.** [PHASE_10_THREAT_MODEL_AND_PROTOCOL.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_THREAT_MODEL_AND_PROTOCOL.md) explicitly distinguishes RFC 9420 MLS `MLS_128_DHKEMP256_AES128GCM_SHA256_P256` (128-bit `AES-GCM`) from client-side attachment, local IndexedDB wrapping, and passphrase-backup encryption (`AES-256-GCM`), and [SecurityDetailsDrawer.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/components/SecurityDetailsDrawer.tsx#L94) surfaces the exact MLS ciphersuite identifier.

---

## 5. Verification Methodology & Evidence Distinction

| Verification Layer | Command / Source Inspected | Outcome | Real-Infra Status |
|---|---|---|---|
| **Static Audit (Backend & RLS SQL)** | Direct inspection of `apps/e2ee/*`, `apps/messaging/*`, `apps/groups/*`, `apps/media/*`, `apps/calls/*`, `apps/common/*`, `migrations/*` | Complete (`15` findings logged) | Static Only |
| **Static Audit (Frontend Crypto & UI)** | Direct inspection of `src/modules/e2ee/*`, `livekitAudioAdapter.ts`, `CallContext.tsx`, `uploadManager.ts`, `ChatsWorkspacePage.tsx`, `GroupsPage.tsx`, `AccountSettingsPage.tsx` | Complete | Static Only |
| **Backend Lint / Checks / Migrations** | `ruff check .`, `manage.py check`, `manage.py makemigrations --check --dry-run` | **PASS** (0 issues) | Local Runtime |
| **Backend Test Suite (`pytest`)** | `.venv/Scripts/pytest.exe -v` | **PASS** (`91 passed, 2 warnings` in `17.30s`) | **SQLite `:memory:` + `InMemoryFakeRedis` + `InMemoryChannelLayer`** (Postgres RLS SQL skipped!) |
| **Frontend TypeScript / Lint / Build** | `npm run typecheck`, `npm run lint`, `npm run build` | **PASS** (0 errors, `tsc` + `eslint` + Vite `1.33s`) | Local Build Only |
| **Frontend Test Suite (`vitest`)** | `npm test` (`vitest run`) | **PASS** (`12 files, 79 passed` in `13.69s`) | **jsdom** (lacks `indexedDB`, `@napi-rs/canvas`, real LiveKit SFU; mocks `E2eeContext` in UI suite) |
| **Dependency Advisory Audit** | `npm audit --json`, `pip list` | **PASS** (`0` npm advisories; `cryptography==51.0.1`, `ts-mls==2.0.0`) | Dependency Metadata |
| **Safety Number Empirical Parity Probe** | Executed Python `compute_pair_safety_numbers` vs exact TypeScript `computeDeterministicSafetyNumber60` in Node WebCrypto | **FAIL (Confirmed Mismatch)** — `06825 45528...` vs `6671230544...` | Local Reproducible Script |
| **Live Cloud Services (Supabase PG/Storage, Upstash, LiveKit)** | `.env` / `backend/.env` check (`False`, `False`) | **UNVERIFIED** | **Not configured / Not executed** |

---

## 6. Final Verdict

**VERDICT: `NEEDS CORRECTIONS`**

Phase 10 demonstrates strong architectural intent and clean separation of concerns, **but fails independent security acceptance criteria** due to unresolved **High-severity** defects (`F-01` through `F-07`) spanning PostgreSQL RLS `DELETE`/`UPDATE` gaps, server-trusted and mismatched 60-digit safety numbers, malicious-server key-list trust, concurrent SFrame rotation races and silent DTLS-SRTP fallback, offline multi-epoch MLS commit catchup failures, first-device enrollment race conditions, and non-automatic/deadlocking rekey paths.

**Recommendation:** Do **not** begin Phase 11. Address all findings tracked in [PHASE_10_FINDINGS_AND_REMEDIATION.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_FINDINGS_AND_REMEDIATION.md) and execute verification against a real PostgreSQL `pmp_app_runtime` instance before re-audit.
