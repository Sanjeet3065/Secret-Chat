# Requirements Specification

**Document ID:** `REQ-SPEC-001`  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
**Traceability:** Derived directly from Owner Requirements Sections 1–21.

---

## 1. Functional Requirements

### FR-AUTH: Authentication & Account Lifecycle
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-AUTH-01` | User registration with phone number, mandatory Phone OTP verification, password, and initial display name | Must | Supabase Auth `signUp` / `verifyOtp`; incomplete OTP prevents profile activation |
| `FR-AUTH-02` | Password-based sign-in with verified phone identity | Must | Supabase Auth JS SDK directly on frontend |
| `FR-AUTH-03` | Optional passwordless Phone OTP login | Must | Supabase `signInWithOtp` + `verifyOtp` |
| `FR-AUTH-04` | Forgot password & OTP-based password recovery | Must | OTP challenge followed by authenticated password update |
| `FR-AUTH-05` | Secure persistent sessions & automatic JWT refresh | Must | Supabase JS SDK refresh flow; short-lived access tokens (`ES256`/`RS256`) |
| `FR-AUTH-06` | Multi-device login & active device/session listing | Must | Backend `devices` + `user_sessions` registry synchronized on auth/WS connect |
| `FR-AUTH-07` | Single-session & all-other-sessions revocation | Must | Updates backend session revocation table + Redis revocation blocklist + closes active WebSockets |
| `FR-AUTH-08` | Secure logout (local key material wipe option + session revoke) | Must | Clears local tokens, unsubscribes Web Push, closes WS |
| `FR-AUTH-09` | Self-service account deletion | Must | Purges profile, memberships, device keys, media blobs, and deletes `auth.users` via privileged backend job |

### FR-PRIV: Privacy & Identity Controls
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-PRIV-01` | Zero phone-number exposure across all user-facing surfaces | Critical | Database, Auth, Backend, Serializer, WS, Storage, Push, Logs ([PRIVACY_REQUIREMENTS.md](PRIVACY_REQUIREMENTS.md)) |
| `FR-PRIV-02` | No public phone directory and no public `@username` / `@handle` system | Critical | Enforced at schema and query layer |
| `FR-PRIV-03` | Ordinary group member list exposes ONLY member `display_name` | Critical | Dedicated serializer returns `[{ "display_name": "..." }]`; no IDs, photos, roles, or metadata |
| `FR-PRIV-04` | Separate admin-only endpoints for group member management | Must | Strict server-side admin/owner RBAC; ordinary members receive `403 Forbidden` |
| `FR-PRIV-05` | User privacy controls (last seen / online status, avatar visibility, searchability, read receipts, status audience, group add permission) | Must | Stored in `privacy_settings` (`contacts \| invite_approval_only \| nobody` for group adds) and enforced server-side before returning fields or permitting additions |

### FR-MSG: Personal One-to-One Real-Time Messaging
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-MSG-01` | Real-time 1:1 text & emoji message send/receive via WebSocket | Must | E2EE ciphertext payload; zero REST round trip per message |
| `FR-MSG-02` | Delivery lifecycle receipts (`sent`, `delivered`, `seen`) | Must | `sent` = DB commit; `delivered` = recipient device receipt; `seen` = read cursor update (respecting read-receipt privacy) |
| `FR-MSG-03` | Typing indicators | Must | Ephemeral Redis/Channels event with TTL; never persisted to PostgreSQL |
| `FR-MSG-04` | Reply (quote reference), Forward, Edit (with edit marker/window), Delete (for me / for everyone) | Must | Reply metadata & edited ciphertext inside E2EE payload or authenticated envelope |
| `FR-MSG-05` | Emoji reactions per message | Must | Ciphertext or structured encrypted reaction envelope + idempotent upsert |
| `FR-MSG-06` | Message search | Must | Client-side search across decrypted local IndexedDB/SQLite cache (preserves E2EE!) |
| `FR-MSG-07` | Pin conversation, Archive conversation, Mute conversation, Starred messages | Must | Per-user/per-member state in `conversation_members` / `starred_messages` |
| `FR-MSG-08` | Disappearing messages (per-conversation TTL timer) | Must | Client enforces local deletion + server sets `expires_at` for automated server purge |
| `FR-MSG-09` | Accurate unread message counts | Must | Derived from `conversation.last_seq - member.last_read_seq` |
| `FR-MSG-10` | Offline queue, retry on failure, idempotency & duplicate prevention | Must | Client outbound queue + `(conversation_id, sender_device_id, client_msg_id)` unique constraint |
| `FR-MSG-11` | Sequence-based pagination & multi-device history sync | Must | Keyset cursor pagination on `seq_num`; zero offset pagination |

### FR-GRP: Group Messaging
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-GRP-01` | Group creation (name, optional photo, initial invited/contact members respecting recipient `group_add_permission`) | Must | Only contacts permitting direct group adds may be added immediately; otherwise routed via consent-based direct invitation or blocked cleanly |
| `FR-GRP-02` | Admin & Owner role management, admin transfer, restrict-who-can-add-members | Must | Enforced via server RBAC on group mutation endpoints |
| `FR-GRP-03` | Group invitations, revocable invite links, QR codes, optional admin join approval | Must | Tokenized invite codes hashed at rest; expiry and max-use caps |
| `FR-GRP-04` | Group messaging, replies, reactions, deletion, notifications, mute | Must | E2EE group session keys + per-user notification preferences |
| `FR-GRP-05` | Leave group & Delete group (owner) | Must | Mandatory group E2EE key rotation on every member removal/leave |
| `FR-GRP-06` | Group history sync for active members (bound by join epoch for forward secrecy) | Must | New members cannot decrypt pre-join epochs unless policy explicitly shares history (see [ENCRYPTION_ARCHITECTURE.md](ENCRYPTION_ARCHITECTURE.md)) |

### FR-CONT: Contacts & User Discovery
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-CONT-01` | Search users by `display_name` with duplicate-name disambiguation | Must | Disambiguate safely via non-PII mutual/invite context or user-approved tagless card (no phone/handle leak); rate-limited against scraping |
| `FR-CONT-02` | Consent-based contact requests (send, accept, reject, cancel) with cooldown & rate limits | Must | Prevents unsolicited direct messaging; post-rejection cooldown and daily request caps block request spam |
| `FR-CONT-03` | Add/remove contacts & assign private local contact nicknames | Must | Nicknames private to owner's `contacts` row (or encrypted client-side) |
| `FR-CONT-04` | Block user & Report user (spam, harassment, abuse moderation) | Must | Blocking severs messaging, presence, status, group additions, notifications, and audio call invites across Backend, API, WS, and Push |
| `FR-CONT-05` | Revocable personal invite links & QR codes | Must | Allows sharing identity securely out-of-band without revealing phone number |

### FR-MEDIA: Media, Voice & Document Sharing
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-MEDIA-01` | Share images, ordinary video attachments, PDFs, documents, audio files, voice messages | Must | Ordinary video files are downloadable/playable attachments only (no live video streaming/calling) |
| `FR-MEDIA-02` | Client-side encryption prior to upload (for E2EE chats) | Must | AES-256-GCM random CEK; key transmitted inside E2EE message envelope |
| `FR-MEDIA-03` | Upload & download progress tracking + safe file previews | Must | Direct XHR/Fetch/Tus upload to Supabase Storage signed URL |
| `FR-MEDIA-04` | File size caps, MIME allowlist & magic-byte validation | Must | Respects Supabase Free 50 MB max single-file limit (recommend 25 MB app cap initially) |
| `FR-MEDIA-05` | Strictly private storage buckets with short-lived signed download URLs | Must | Server verifies conversation membership before minting signed URL (60s–300s TTL) |
| `FR-MEDIA-06` | Retention & orphan blob cleanup | Must | Scheduled/background cleanup for expired or deleted message blobs |

### FR-CALL: Audio-Only Calling
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-CALL-01` | 1:1 and group audio calls via LiveKit Cloud (WebRTC + Opus) | Must | Server mints short-lived LiveKit JWT restricted to `TrackSource.MICROPHONE` |
| `FR-CALL-02` | Full call signaling lifecycle (incoming, outgoing, accept, reject, cancel, busy, timeout, end) | Must | Delivered over Django Channels WebSocket + push fallback |
| `FR-CALL-03` | Participant management, mute/unmute, audio output/speaker routing | Must | Native browser `MediaDevices.selectAudioOutput` (where supported) & React Native audio routing |
| `FR-CALL-04` | Call history & missed call records | Must | Persisted in `audio_calls` and `call_participants` |
| `FR-CALL-05` | Network adaptation & automatic call reconnection | Must | LiveKit ICE restart + Opus FEC/DTX; clear reconnecting UI state |
| `FR-CALL-06` | **Strict Video Exclusion:** Zero video call, camera track, or screen-share capability | Critical | Enforced in frontend permissions, LiveKit JWT `canPublishSources`, and backend schemas |

### FR-STAT & FR-NOTIF: Status & Real-Time Notifications
| ID | Requirement | Priority | Enforcement / Design Notes |
|---|---|---|---|
| `FR-STAT-01` | Text & image status updates with automatic expiry (default 24h) | Must | Encrypted status payloads or audience-restricted signed media |
| `FR-STAT-02` | Status audience privacy (all contacts, except..., only share with...) & viewer tracking | Must | Server-enforced ACL on fetch and viewer recording |
| `FR-NOTIF-01` | In-app real-time notifications & background Web Push (VAPID) notifications | Must | Generic notification content by default (no plaintext message body or phone number) |
| `FR-NOTIF-02` | Per-conversation mute & global notification preference controls | Must | Checked server-side before emitting push notifications |

---

## 2. Non-Functional Requirements Summary

| Category | Requirement | Target / Policy |
|---|---|---|
| **Performance** | Message delivery & ACK latency | p95 ≤ 300 ms under defined benchmark conditions ([PERFORMANCE_ARCHITECTURE.md](PERFORMANCE_ARCHITECTURE.md)) |
| **Performance** | Audio call connection time | p95 ≤ 3 seconds under defined benchmark conditions |
| **Reliability** | Acknowledged message durability | Zero acknowledged-message loss; idempotent retries |
| **Availability** | Graceful recovery on disconnect | Exponential backoff + jitter + sequence backfill |
| **Security** | Transport & Auth | TLS 1.2+/WSS everywhere; asymmetric JWKS JWT verification; rate limiting on OTP/APIs/WS |
| **Privacy** | PII & Content Isolation | Zero phone exposure; zero plaintext message logging; E2EE server blindness |
| **Design & UX** | Original premium aesthetic | Distinctive, original UI (does NOT copy WhatsApp, Telegram, or existing apps); zero glassmorphism/excessive gradients; Light/Dark themes |
| **Accessibility** | UI compliance | WCAG 2.1 AA contrast, full keyboard navigation, semantic ARIA controls |
| **Portability** | Multi-platform readiness | API-first contracts reusable for React Native + Expo mobile apps |

---

## 3. Compliance & Constraint Traceability

- **Exact 5 Services Constraint:** Vercel, Render, Supabase, Upstash, LiveKit Cloud ONLY.
- **No Unverified Claims:** Performance numbers are engineering targets requiring Phase 12 load testing under documented test topologies.
- **No Code in Phase 01:** Zero application code, migrations, or package installs performed during Phase 01.
