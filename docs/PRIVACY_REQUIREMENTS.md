# Privacy Requirements & Enforcement Architecture

**Document ID:** `PRIV-REQ-001`  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
**Compliance Mandate:** Non-negotiable architectural invariants (UI-only hiding is strictly rejected).

---

## 1. Strict Phone-Number Privacy (8-Layer Isolation Model)

A user's phone number MUST NEVER be visible to any other user across **all 10 application surfaces** (profiles, search, contacts, groups, REST APIs, WebSockets, audio calls, notifications, logs, and storage).

| Layer / Surface | Enforcement Mechanism | Verification Control |
|---|---|---|
| **1. Database & Profiles Level** | Phone resides **exclusively** in Supabase managed `auth.users`. `public.user_profiles`, `contacts`, `groups`, `messages`, `audio_calls`, `call_participants`, `notifications`, and `reports` have **no `phone` column**. `private_identity_mappings` stores only server-peppered `phone_hmac` (`BYTEA`) and denies all `anon`/`authenticated` PostgREST access via RLS (`DENY ALL`). | Schema lint + migration review blocks any column named `phone*`, `mobile*`, or `msisdn*` outside `auth.*`. |
| **2. Authentication Level** | Supabase Auth issues JWTs containing `sub` (`auth_user_id`). Django strips any `phone` JWT claims during request context hydration and passes ONLY `internal_user_id` (`user_profiles.id`) into application services. | Unit tests verify `request.user_context` object exposes zero `phone` attribute. |
| **3. Search, Contacts & Backend Services** | Messaging, Search, Contacts, Group, Call, Media, and Status services operate strictly on `internal_user_id` (`UUID`). Discovery queries `user_profiles.display_name_normalized` ONLY; none of these services possess SQL joins against `auth.users` or `private_identity_mappings.phone_hmac`. | Architecture boundary + automated import/query policy checks. |
| **4. REST API Serializer & URL Level** | Every DRF serializer uses explicit `fields = (...)` allowlists (never `fields = '__all__'`). Phone numbers NEVER appear in HTTP URL paths or query parameters. Self-only `/api/v1/account/me/` returns masked phone (`***-***-1234`) by default unless explicitly confirmed in security settings. Peer endpoints contain zero phone fields. | Automated API contract test asserts no E.164 regex (`\+[1-9]\d{6,14}`) or `phone` JSON key appears in peer/group/search/call responses. |
| **5. WebSocket Event Level** | Outbound ASGI channel payloads carry only `conversation_id`, ephemeral/scoped identifiers, `display_name` (where authorized), `seq_num`, and ciphertext. Phone numbers are structurally absent from all WS message and roster schemas. | Strict schema serializer validation before `send_json()`. |
| **6. Audio Calls & LiveKit Tokens** | `audio_calls`, `call_participants`, `call.incoming` WS events, and LiveKit `AccessToken` (`identity`, `name`, `metadata`) NEVER include phone numbers (`identity` uses opaque call/internal tokens; group calls use ephemeral `call_participant_token`). | Automated call-token & call-event payload inspection test. |
| **7. Storage & Media Level** | Supabase Storage object paths follow `{bucket}/{conversation_id}/{attachment_uuid}.enc` and avatars follow `avatars/{avatar_uuid}.enc`. Never embed phone numbers, names, or `auth_user_id` in filenames or object metadata. Client strips EXIF/metadata before encrypting media. | Path generator helper enforces UUID-only path segments. |
| **8. Notification Level** | Web Push VAPID payloads contain generic copy (`"New message"`, `"New group message"`, `"Incoming audio call"`) with optional `display_name` if user settings allow. Zero phone numbers and zero plaintext message previews. | Push builder schema rejects payloads containing digits >6 chars or raw bodies. |
| **9. Logging & Analytics Level** | Structured logger middleware applies regex scrubbing (`+?[1-9]\d{6,14}`, `Bearer ...`, `otp`, `password`, `ciphertext`) and drops `Authorization` / `Cookie` / `phone` fields before log emission. Phone numbers never enter analytics or error trackers. | Log-sanitizer unit tests against synthetic PII payloads. |

---

## 2. Strict Group Member List Privacy

### 2.1 Non-Negotiable Requirement
The **ordinary group member list** MUST display and transmit **ONLY**:
- **Member display name** (`display_name`).

The ordinary group member list MUST NEVER include:
- Phone number
- Profile photo / avatar URL
- Role badge (`Admin` / `Owner` / `Member`)
- Username or `@handle`
- Email address or contact details
- Internal database ID (`user_id`, `membership_id`, `device_id`)
- Internal user reference
- Join timestamp, online status, or any other identifying metadata

### 2.2 Backend-Enforced Contract Split

```mermaid
flowchart TD
    Req["Client Request / WS Subscription"] --> RoleCheck{"Caller Role & Operation?"}
    RoleCheck -->|"Ordinary Member Roster View"| OrdAPI["GET /api/v1/groups/{id}/members/ & WS group.roster"]
    RoleCheck -->|"Admin/Owner Management Action"| AdminGate{"Verify IsGroupAdminOrOwner?"}
    AdminGate -->|"Denied"| Forbidden["403 Forbidden"]
    AdminGate -->|"Authorized"| AdminAPI["GET /api/v1/groups/{id}/admin/members/"]

    OrdAPI --> OrdPayload["Returns ONLY: { members: [{ display_name }] } (Alphabetical Order)"]
    AdminAPI --> AdminPayload["Returns: { group_scoped_handle, display_name, role, joined_at } (Still ZERO phone/email/global auth ID)"]
```

1. **Ordinary Roster Serializer (`OrdinaryGroupMemberSerializer`):**
   - Queries active members' `display_name` only.
   - **Sort order:** Sorted lexicographically (`ORDER BY display_name ASC`)—not by join date or role—so ordinary members cannot even infer who the creator/admin is from list position!
   - JSON Response Shape:
     ```json
     {
       "members": [
         { "display_name": "Aarav Sharma" },
         { "display_name": "Meera Patel" },
         { "display_name": "Priya Nair" }
       ]
     }
     ```
     *(No `user_id`, no `role`, no `avatar_url`, no `username`, no `email`, no `phone`, no `joined_at`, and no `online` metadata.)*
2. **WebSocket Roster Events (`group.roster.sync`):**
   - On group membership changes, the server emits a **full alphabetically sorted snapshot** `{ "event": "group.roster.sync", "group_id": "...", "members": [{ "display_name": "..." }] }` rather than join-ordered incremental append/remove deltas—ensuring neither internal IDs nor join-order/role inference leaks over WebSockets.
3. **Admin/Owner Management Endpoints (Strictly Gated):**
   - Separate routes under `/api/v1/groups/{id}/admin/...` protected by `IsGroupAdminOrOwner` permission class (`403 Forbidden` for ordinary members).
   - Uses opaque `group_scoped_handle` (UUID unique per group membership) so admins can remove/promote members without exposing global `auth_user_id` or phone numbers.
4. **Group Message & Group Audio Call Privacy Alignment:**
   - **Group Messages:** Group `msg.new` WebSocket events route via `conv_<group_id>` using **group-scoped cryptographic leaf/sender tokens** (never broadcasting global `internal_user_id` to ordinary members!) and carry sender attribution inside the E2EE ciphertext envelope.
   - **Group Audio Calls:** LiveKit room participant tokens use ephemeral per-call `call_participant_token` as `identity` and `display_name` ONLY as `name` (`metadata: ""`), so ordinary participants in a group audio call cannot inspect WebRTC participant objects to harvest internal user IDs, roles, or avatars.

---

## 3. Anti-Harassment, Anti-Spam, Consent & Moderation Architecture

### 3.1 Consent-Based Discovery & Unwanted Contact Request Controls
- **No Global Directory or `@handles`:** Users cannot iterate accounts, query phone numbers, or guess handles.
- **Opt-In Name Search (`GET /api/v1/contacts/search/?q=<name>`):**
  - Requires minimum 3 characters and recipient `privacy_settings.allow_search_by_name = true`.
  - Users can disable name search (`allow_search_by_name = false`) and connect **exclusively** via revocable personal invite links or QR codes (`discovery_code_hash`).
  - Upstash Redis enforces strict sliding-window rate limits (`<= 15 searches/min`, daily ceiling) and max 10–15 results per query with zero deep pagination scraping.
  - Duplicate display names are disambiguated only via non-PII consented context (e.g., `"1 mutual group"`), never phone/email/handle.
- **Contact Request Anti-Spam Controls:**
  - Unsolicited 1:1 messages are blocked by default until a `contact_requests` record is explicitly `accepted`.
  - **Post-Rejection Cooldown:** Rejected or cancelled contact requests enforce a **30-day cooldown** (`contact_requests` retention/cooldown check) before the same requester can re-request the same recipient.
  - **Outbound Caps & Rate Limits:** Max 25 pending outbound requests per user and Upstash daily request rate limits prevent mass unsolicited spamming.
  - **Direct Block & Report From Request:** Recipients can click **Block & Report** straight from an incoming request without accepting or opening a chat.

### 3.2 Unauthorized Group Addition Controls
- **`privacy_settings.group_add_permission` (`contacts | invite_approval_only | nobody`):**
  - `contacts`: Only mutual/accepted contacts (who are not blocked) may add the user directly to a group.
  - `invite_approval_only`: Non-direct add attempts create a pending `group_invitations (invite_type='direct')` requiring the invitee's explicit acceptance before joining `group_memberships (status='active')`.
  - `nobody`: Direct group additions are rejected server-side; the user may join groups solely via explicit invite link/QR acceptance initiated by themselves.
- **Privacy-Safe Rejection Responses:** When an add fails due to `blocked_users` or `group_add_permission = 'nobody'`, the API returns a uniform non-enumerating error (`CANNOT_ADD_USER` / `REQUIRES_DIRECT_INVITE`) so callers cannot probe whether a target blocked them.
- **Admin Group Controls:** Group creators/admins configure `who_can_add_members` (`admins | all_members`), `join_approval_required`, max group capacity, and instant invite-link revocation.

### 3.3 Block, Report & Abuse Moderation Lifecycle
- **Bidirectional Block Isolation:** Creating a `blocked_users` entry immediately:
  1. Drops/suppresses 1:1 messaging, typing indicators, presence/last-seen, status visibility, contact requests, group add rights, and 1:1 audio call ringing.
  2. Invalidates cached Redis permission state so active WebSockets enforce the block within milliseconds without requiring reconnect.
  3. Never notifies the blocked party explicitly ("silent isolation").
- **Abuse Reporting & Moderation:**
  - Users can report accounts, contact requests, messages (optionally attaching a user-selected decrypted evidence snapshot since server storage is E2EE-blind), or groups via `POST /api/v1/reports/`.
  - `reports.status` transitions `open -> reviewing -> actioned | dismissed`.
  - Confirmed repeat/severe abusers have `private_identity_mappings.account_status` set to `suspended`, immediately revoking all active `user_sessions` in Redis, terminating WebSockets (`4403`), and blocking re-registration via the same `phone_hmac` without ever exposing the raw phone number to moderators or peers.

### 3.4 Four-Boundary Anti-Harassment Enforcement Matrix

| Boundary | Enforced Protections |
|---|---|
| **Backend Service Boundary** | Authoritative transaction-level checks on `blocked_users`, `contacts` consent gate, `privacy_settings.group_add_permission`, post-rejection request cooldowns, `account_status`, and admin RBAC (`IsGroupAdminOrOwner`). |
| **REST API Boundary** | Upstash sliding-window rate limits on search, contact requests, group adds, call invites, and reports; non-enumerating error payloads; allowlist serializers; strict `403` on unauthorized group admin endpoints. |
| **WebSocket Boundary** | First-frame JWT + session revocation gate; block & membership re-verification before joining `conv_<id>` or forwarding `msg.send`, `typing.start`, `presence`, or `call.invite`; per-socket burst throttling (`30 msg/10s`, `<= 1 typing/3s`); live socket kill on suspension/session revocation. |
| **Notification Boundary** | Server checks `blocked_users`, `muted_until`, `contacts` consent, and `account_status` **before** persisting `notifications` or dispatching Web Push VAPID payloads—suppressing alerts from blocked/non-consented/suspended senders and omitting plaintext bodies & phone numbers. |
