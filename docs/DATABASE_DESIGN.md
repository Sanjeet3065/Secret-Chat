# Database Architecture & PostgreSQL Schema Design

**Document ID:** `DB-DESIGN-001`  
**Database Engine:** Supabase PostgreSQL (15+/16+) via Supavisor Connection Pooler  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
**Status:** Design specification only (no DDL executed or migrations created in Phase 01).

---

## 1. Core Database Design Principles

1. **Structural Phone-Number Isolation:** `auth.users` (Supabase Auth managed schema) is the **sole** table storing raw E.164 phone numbers. Public messaging tables (`user_profiles`, `conversations`, `messages`, `group_memberships`) contain **zero** phone columns and zero foreign keys referencing phone numbers.
2. **Opaque Internal Identity Decoupling:** `private_identity_mappings` maps Supabase `auth.users.id` $\leftrightarrow$ `internal_user_id` (`user_profiles.id`), plus an HMAC-SHA256 blinded phone hash (`phone_hmac`) using a server-side secret pepper for anti-abuse deduplication. Client roles (`anon`, `authenticated`) have **zero** SQL/PostgREST read access to `private_identity_mappings`.
3. **E2EE Server Blindness:** `messages`, `attachments`, and `status_updates` store encrypted ciphertext payloads, authentication tags/IVs, and opaque metadata—never plaintext body text or attachment decryption keys.
4. **Keyset Pagination & High-Throughput Indexing:** Message history queries use `(conversation_id, seq_num DESC)` composite indexes for $O(\log N)$ cursor reads without `OFFSET` scans.
5. **Defense-in-Depth RLS:** Even though Django connects via backend credentials, **Row Level Security (RLS)** is enabled on all `public` tables and `storage.objects` to prevent accidental exposure over Supabase's auto-generated PostgREST API.

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    private_identity_mappings ||--|| user_profiles : "maps auth_user_id to profile_id"
    user_profiles ||--o{ devices : "owns"
    devices ||--o{ user_sessions : "authenticates"
    devices ||--o{ device_key_records : "publishes prekeys"
    user_profiles ||--|| privacy_settings : "configures"
    user_profiles ||--o{ contacts : "saves"
    user_profiles ||--o{ contact_requests : "sends/receives"
    user_profiles ||--o{ blocked_users : "blocks"
    user_profiles ||--o{ reports : "submits"
    conversations ||--o{ conversation_members : "contains"
    conversations ||--o| groups : "extends when type=group"
    groups ||--o{ group_memberships : "has roles"
    groups ||--o{ group_invitations : "issues"
    conversations ||--o{ messages : "orders by seq_num"
    messages ||--o{ message_receipts : "tracks delivery/seen"
    messages ||--o{ reactions : "aggregates"
    messages ||--o{ attachments : "references encrypted blobs"
    conversations ||--o{ audio_calls : "hosts"
    audio_calls ||--o{ call_participants : "tracks"
    user_profiles ||--o{ status_updates : "publishes"
    user_profiles ||--o{ notifications : "receives"
```

---

## 3. Complete Table Specifications (All 24 Core Entities)

> **Access Model Baseline:** The frontend web client uses **Django REST/WS APIs** for all application data (never querying `public.*` tables directly via Supabase PostgREST, except Auth & signed Storage URL transfers). Therefore, RLS on application tables defaults to **`DENY ALL` for `anon`/`authenticated`** (or strictly self-scoped where required), ensuring zero PostgREST bypass of Django's privacy serializers (especially group member list privacy!). Backend database role executes privileged queries through strict Django service/serializer allowlists.

### 3.1 `private_identity_mappings`
- **Purpose:** Isolates `auth.users.id` (Supabase Auth UUID holding phone number) from public/messaging `internal_user_id` and enables duplicate-phone/ban enforcement without reading `auth.users` during hot paths.
- **Columns:**
  - `id` (`UUID`, PK, default `gen_random_uuid()`)
  - `auth_user_id` (`UUID`, `NOT NULL`, `UNIQUE` — references `auth.users(id)` conceptually / `ON DELETE CASCADE`)
  - `internal_user_id` (`UUID`, `NOT NULL`, `UNIQUE`)
  - `phone_hmac` (`BYTEA`, `NOT NULL`, `UNIQUE` — `HMAC-SHA256(pepper, e164_phone)`)
  - `account_status` (`SMALLINT`, `NOT NULL`, default `1`: active, suspended, pending_delete)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`, default `now()`)
- **Constraints & Indexes:** `UNIQUE(auth_user_id)`, `UNIQUE(internal_user_id)`, `UNIQUE(phone_hmac)`.
- **RLS Policy:** `ENABLE ROW LEVEL SECURITY` with **zero permissive policies** for `anon` or `authenticated` (`DENY ALL` to PostgREST clients).
- **Sensitive Fields:** `auth_user_id`, `phone_hmac` (backend-only).
- **Access Permissions:** Backend service role only; NEVER joined in group, contact, or message serializers.
- **Retention:** Deleted immediately (or rotated to anonymized tombstone hash for abuse prevention if banned, per legal retention policy) upon account deletion.

### 3.2 `user_profiles`
- **Purpose:** Stores non-PII, non-unique user messaging profile. Zero phone, email, or `@handle` columns.
- **Columns:**
  - `id` (`UUID`, PK — equals `private_identity_mappings.internal_user_id`)
  - `display_name` (`VARCHAR(64)`, `NOT NULL` — non-unique, indexed for search)
  - `display_name_normalized` (`VARCHAR(64)`, `NOT NULL` — lowercased/NFKC normalized)
  - `bio` (`VARCHAR(160)`, `NOT NULL`, default `''`)
  - `avatar_storage_path` (`TEXT`, `NULL`)
  - `discovery_code_hash` (`BYTEA`, `NULL`, `UNIQUE` — SHA-256 of personal revocable invite token)
  - `is_active` (`BOOLEAN`, `NOT NULL`, default `true`)
  - `updated_at` (`TIMESTAMPTZ`, `NOT NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints:** `CHECK (char_length(trim(display_name)) BETWEEN 1 AND 64)`.
- **Indexes:** Trigram GIN index (`pg_trgm`) on `display_name_normalized` for fast prefix/substring discovery; `btree (id) WHERE is_active = true`.
- **RLS Policy:** `ENABLE RLS`; deny direct PostgREST access (or allow read only through Django privacy filter).
- **Sensitive Fields:** `avatar_storage_path` (controlled by `privacy_settings`), `discovery_code_hash`.
- **Access Permissions:** Read/Write via Django API respecting `privacy_settings` and `blocked_users`.
- **Retention:** Purged upon account deletion.

### 3.3 `privacy_settings`
- **Purpose:** Per-user visibility and anti-abuse preferences.
- **Columns:**
  - `user_id` (`UUID`, PK, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `last_seen_visibility` (`VARCHAR(16)`, `NOT NULL`, default `'contacts'`) — `everyone | contacts | nobody`
  - `avatar_visibility` (`VARCHAR(16)`, `NOT NULL`, default `'contacts'`) — `everyone | contacts | nobody`
  - `bio_visibility` (`VARCHAR(16)`, `NOT NULL`, default `'contacts'`)
  - `read_receipts_enabled` (`BOOLEAN`, `NOT NULL`, default `true`)
  - `allow_search_by_name` (`BOOLEAN`, `NOT NULL`, default `true`)
  - `group_add_permission` (`VARCHAR(24)`, `NOT NULL`, default `'contacts'`) — `contacts | invite_approval_only | nobody`
  - `status_default_audience` (`VARCHAR(16)`, `NOT NULL`, default `'contacts'`)
  - `updated_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `CHECK` enums on visibility fields; PK index on `user_id`.
- **RLS Policy:** Deny direct PostgREST access; Django restricts read/write strictly to owner (`user_id = current_internal_user_id`), while backend evaluation enforces visibility on peer fetches.
- **Sensitive Fields:** Privacy preferences themselves are private to the owner.
- **Retention:** Cascades with `user_profiles`.

### 3.4 `devices`
- **Purpose:** Registers distinct client devices per user for E2EE key separation, multi-device message fan-out, and device verification.
- **Columns:**
  - `id` (`UUID`, PK)
  - `user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `device_name` (`VARCHAR(64)`, `NOT NULL`) — e.g., `"Chrome on Windows"`, `"iPhone 16"`
  - `platform` (`VARCHAR(24)`, `NOT NULL`) — `web | ios | android`
  - `registration_id` (`INTEGER`, `NOT NULL`) — E2EE device registration integer
  - `is_primary` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `is_revoked` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `last_seen_at` (`TIMESTAMPTZ`, `NOT NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `UNIQUE(user_id, registration_id)`, `INDEX (user_id, is_revoked)`.
- **RLS Policy:** Backend-only access.
- **Sensitive Fields:** `device_name`, `last_seen_at` (never leaked to ordinary group members; only owner and E2EE session partners see cryptographic device IDs during pairwise key setup).
- **Retention:** Revoked devices kept 30 days for cryptographic audit/revocation notices, then purged.

### 3.5 `user_sessions`
- **Purpose:** Application-level session ledger enabling instant multi-device listing, selective revocation, and immediate WebSocket disconnection without waiting for JWT expiration.
- **Columns:**
  - `id` (`UUID`, PK)
  - `user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `device_id` (`UUID`, `NOT NULL`, FK $\to$ `devices.id ON DELETE CASCADE`)
  - `supabase_session_id` (`UUID`, `NOT NULL`, `UNIQUE` — matches JWT `session_id` claim)
  - `ip_hash` (`BYTEA`, `NULL` — salted/truncated hash for security audit without raw long-term IP retention)
  - `user_agent_summary` (`VARCHAR(128)`, `NOT NULL`)
  - `revoked_at` (`TIMESTAMPTZ`, `NULL`)
  - `expires_at` (`TIMESTAMPTZ`, `NOT NULL`)
  - `last_active_at` (`TIMESTAMPTZ`, `NOT NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Indexes:** `INDEX (user_id, revoked_at)`, `UNIQUE (supabase_session_id)`.
- **RLS Policy:** Deny all direct client access; owner-only via Django `/api/v1/sessions/`.
- **Sensitive Fields:** `supabase_session_id`, `ip_hash`.
- **Retention:** Expired/revoked rows pruned after 30 days.

### 3.6 `contacts`
- **Purpose:** Bidirectional or directional approved contact graph plus private local nicknames.
- **Columns:**
  - `id` (`UUID`, PK)
  - `owner_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `contact_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `local_nickname` (`VARCHAR(64)`, `NULL`) — strictly private to `owner_user_id`
  - `source` (`VARCHAR(24)`, `NOT NULL`) — `request | invite_link | qr_code`
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `UNIQUE(owner_user_id, contact_user_id)`, `CHECK (owner_user_id <> contact_user_id)`, `INDEX (owner_user_id)`.
- **RLS Policy:** Backend-only; strictly readable/writable by `owner_user_id`.
- **Sensitive Fields:** `local_nickname` (never revealed to `contact_user_id`).
- **Retention:** Deleted when contact removed or user account deleted.

### 3.7 `contact_requests`
- **Purpose:** Consent gate preventing unsolicited messages.
- **Columns:**
  - `id` (`UUID`, PK)
  - `requester_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `recipient_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `status` (`VARCHAR(16)`, `NOT NULL`, default `'pending'`) — `pending | accepted | rejected | cancelled`
  - `intro_note` (`VARCHAR(160)`, `NULL`)
  - `responded_at` (`TIMESTAMPTZ`, `NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** Partial unique index `UNIQUE(requester_id, recipient_id) WHERE status = 'pending'`, `INDEX (recipient_id, status, created_at DESC)`.
- **RLS Policy:** Backend-only; visible strictly to `requester_id` or `recipient_id`.
- **Retention:** Rejected/cancelled requests auto-expire after 30 days (enforcing cooldown anti-spam window).

### 3.8 `blocked_users`
- **Purpose:** Bidirectional communication isolation between blocker and blocked user.
- **Columns:**
  - `id` (`UUID`, PK)
  - `blocker_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `blocked_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `UNIQUE(blocker_id, blocked_id)`, `CHECK (blocker_id <> blocked_id)`, `INDEX (blocked_id)`.
- **RLS Policy:** Strictly private to `blocker_id` (blocked user is NOT notified explicitly of block, only prevented from contacting/discovering).
- **Retention:** Kept until unblocked or account deletion.

### 3.9 `reports`
- **Purpose:** Abuse, spam, and harassment reporting queue.
- **Columns:**
  - `id` (`UUID`, PK)
  - `reporter_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE SET NULL`)
  - `reported_user_id` (`UUID`, `NULL`, FK $\to$ `user_profiles.id ON DELETE SET NULL`)
  - `reported_group_id` (`UUID`, `NULL`)
  - `category` (`VARCHAR(32)`, `NOT NULL`) — `spam | harassment | impersonation | malicious_file | other`
  - `description` (`VARCHAR(500)`, `NOT NULL`)
  - `optional_decrypted_evidence` (`JSONB`, `NULL`) — explicitly user-submitted snapshot when reporting E2EE abuse
  - `status` (`VARCHAR(24)`, `NOT NULL`, default `'open'`) — `open | reviewing | actioned | dismissed`
  - `moderation_action` (`VARCHAR(32)`, `NULL`) — `none | warning | temp_suspend | permanent_ban`
  - `reviewed_at` (`TIMESTAMPTZ`, `NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Indexes:** `INDEX (status, created_at DESC)`, `INDEX (reported_user_id)`.
- **RLS Policy:** Write-only via Django for reporter; read restricted to moderation/admin backend tooling.
- **Retention:** 90–180 days moderation retention; no phone numbers stored.

### 3.10 `conversations`
- **Purpose:** Canonical container for both 1:1 personal threads (`direct`) and group threads (`group`), owning monotonic message sequence generation.
- **Columns:**
  - `id` (`UUID`, PK)
  - `type` (`VARCHAR(16)`, `NOT NULL`) — `direct | group`
  - `direct_pair_hash` (`BYTEA`, `NULL`, `UNIQUE`) — deterministic `SHA-256(min(u1,u2) || max(u1,u2))` ensuring at most one canonical 1:1 thread per user pair
  - `last_seq` (`BIGINT`, `NOT NULL`, default `0`)
  - `disappearing_ttl_seconds` (`INTEGER`, `NULL`) — e.g., `86400`, `604800`, or `NULL`
  - `last_activity_at` (`TIMESTAMPTZ`, `NOT NULL`, default `now()`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `CHECK ((type = 'direct' AND direct_pair_hash IS NOT NULL) OR (type = 'group' AND direct_pair_hash IS NULL))`, `INDEX (last_activity_at DESC)`.
- **RLS Policy:** Backend-only; accessible exclusively to active rows in `conversation_members`.
- **Retention:** Direct chats purged when both users delete/leave; groups purged on owner deletion.

### 3.11 `conversation_members`
- **Purpose:** Per-user thread membership, read/delivery cursors, unread tracking, pinning, archiving, and mute settings.
- **Columns:**
  - `id` (`UUID`, PK)
  - `conversation_id` (`UUID`, `NOT NULL`, FK $\to$ `conversations.id ON DELETE CASCADE`)
  - `user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `last_delivered_seq` (`BIGINT`, `NOT NULL`, default `0`)
  - `last_read_seq` (`BIGINT`, `NOT NULL`, default `0`)
  - `min_visible_seq` (`BIGINT`, `NOT NULL`, default `0`) — supports "clear chat" / post-join visibility floor
  - `is_pinned` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `pinned_at` (`TIMESTAMPTZ`, `NULL`)
  - `is_archived` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `muted_until` (`TIMESTAMPTZ`, `NULL`)
  - `joined_at` (`TIMESTAMPTZ`, `NOT NULL`, default `now()`)
- **Constraints & Indexes:** `UNIQUE(conversation_id, user_id)`, `INDEX (user_id, is_archived, is_pinned, conversation_id)`.
- **RLS Policy:** Backend-only; strictly scoped to `user_id` (and NEVER exposed directly to ordinary group members in roster lists!).

### 3.12 `groups`
- **Purpose:** Group-specific metadata extending `conversations` (`1:1` with `conversations.id`).
- **Columns:**
  - `conversation_id` (`UUID`, PK, FK $\to$ `conversations.id ON DELETE CASCADE`)
  - `name` (`VARCHAR(100)`, `NOT NULL`)
  - `description` (`VARCHAR(300)`, `NOT NULL`, default `''`)
  - `photo_storage_path` (`TEXT`, `NULL`)
  - `who_can_add_members` (`VARCHAR(16)`, `NOT NULL`, default `'admins'`) — `admins | all_members`
  - `who_can_edit_info` (`VARCHAR(16)`, `NOT NULL`, default `'admins'`)
  - `join_approval_required` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `current_key_epoch` (`INTEGER`, `NOT NULL`, default `1`)
  - `is_deleted` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Indexes:** `INDEX (is_deleted) WHERE is_deleted = false`.
- **RLS Policy:** Backend-only.

### 3.13 `group_memberships`
- **Purpose:** Stores group roles (`owner`, `admin`, `member`), ephemeral group-scoped handles, and join/leave state.
- **Columns:**
  - `id` (`UUID`, PK)
  - `group_id` (`UUID`, `NOT NULL`, FK $\to$ `groups.conversation_id ON DELETE CASCADE`)
  - `user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `group_scoped_handle` (`UUID`, `NOT NULL`, `UNIQUE` — opaque handle used in admin actions & cryptographic epoch routing without leaking global IDs)
  - `role` (`VARCHAR(16)`, `NOT NULL`, default `'member'`) — `owner | admin | member`
  - `status` (`VARCHAR(16)`, `NOT NULL`, default `'active'`) — `active | pending_approval | removed | left`
  - `joined_epoch` (`INTEGER`, `NOT NULL`, default `1`)
  - `joined_at` (`TIMESTAMPTZ`, `NOT NULL`)
  - `updated_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `UNIQUE(group_id, user_id)`, `INDEX (group_id, status)`, `INDEX (user_id, status)`.
- **Privacy Enforcement:** Ordinary member roster endpoint queries `user_profiles.display_name` joined through active `group_memberships`, strips **every field except `display_name`**, sorts alphabetically, and emits strictly `{ "members": [{ "display_name": "..." }] }`. `role`, `user_id`, `group_scoped_handle`, and `joined_at` are restricted strictly to admin/owner endpoints!

### 3.14 `group_invitations`
- **Purpose:** Direct group invitations, revocable invite links, QR invite tokens, and join-approval requests.
- **Columns:**
  - `id` (`UUID`, PK)
  - `group_id` (`UUID`, `NOT NULL`, FK $\to$ `groups.conversation_id ON DELETE CASCADE`)
  - `created_by_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `invite_type` (`VARCHAR(16)`, `NOT NULL`) — `link | qr | direct`
  - `token_hash` (`BYTEA`, `NULL`, `UNIQUE`) — SHA-256 hash of secret invite token (plaintext token never stored!)
  - `target_user_id` (`UUID`, `NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `max_uses` (`INTEGER`, `NULL`)
  - `use_count` (`INTEGER`, `NOT NULL`, default `0`)
  - `expires_at` (`TIMESTAMPTZ`, `NULL`)
  - `is_revoked` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Indexes:** `UNIQUE(token_hash) WHERE is_revoked = false`, `INDEX (group_id, is_revoked)`.
- **Retention:** Revoked/expired invitations purged after 30 days.

### 3.15 `messages`
- **Purpose:** Ordered, idempotent, E2EE ciphertext message store.
- **Columns:**
  - `id` (`UUID`, PK)
  - `conversation_id` (`UUID`, `NOT NULL`, FK $\to$ `conversations.id ON DELETE CASCADE`)
  - `seq_num` (`BIGINT`, `NOT NULL`) — strictly monotonic per `conversation_id`
  - `sender_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id`)
  - `sender_device_id` (`UUID`, `NOT NULL`, FK $\to$ `devices.id`)
  - `client_msg_id` (`UUID`, `NOT NULL`) — client-generated idempotency key
  - `msg_type` (`VARCHAR(24)`, `NOT NULL`) — `e2ee_chat | e2ee_media | system_event | call_log`
  - `protocol_version` (`SMALLINT`, `NOT NULL`, default `1`)
  - `key_epoch` (`INTEGER`, `NULL`) — group epoch / sender key version
  - `ciphertext_blob` (`BYTEA`, `NOT NULL`) — opaque E2EE payload (contains encrypted text, reply ID, forward flag, attachment CEKs, edit diffs)
  - `reply_to_seq` (`BIGINT`, `NULL`) — optional non-sensitive sequence pointer if needed for UI jump, or kept strictly inside `ciphertext_blob` (recommended: keep inside `ciphertext_blob` for maximal metadata minimization!)
  - `is_edited` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `edited_at` (`TIMESTAMPTZ`, `NULL`)
  - `deleted_for_everyone_at` (`TIMESTAMPTZ`, `NULL`)
  - `expires_at` (`TIMESTAMPTZ`, `NULL`) — disappearing message purge deadline
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`, default `now()`)
- **Constraints & Indexes:**
  - `UNIQUE (conversation_id, seq_num)` — enforces strict deterministic ordering.
  - `UNIQUE (conversation_id, sender_device_id, client_msg_id)` — **guarantees zero duplicate messages on retry**.
  - `INDEX (conversation_id, seq_num DESC)` — hot path keyset pagination.
  - Partial `INDEX (expires_at) WHERE expires_at IS NOT NULL` — fast disappearing-message batch reaper.
- **Scaling & Partitioning Note:** Plan hash or range partitioning by `created_at` (monthly/quarterly) or `conversation_id` if row volume crosses >20M rows in future paid tiers; on Free/Micro start unpartitioned with strict `expires_at` cleanup and local client caching.
- **Sensitive Fields:** `ciphertext_blob` (encrypted; unreadable by server).
- **Retention:** Indefinite until deleted by user/group or `expires_at` reached (plus per-user `message_user_hides` table for "delete for me" & "starred_messages" join table).

### 3.16 `message_receipts`
- **Purpose:** Tracks per-user/per-device delivery and read states for 1:1 and group messages.
- **Columns:**
  - `id` (`UUID`, PK)
  - `conversation_id` (`UUID`, `NOT NULL`)
  - `message_id` (`UUID`, `NOT NULL`, FK $\to$ `messages.id ON DELETE CASCADE`)
  - `recipient_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `delivered_at` (`TIMESTAMPTZ`, `NULL`)
  - `seen_at` (`TIMESTAMPTZ`, `NULL`)
- **Constraints & Indexes:** `UNIQUE(message_id, recipient_user_id)`, `INDEX (conversation_id, recipient_user_id, seen_at)`.
- **Performance Optimization:** For routine sequential reading, `conversation_members.last_delivered_seq` and `last_read_seq` serve as $O(1)$ watermarks so every individual message doesn't generate $N$ receipt rows in large groups; `message_receipts` is populated selectively for 1:1 audit/per-message status or small groups (`<= 50` members).

### 3.17 `reactions`
- **Purpose:** Emoji reactions per message (idempotent per user + message).
- **Columns:**
  - `id` (`UUID`, PK)
  - `message_id` (`UUID`, `NOT NULL`, FK $\to$ `messages.id ON DELETE CASCADE`)
  - `user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `encrypted_reaction` (`BYTEA`, `NOT NULL`) — E2EE encrypted emoji payload (or HMAC-keyed reaction payload within group epoch)
  - `updated_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `UNIQUE(message_id, user_id)`, `INDEX (message_id)`.
- **Privacy Note:** For groups, reaction senders must NOT leak global IDs via public group member lists; client renders reaction aggregates or authorized display names only.

### 3.18 `attachments`
- **Purpose:** Metadata for encrypted media/files stored in private Supabase Storage buckets.
- **Columns:**
  - `id` (`UUID`, PK)
  - `message_id` (`UUID`, `NULL`, FK $\to$ `messages.id ON DELETE SET NULL`)
  - `uploader_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id`)
  - `conversation_id` (`UUID`, `NOT NULL`, FK $\to$ `conversations.id ON DELETE CASCADE`)
  - `bucket_name` (`VARCHAR(64)`, `NOT NULL`, default `'encrypted-media'`)
  - `storage_object_path` (`TEXT`, `NOT NULL`, `UNIQUE`) — opaque `{conversation_id}/{uuid}.enc`
  - `media_category` (`VARCHAR(24)`, `NOT NULL`) — `image | video_attachment | pdf | document | audio | voice`
  - `declared_mime_type` (`VARCHAR(128)`, `NOT NULL`)
  - `ciphertext_size_bytes` (`BIGINT`, `NOT NULL`)
  - `ciphertext_sha256` (`BYTEA`, `NOT NULL`)
  - `is_committed` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `expires_at` (`TIMESTAMPTZ`, `NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `CHECK (ciphertext_size_bytes > 0 AND ciphertext_size_bytes <= 52428800)` (enforcing Supabase Free 50 MB hard ceiling; app default 25 MB), `INDEX (conversation_id, created_at DESC)`, `INDEX (is_committed, created_at)` for orphan sweep.
- **Storage RLS (`storage.objects`):** Bucket is **private** (`public = false`); direct object listing disabled; uploads/downloads strictly via short-lived server-minted Signed URLs after conversation membership verification.

### 3.19 `encryption_keys`
- **Purpose:** Long-term per-device public Identity Keys, Signed PreKeys, and group E2EE epoch distribution headers.
- **Columns:**
  - `id` (`UUID`, PK)
  - `user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `device_id` (`UUID`, `NOT NULL`, FK $\to$ `devices.id ON DELETE CASCADE`)
  - `key_type` (`VARCHAR(32)`, `NOT NULL`) — `identity_key | signed_prekey | mls_key_package | encrypted_key_backup`
  - `key_id` (`INTEGER`, `NOT NULL`)
  - `public_key_blob` (`BYTEA`, `NOT NULL`) — public key material (or client-encrypted backup ciphertext if `encrypted_key_backup`)
  - `signature_blob` (`BYTEA`, `NULL`)
  - `is_active` (`BOOLEAN`, `NOT NULL`, default `true`)
  - `rotated_at` (`TIMESTAMPTZ`, `NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `UNIQUE(device_id, key_type, key_id)`, `INDEX (user_id, key_type, is_active)`.
- **Security Guarantee:** Private keys are **NEVER** stored in plaintext on the server; only public keys or user-passphrase-encrypted backup blobs exist here.

### 3.20 `device_key_records`
- **Purpose:** Consumable One-Time PreKeys (OTPKs) / single-use MLS KeyPackages per device for asynchronous X3DH/handshake initiation.
- **Columns:**
  - `id` (`UUID`, PK)
  - `device_id` (`UUID`, `NOT NULL`, FK $\to$ `devices.id ON DELETE CASCADE`)
  - `prekey_id` (`INTEGER`, `NOT NULL`)
  - `public_prekey_blob` (`BYTEA`, `NOT NULL`)
  - `is_consumed` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `consumed_at` (`TIMESTAMPTZ`, `NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Constraints & Indexes:** `UNIQUE(device_id, prekey_id)`, `INDEX (device_id, is_consumed, created_at) WHERE is_consumed = false`.
- **Concurrency Safety:** Consumed atomically via `UPDATE ... WHERE id = (SELECT id ... FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING ...` so two concurrent initiators never receive the same one-time prekey.

### 3.21 `audio_calls`
- **Purpose:** Authoritative call lifecycle state machine, LiveKit room mapping, and call history.
- **Columns:**
  - `id` (`UUID`, PK)
  - `conversation_id` (`UUID`, `NOT NULL`, FK $\to$ `conversations.id ON DELETE CASCADE`)
  - `call_scope` (`VARCHAR(16)`, `NOT NULL`) — `individual | group`
  - `media_mode` (`VARCHAR(16)`, `NOT NULL`, default `'audio_only'`) — `CHECK (media_mode = 'audio_only')` (**database-level constraint preventing video calls!**)
  - `livekit_room_name` (`VARCHAR(128)`, `NOT NULL`, `UNIQUE`) — opaque random UUID room name
  - `initiator_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id`)
  - `e2ee_enabled` (`BOOLEAN`, `NOT NULL`, default `true`)
  - `status` (`VARCHAR(24)`, `NOT NULL`) — `ringing | active | ended | missed | rejected | failed`
  - `started_at` (`TIMESTAMPTZ`, `NULL`)
  - `ended_at` (`TIMESTAMPTZ`, `NULL`)
  - `end_reason` (`VARCHAR(32)`, `NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Indexes:** `INDEX (conversation_id, created_at DESC)`, `INDEX (status) WHERE status IN ('ringing', 'active')`.

### 3.22 `call_participants`
- **Purpose:** Per-participant call state (ringing, joined, declined, missed, left) and call history queries.
- **Columns:**
  - `id` (`UUID`, PK)
  - `call_id` (`UUID`, `NOT NULL`, FK $\to$ `audio_calls.id ON DELETE CASCADE`)
  - `user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `device_id` (`UUID`, `NULL`, FK $\to$ `devices.id ON DELETE SET NULL`)
  - `call_participant_token` (`UUID`, `NOT NULL`, `UNIQUE` — ephemeral per-call LiveKit participant `identity`, preventing internal user ID or phone leakage inside LiveKit room metadata)
  - `state` (`VARCHAR(24)`, `NOT NULL`) — `invited | ringing | joined | declined | missed | left`
  - `joined_at` (`TIMESTAMPTZ`, `NULL`)
  - `left_at` (`TIMESTAMPTZ`, `NULL`)
- **Constraints & Indexes:** `UNIQUE(call_id, user_id)`, `INDEX (user_id, call_id)`.

### 3.23 `status_updates` (plus `status_viewers` companion)
- **Purpose:** Ephemeral 24-hour text or encrypted image status stories with strict audience ACLs.
- **Columns (`status_updates`):**
  - `id` (`UUID`, PK)
  - `author_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `status_type` (`VARCHAR(16)`, `NOT NULL`) — `text | image`
  - `encrypted_payload` (`BYTEA`, `NOT NULL`) — encrypted text/style/media CEK
  - `attachment_id` (`UUID`, `NULL`, FK $\to$ `attachments.id ON DELETE SET NULL`)
  - `audience_mode` (`VARCHAR(24)`, `NOT NULL`) — `all_contacts | except_list | only_list`
  - `allowed_audience_ids` (`UUID[]`, `NOT NULL`, default `'{}'`)
  - `excluded_audience_ids` (`UUID[]`, `NOT NULL`, default `'{}'`)
  - `expires_at` (`TIMESTAMPTZ`, `NOT NULL`) — default `now() + interval '24 hours'`
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Companion (`status_viewers`):** `(status_id, viewer_user_id, viewed_at)` with `UNIQUE(status_id, viewer_user_id)`.
- **Indexes:** `INDEX (author_user_id, expires_at DESC)`, `INDEX (expires_at)`.
- **Retention:** Automated background sweep deletes expired statuses + triggers storage blob deletion after 24h expiry.

### 3.24 `notifications` (plus `push_subscriptions` companion)
- **Purpose:** Notification delivery ledger, unread alert tracking, and Web Push VAPID endpoints.
- **Columns (`notifications`):**
  - `id` (`UUID`, PK)
  - `recipient_user_id` (`UUID`, `NOT NULL`, FK $\to$ `user_profiles.id ON DELETE CASCADE`)
  - `notification_type` (`VARCHAR(32)`, `NOT NULL`) — `new_message | group_message | incoming_call | missed_call | contact_request | group_invite`
  - `conversation_id` (`UUID`, `NULL`)
  - `reference_id` (`UUID`, `NULL`)
  - `is_read` (`BOOLEAN`, `NOT NULL`, default `false`)
  - `dispatched_push_at` (`TIMESTAMPTZ`, `NULL`)
  - `created_at` (`TIMESTAMPTZ`, `NOT NULL`)
- **Companion (`push_subscriptions`):** `id`, `user_id`, `device_id`, `endpoint` (encrypted or hashed unique), `p256dh_key`, `auth_secret`, `is_active`, `created_at`.
- **Privacy Guarantee:** Zero plaintext message content and zero phone numbers stored in `notifications`.
- **Retention:** Read/dispatched rows purged after 30 days.

---

## 4. Supplementary Operational Tables (Recommended Companion Tables)

In addition to the 24 core tables above, implementation should include:
- **`starred_messages`:** `(user_id, message_id, starred_at)` so users can star/unstar messages privately per account.
- **`message_user_hides`:** `(user_id, message_id, hidden_at)` for "Delete for me" without altering other participants' views.
- **`conversation_seq_locks` / atomic update on `conversations.last_seq`:** Avoids table bloat by performing `UPDATE conversations SET last_seq = last_seq + 1, last_activity_at = now() WHERE id = %s RETURNING last_seq` inside the message insert transaction.

---

## 5. Free-Tier Capacity & Storage Hygiene (Supabase 500 MB DB Limit)

- Binary payloads (`ciphertext_blob`, `public_key_blob`) use `BYTEA` instead of bloated Base64 `TEXT` (~33% storage savings).
- Ephemeral typing indicators and presence NEVER touch PostgreSQL (kept strictly in Upstash Redis TTL keys).
- Disappearing messages, expired status updates, expired sessions, and old notifications have indexed `expires_at` reaper jobs to keep PostgreSQL footprint compact within Supabase Free's 500 MB ceiling during early phases.
