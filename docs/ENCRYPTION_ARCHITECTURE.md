# End-to-End Encryption (E2EE) Architecture

**Document ID:** `E2EE-ARCH-001`  
**Phase Status:** `PHASE 10 — Implemented & Verified Locally (READY FOR OWNER REVIEW)`  
**Last Updated:** December 13, 2026

*(For full threat modeling, protocol proofs, and dependency mapping see [PHASE_10_THREAT_MODEL_AND_PROTOCOL.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_THREAT_MODEL_AND_PROTOCOL.md) and [PHASE_10_IMPLEMENTATION_REPORT.md](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/docs/PHASE_10_IMPLEMENTATION_REPORT.md).)*

---

## 1. Security Objectives & Threat Model

### 1.1 Core Confidentiality Guarantee
Under the Privacy Messaging Platform's E2EE architecture, the **application server (Render / Django), PostgreSQL database (Supabase), Redis channel layer (Upstash), Supabase Storage, and LiveKit Cloud SFU** act as **untrusted/honest-but-curious transport and ciphertext relays**. Once an individual chat, group, encrypted attachment, or SFrame-capable audio call enables E2EE, backend infrastructure stores and routes only authenticated ciphertexts and opaque public key metadata — never plaintext message text, reply excerpts, attachment filenames/MIME types, attachment Content Encryption Keys (CEKs), voice/file bytes, or private device keys.

### 1.2 Cryptographic Properties Enforced
1. **End-to-End Confidentiality & Integrity:** IETF RFC 9420 Messaging Layer Security (`MLS_128_DHKEMP256_AES128GCM_SHA256_P256`) for messages; random 256-bit `AES-256-GCM` keys + `SHA-256` ciphertext verification for attachments; HPKE P-256 envelopes for provisioning and 256-bit LiveKit SFrame call media keys.
2. **Forward Secrecy (FS):** MLS `SecretTree` per-generation ratcheting immediately advances/invalidates decryption keys after consumption (replay rejection), and TreeKEM epochs rotate on additions.
3. **Post-Compromise Security (PCS):** MLS `Commit` (`add`, `remove`, `update`) and call `sframe_key_epoch` rotation exclude removed group members and revoked devices from all subsequent epochs.
4. **Asynchronous Multi-Device Establishment:** Devices publish signed single-use MLS `KeyPackage` objects to PostgreSQL; senders atomically claim KeyPackages, emit MLS `Commit` + `Welcome` messages (`ratchetTreeExtension: true` embedded inside encrypted `GroupInfo`), and support offline delivery.

---

## 2. Protocol & Library Selection (Phase 10 Implementation Decision)

### 2.1 Why IETF MLS (`ts-mls@2.0.0`) Was Implemented for Web Phase 10
- **Unified Multi-Device 1:1 & $O(\log N)$ Group Protocol:** Instead of maintaining separate X3DH/Double Ratchet (1:1) and Sender Keys (group) stacks with $O(N)$ rekey cost on group removals, a single IETF RFC 9420 MLS state machine covers both multi-device 1:1 conversations and multi-device groups uniformly via TreeKEM (`ts-mls@2.0.0` `MLS_128_DHKEMP256_AES128GCM_SHA256_P256`).
- **Audited Underlying Primitives + Pure TypeScript Worker Execution:** `ts-mls@2.0.0` executes via `nobleCryptoProvider` (`@noble/curves@2.4.0`, `@noble/ciphers@2.4.0`, `@noble/hashes@2.4.0` — primitives audited by Cure53, Trail of Bits, and Kudelski) alongside WebCrypto native `SubtleCrypto`, runs off the main thread in [mls.worker.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/mls.worker.ts), and requires zero complex native WASM buildchains on Vite/Vercel during Phase 10.
- **Honest Audit Limitation Disclosure:** `ts-mls@2.0.0` itself has **not** undergone an independent third-party formal security audit comparable to `openmls` (MIT, SRLabs-audited) or `vodozemac` (Apache 2.0, Least Authority-audited).
- **Clean Upgrade Seam Preserved:** All protocol code is isolated behind [mlsWorkerClient.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/mlsWorkerClient.ts) and versioned envelopes (`encryption_version=1`), allowing a future swap to compiled `openmls` WASM (Web) + Nitro/UniFFI Rust bindings (React Native / Expo Dev Client) by bumping `encryption_version` without altering REST schemas, RLS policies, or UI components.

---

## 3. Key Types, Multi-Device & Group Key Rotation Architecture

### 3.1 Per-Device Key Hierarchy
- **Device Signing Identity Key (`IK_sig`):** ECDSA P-256 keypair generated inside the client browser, pinned in IndexedDB encrypted storage; public key uploaded with a signed domain-separated Proof-of-Possession (`pmp-e2ee-device-register-v1:...`) verified server-side by `cryptography==51.0.1`.
- **Device HPKE Key (`IK_kem`):** DHKEM(P-256, HKDF-SHA256) keypair used for device provisioning envelopes and per-participant SFrame audio call key wrapping.
- **One-Time MLS KeyPackages:** Up to 25 KeyPackages generated initially and automatically replenished when active server reserve drops below 8.
- **Strict Identity Privacy Guardrail:** MLS Leaf credentials encode strictly `dev:<device_uuid>` — NEVER phone numbers, usernames, emails, or raw `auth_user_id` values — keeping ordinary group rosters `[{"display_name"}]`-only.

### 3.2 Multi-Device Trust, Provisioning & Revocation
- **First Active Device:** Automatically marked `trust_state="active"` on first registration.
- **Secondary Browser / Device:** Enters `trust_state="pending_approval"` (and any key rotation / re-enrollment while another device remains active is demoted back to `pending_approval`) until an existing `active` device approves it via `POST /api/v1/e2ee/devices/<id>/approve/` with an explicit ECDSA/Ed25519 cryptographic endorsement (`endorse-v1`, verified via `verify_device_endorsement_signature`) and optional HPKE provisioning envelope, or recovers via the user's zero-knowledge backup.
- **Revocation:** Calling `DELETE /api/v1/e2ee/devices/<id>/revoke/` (or `/api/v1/devices/<id>/revoke/`) sets `revoked_at`, revokes the device E2EE keys, clears active `AudioCallE2eeKeyEnvelope` records, marks shared conversations/groups `mls_rekey_required=True`, and triggers immediate local key wipe over WebSocket `e2ee.device.revoked`.

### 3.3 Mandatory Group & Call Key Rotation Triggers
1. Group member added, approved (`GroupJoinRequestReviewView`), or redeemed via invite.
2. Group member removed or voluntarily leaves (`remove_group_member` / `leave_group`).
3. Any participant registers/approves a new device or revokes an existing device.
4. During an active call, participant join/leave/removal or block purges `AudioCallE2eeKeyEnvelope` records and rotates `sframe_key_epoch` atomically under `expected_sframe_key_epoch` CAS protection (`409 call_key_epoch_conflict` on race loser). Once conversation/group `e2ee_enabled=True`, calls enforce `sframe_required=True` fail-closed.

---

## 4. Client-Side Attachment Encryption Flow

1. Sender selects file/voice/video attachment (`encryptClientSide=true` when E2EE is active).
2. Images undergo canvas re-encoding in [webCryptoHelpers.ts](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/webCryptoHelpers.ts) (`stripImageExifAndBuildThumb`) to strip EXIF/GPS metadata fail-closed: decode/canvas failures abort the upload rather than falling back to unstripped bytes, SVG uploads are rejected, and animated GIFs fail closed unless explicitly opted in (`allowUnstrippedAnimatedGif=true`, recording `exif_stripped=false` accurately).
3. Client generates a fresh random **256-bit AES-GCM CEK** and 96-bit IVs (`blobIvB64`, `thumbIvB64`), encrypts file & thumbnail bytes to `application/octet-stream`, and computes `SHA-256(ciphertext)`. `durationMs` is kept exclusively inside the encrypted `EncryptedAttachmentKeyMeta` payload (backend scrubs `duration_ms=None` for `client_e2ee_aes_gcm`).
4. Client requests signed upload URLs with `encryption_scheme="client_e2ee_aes_gcm"`, `original_filename="encrypted.bin"`, `mime_type="application/octet-stream"` (zero plaintext filename/MIME leaked to backend or storage). Plaintext attachments (`server_managed_storage`) are rejected once `e2ee_enabled=True`.
5. Client uploads encrypted bytes to Supabase Storage signed URL, verifies upload with `ciphertext_sha256`, and embeds `{ id, filename, mimeType, sizeBytes, durationMs, cekB64, blobIvB64, thumbIvB64, ciphertextSha256 }` strictly inside the MLS encrypted `E2eeAppPayloadV1`.
6. *Transparent Group Photo Exception:* Group avatar photos (`media_category="group_photo"`) remain server-managed signed images without E2EE key wrapping so group header icons render uniformly alongside group names and descriptions.

---

## 5. Local Storage, Verification & Zero-Knowledge Backup

### 5.1 Non-Extractable Local Key Store & CSP (`cryptoStore.ts`, `vercel.json`)
- Stored in origin-isolated IndexedDB (`pmp-e2ee-store-v1`, DB_VERSION=3) encrypted via a **non-extractable WebCrypto `AES-256-GCM` wrapping key** (`extractable: false`), synchronized with `navigator.locks` + in-memory serialization queues (`withE2eeLock`).
- Local keys/pins/decrypted messages are wiped on explicit sign-out (`AuthContext.signOut` / `SIGNED_OUT` via `clearAllE2eeLocalData()` and `pmp:explicit-signout`), never on transient HTTP/network failures. Hardened Vercel HTTP headers (`script-src 'self'`, `worker-src 'self' blob:`, `object-src 'none'`, `frame-ancestors 'none'`) are defined in [vercel.json](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/vercel.json) alongside `SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"` in [production.py](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/backend/config/settings/production.py).
- Plaintext UI message history (needed because RFC 9420 advances/retires `SecretTree` read keys immediately on first decryption) is persisted ONLY inside the encrypted IndexedDB `decrypted_msgs` object store — NEVER in `localStorage`, `sessionStorage`, or backend tables.

### 5.2 Canonical `pmp-safety-v2` Numbers & Client-Side Key Change Alerts
- Both client (`computeSafetyNumber60FromFingerprints` over `computeAccountFingerprintHex`) and backend (`compute_safety_number_60_from_fingerprints` over `compute_account_fingerprint_sha256`) compute byte-for-byte identical **60 contiguous digit** safety codes and `pmp-verify:v2:...` QR payloads using 1,024 iterations of `SHA-512` over lexicographically sorted lowercase account SHA-256 fingerprints.
- Clients compute and verify safety numbers **locally** from raw device signing/HPKE public keys (never trusting server-supplied `safety_number_60` or `identity_changed=false` blindly) and persist trusted device/account pins in IndexedDB `STORE_PINS` (`pinnedDeviceIds`, normalized whitespace comparison). Any mismatch or peer device change blocks blind encryption until reviewed in [SecurityDetailsDrawer.tsx](file:///c:/Users/SANJEET%20CHAUHAN/Desktop/group%20chatting%20application/src/modules/e2ee/components/SecurityDetailsDrawer.tsx), which also provides per-member client-side group safety verification (preserving `[{"display_name"}]`-only group privacy).

### 5.3 Zero-Knowledge Cloud Recovery Backup (Option 1 Adopted)
- Users may optionally upload an encrypted device identity backup derived via **PBKDF2-SHA256 ($\ge 600{,}000$ iterations mandatory minimum)** + AES-256-GCM stored in `e2ee_encrypted_backups` (`PUT /api/v1/e2ee/backup/`, backed by DB constraint `chk_e2ee_backup_kdf_iters_600k`). Users may explicitly opt in to include encrypted MLS session states and `STORE_PINS` in backups (`includeMlsSessions`), with explicit UI disclosure that device-only backups cannot decrypt prior historical messages on newly restored browsers.

---

## 6. Metadata Visible to Server (Explicit Transparency)

Even under strict E2EE, server infrastructure necessarily observes routing and abuse-prevention metadata:
- Conversation/group IDs, participant display names, `device_id`, MLS `epoch` integers, server sequence numbers (`seq_num`), ciphertext byte lengths, attachment upload quotas & `ciphertext_size_bytes`, timestamps, call start/end/duration metadata, and LiveKit signaling room state.
- **Strictly NOT visible to server on E2EE paths:** Message plaintext, reply quote excerpts (`reply_to.excerpt = ""`), encrypted attachment filenames/MIME types/bytes/CEKs, SFrame raw 256-bit audio media keys, device private signing/HPKE keys, or phone numbers.
