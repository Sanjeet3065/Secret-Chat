# Real-Time Messaging Architecture

**Document ID:** `RT-MSG-001`  
**Stack:** Django Channels `4.3.2` + `channels_redis 4.3.0` + ASGI (`uvicorn 0.55.0` / `daphne 4.2.3`) + Upstash Redis (`rediss://`) + Supabase PostgreSQL  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`

---

## 1. Transport Architecture & Channel Layer Design

### 1.1 Single Multiplexed Persistent WebSocket
Each authenticated client device maintains a single multiplexed persistent WebSocket connection:
- **Endpoint:** `wss://<render-api-domain>/ws/v1/connect/`
- **Why single socket per device:** Eliminates duplicate TLS/TCP handshakes, stays within browser per-origin socket limits, prevents mobile battery drain, and minimizes Upstash Redis channel subscriptions.
- **No REST Per Message:** Real-time message sends, acknowledgements, delivery/read receipts, typing indicators, presence pings, live group roster updates, and audio call signaling all flow over this persistent WebSocket. REST is reserved exclusively for initial history fetch, cursor pagination backfill, account/contact CRUD, media presigning, and LiveKit token generation.

### 1.2 Production Channel Layer (`channels_redis` + Upstash Redis)
- **Mandatory Rule:** NEVER use `InMemoryChannelLayer` in production or staging—it breaks across multiple ASGI worker processes/instances and drops state on restart.
- **Selected Backend:** `channels_redis.core.RedisChannelLayer` over TLS (`rediss://default:<password>@<host>.upstash.io:<port>`).
- **Why `RedisChannelLayer` over `RedisPubSubChannelLayer` on Upstash:** Upstash is a serverless Redis provider whose proxy infrastructure can reap long-idle persistent `SUBSCRIBE` TCP sockets, whereas `RedisChannelLayer` uses standard Redis list/hash/sorted-set commands and Lua scripts (`EVAL`—verified supported on Upstash) with deterministic consumer pooling.
- **Channel Topology:**
  - `user_<internal_user_id>`: Receives personal notifications, new conversation events, and cross-device sync updates across all active devices of the user.
  - `device_<device_id>`: Receives targeted E2EE prekey/session-handshake envelopes and instant `session.revoked` force-disconnect commands.
  - `conv_<conversation_id>`: Receives real-time `msg.new`, `receipt.update`, `typing.state`, and `group.roster.sync` updates for active joined members (with strict membership/block authorization verified on join and mutation).
  - **WebSocket Roster & Group Event Privacy:** `group.roster.sync` emits **strictly** `{ "event": "group.roster.sync", "group_id": "...", "members": [{ "display_name": "..." }] }` sorted alphabetically. Group `msg.new` events use ephemeral group-scoped cryptographic sender tokens rather than exposing global `internal_user_id` or phone numbers.

---

## 2. WebSocket Connection Lifecycle & Heartbeats

1. **Connect & First-Frame Auth:**
   - Client connects to `wss://<backend>/ws/v1/connect/` with no JWT in URL query strings (prevents token leakage into proxy/Render logs).
   - Server sets a 5-second auth deadline. Client sends `auth.hello { access_token, device_id, protocol_version }`.
   - Server validates JWT signature against cached Supabase JWKS (`ES256`/`RS256`), verifies session is not revoked in Redis, resolves `internal_user_id`, verifies `device_id` ownership, registers channels, and responds with `auth.ready { server_time, active_sync_cursors }`.
2. **In-Band Token Refresh:**
   - Before JWT expiry, client obtains refreshed access token via `@supabase/supabase-js` and sends `auth.refresh { access_token }` over the live WebSocket without disconnecting.
3. **Application-Level Heartbeat:**
   - Client sends lightweight `ping` every **25 seconds** (or server triggers WebSocket ping frames every 20–30s) to survive NAT/carrier/Render proxy idle windows and detect zombie half-open TCP sockets promptly (`pong` timeout = 10s).
4. **Automatic Reconnection with Exponential Backoff + Full Jitter:**
   - On disconnect (`1006` / network drop), client runs exponential backoff with full jitter: `delay = random(0, min(30000ms, 500ms * 2^attempt))`, resetting immediately upon browser `online` event or foreground resume.
   - Server close codes `4401` (invalid auth) or `4403` (session revoked) halt automatic retry and prompt re-authentication/logout cleanly.

---

## 3. Idempotent Persistence, Ordering & Zero Acknowledged-Message Loss

### 3.1 Commit-Before-Acknowledge Protocol
A message is **NEVER** acknowledged as `sent` on optimistic memory receipt alone. The backend guarantees:

1. Client generates deterministic/unique `client_msg_id` (`UUIDv7` or `UUIDv4`), encrypts payload client-side, persists to local IndexedDB/SQLite outbox (`status = 'queued'`), and sends `msg.send`:
   ```json
   {
     "type": "msg.send",
     "client_msg_id": "0193f...",
     "conversation_id": "9a1c...",
     "msg_type": "e2ee_chat",
     "key_epoch": 3,
     "ciphertext_b64": "..."
   }
   ```
2. Django Channels consumer (`AsyncJsonWebsocketConsumer`) runs:
   - **Rate-limit check** in Upstash Redis (token bucket per user/device).
   - **Membership & block check** (cached short-TTL in Redis with invalidation on membership/block change, verified authoritatively before DB write).
   - **PostgreSQL Atomic Transaction:**
     - Idempotency check on `(conversation_id, sender_device_id, client_msg_id)`. If already committed, immediately fetch existing `{ server_msg_id, seq_num, created_at }` and return `msg.ack` without duplicating or advancing `seq_num`!
     - Otherwise: execute `UPDATE conversations SET last_seq = last_seq + 1, last_activity_at = now() WHERE id = %s RETURNING last_seq`.
     - Insert row into `messages` with `seq_num = last_seq`.
     - **Transaction Commits.**
3. **Post-Commit Fan-out & ACK:**
   - Only AFTER `COMMIT` succeeds:
     - Send `msg.ack { client_msg_id, server_msg_id, seq_num, server_ts, status: "sent" }` to sender's `device_<id>` (and `msg.sync` to sender's other active devices!).
     - Publish `msg.new` via `channels_redis` to `conv_<conversation_id>`.
     - For offline recipients (no active device socket in Redis presence set), trigger async Web Push VAPID notification dispatch (respecting mute settings, zero plaintext!).

### 3.2 Handling Concurrent Messages, Reconnects & Duplicates
- **Canonical Ordering:** Total order per conversation is strictly defined by server-assigned `seq_num` (`BIGINT`), eliminating client clock-skew bugs.
- **Client Out-of-Order / Gap Detection:** If a client holds `local_last_seq = 41` and receives `msg.new` with `seq_num = 43`, it detects `43 > 41 + 1`, buffers `43` temporarily or immediately pulls missing `seq_num = 42` via `GET /api/v1/conversations/{id}/messages/?after_seq=41&limit=100` before rendering sequentially!
- **Duplicate Prevention:** Backend `UNIQUE (conversation_id, sender_device_id, client_msg_id)` plus client-side primary key deduplication on `(conversation_id, seq_num)` / `client_msg_id` ensure retries never produce double bubbles.

### 3.3 WebSocket Anti-Harassment & Abuse Boundary
- Every inbound `msg.send`, `typing.start`, and `call.invite` frame executes:
  1. Upstash sliding-window burst throttling (`<= 30 messages / 10s`, `<= 1 typing / 3s`, `<= 5 call invites / min`) before any DB write.
  2. Bidirectional `blocked_users` and `account_status == active` verification (cached short-TTL in Redis with instant invalidation on block/suspend).
  3. 1:1 contact-consent check (`contacts` relationship required before unsolicited messaging).
- Blocked/suspended users' events are rejected silently or closed (`4403`), and Web Push dispatch checks block/mute status prior to emitting alerts.

---

## 4. Receipts, Typing Indicators, Edits, Deletes & Sync

### 4.1 Sent / Delivered / Seen Lifecycle
- **`sent`:** Emitted by server upon PostgreSQL commit.
- **`delivered`:** Emitted by recipient device upon receiving `msg.new` or completing cursor sync; batched (`receipt.delivered { conversation_id, up_to_seq }`) to avoid storming the DB when syncing 200 offline messages at once!
- **`seen`:** Emitted when user focuses/views messages in active conversation; updates `conversation_members.last_read_seq` monotonically (`GREATEST(last_read_seq, new_seq)`). Suppressed for 1:1 peer broadcast when either user disables `privacy_settings.read_receipts_enabled` (except in groups where group read privacy policy applies cleanly).

### 4.2 Typing Indicators (Zero DB Footprint)
- Client throttles typing keystrokes (`<= 1 event per 3 seconds`).
- Consumer writes ephemeral key `typing:<conversation_id>:<user_id>` in Upstash Redis with `TTL 5s` and broadcasts `typing.start` over `channels_redis`.
- **Upstash Quota Protection:** Debounce typing events strictly and skip broadcasting if recipient is offline or conversation has >50 active members (reducing Redis command churn!).

### 4.3 Replies, Forwards, Edits, Reactions & Disappearing Messages
- **Replies & Forwards:** Reply target reference (`reply_to_client_msg_id` / `reply_to_seq`) and quote snippet reside inside the E2EE ciphertext envelope; forwarded messages receive a new `client_msg_id`, fresh encryption under target conversation's E2EE key, and optional `"forwarded"` metadata flag inside ciphertext.
- **Edits & Deletes:**
  - `msg.edit` updates `ciphertext_blob` (only if `sender_user_id == requester`, within configurable edit window e.g. 15–60 min) and sets `is_edited = true, edited_at = now()`, broadcasting `msg.updated`.
  - `msg.delete_for_everyone` verifies sender (or group admin moderation delete) and replaces `ciphertext_blob` with an empty tombstone (`deleted_for_everyone_at = now()`), broadcasting `msg.deleted`.
  - `msg.delete_for_me` records `(user_id, message_id)` in `message_user_hides` for multi-device sync without altering other members' copies.
- **Disappearing Messages:** Conversation setting `disappearing_ttl_seconds` sets `messages.expires_at = created_at + ttl`; clients auto-purge locally and backend periodic reaper purges expired rows + storage blobs.

### 4.4 Offline & Multi-Device Synchronization
- **Bootstrap Sync (`GET /api/v1/sync/bootstrap/`):** Returns active conversations ordered by `last_activity_at DESC` along with `last_seq`, `last_read_seq`, `unread_count = GREATEST(0, last_seq - last_read_seq)`, pin/archive/mute flags, and delta notifications.
- **Cursor History Pagination (`GET /api/v1/conversations/{id}/messages/?before_seq=500&limit=50`):** Uses `WHERE conversation_id = $1 AND seq_num < $2 ORDER BY seq_num DESC LIMIT 50` hitting `(conversation_id, seq_num DESC)` index directly in sub-millisecond DB execution time.
- **Reconnect Catch-Up (`?after_seq={last_synced_seq}&limit=100`):** Fetches strictly missing sequence numbers deterministically across all user devices.
