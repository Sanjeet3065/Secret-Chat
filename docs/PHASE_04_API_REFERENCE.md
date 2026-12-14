# PHASE 04 — REST & WebSocket API Reference

**Phase:** `PHASE 04 — Backend, Database & API Integration`  
**Document ID:** `PHASE-04-API-REF`  
**Base Prefix:** `/api/v1/` (`Accept: application/json`, `Authorization: Bearer <supabase_access_jwt>`)

---

## 1. Consistent Error Envelope

All non-2xx responses flow through `sanitized_exception_handler` (zero stack traces, SQL strings, phone numbers, or JWTs returned):

```json
{
  "error": {
    "code": "validation_error",
    "message": "Validation failed.",
    "details": {
      "display_name": ["Display names do not use @handles."]
    }
  }
}
```

---

## 2. REST Endpoints Implemented

### `GET /api/v1/health/` (Unauthenticated Operational Probe)
Returns service readiness without exposing environment variables, hosts, or secrets.
- **200 OK:**
  ```json
  {
    "status": "ok",
    "service": "privacy-messaging-backend",
    "version": "1",
    "checks": {
      "database": "ok",
      "redis": "ok"
    }
  }
  ```
- **503 Service Unavailable:** Returned if PostgreSQL connectivity probe fails (`status: "degraded"`).

### `GET /api/v1/me/` (Authenticated Self Profile)
Idempotently bootstraps and returns only allowlisted profile fields (`display_name`, `account_status`, `created_at`, `updated_at` — omits internal DB `id`, `auth_user_id`, `phone`, and `phone_hmac`).
- **200 OK:**
  ```json
  {
    "display_name": "Priya Nair",
    "account_status": "active",
    "created_at": "2026-12-11T14:00:00Z",
    "updated_at": "2026-12-11T14:00:00Z"
  }
  ```

### `PATCH /api/v1/me/` (Update Authenticated Display Name)
- **Request:** `{ "display_name": "Aarav Sharma" }` (1–64 chars trimmed; rejects `@handles`, phone-like digits, extra keys).
- **200 OK:** Updated self-profile object; emits non-PII `AuditEvent` (`profile.updated`).
- **403 Forbidden:** If `account_status != "active"`.

### `GET /api/v1/me/status/` (Account Operational Status)
- **200 OK:**
  ```json
  {
    "account_status": "active",
    "profile_initialized": true,
    "privacy_configured": true,
    "updated_at": "2026-12-11T14:00:00Z"
  }
  ```

### `GET /api/v1/me/privacy/` & `PATCH /api/v1/me/privacy/` (Owner Privacy Controls)
Only the verified owner (`auth_user_id = jwt.sub`) can read or update. Privacy-first defaults apply on creation.
- **200 OK:**
  ```json
  {
    "group_add_permission": "invite_approval_only",
    "last_seen_visibility": "nobody",
    "read_receipts_enabled": false,
    "contact_discovery_enabled": false,
    "notification_content_visibility": "hidden",
    "updated_at": "2026-12-11T14:00:00Z"
  }
  ```
- **PATCH Validation:** Rejects unsupported enum choices or unexpected payload fields (`400 Bad Request`).

### `GET /api/v1/me/devices/` (Paginated Device Metadata)
- **200 OK:** Paginated (`page_size=25`, max `50`) device metadata strictly excluding `auth_user_id` and browser fingerprint PII:
  ```json
  {
    "count": 1,
    "next": null,
    "previous": null,
    "results": [
      {
        "id": "c72d2f45-...",
        "device_label": "Web Browser",
        "platform": "web",
        "created_at": "2026-12-11T14:00:00Z",
        "last_active_at": "2026-12-11T14:02:00Z",
        "revoked_at": null
      }
    ]
  }
  ```

### `GET /api/v1/me/sessions/` (Paginated Safe Session Ledger)
- **200 OK:** Lists non-secret session timestamps and `is_current` comparison (omitting `session_reference` SHA-256 hash, access tokens, and refresh tokens):
  ```json
  {
    "count": 1,
    "next": null,
    "previous": null,
    "results": [
      {
        "id": "e104ab99-...",
        "created_at": "2026-12-11T14:00:00Z",
        "last_active_at": "2026-12-11T14:02:00Z",
        "revoked_at": null,
        "is_current": true
      }
    ]
  }
  ```

### `POST /api/v1/ws/ticket/` (Single-Use Short-Lived WebSocket Ticket)
- Rate-limited (`20/min` per user) and Origin-validated. Stores **only `SHA-256(ticket)`** in Redis (`pmp:ws:ticket:<digest>`, TTL `30s`) bound to `{ auth_user_id, session_reference, purpose: "ws_connect" }`.
- **201 Created:** `{ "ticket": "<random_url_safe_token>", "expires_in": 30, "purpose": "ws_connect" }`
- **503 Service Unavailable:** If Upstash Redis is unconfigured or unreachable (fail-closed).

---

## 3. Authenticated WebSocket Foundation (`wss:///ws/v1/connect/`)

1. **Query Parameter Rejection:** Connecting with `?token=`, `?access_token=`, `?ticket=`, or `?jwt=` closes immediately with `4400`.
2. **Origin Enforcement:** Missing or non-allowlisted `Origin` closes immediately with `4403`.
3. **First-Frame Single-Use Authentication (5s Deadline):** Client sends `{ "type": "auth.authenticate", "ticket": "<ticket>" }`. Backend consumes `pmp:ws:ticket:<sha256>` atomically via `GETDEL` (blocking replays with `4401`), verifies non-revoked session and `active` account status, enforces max 5 sockets/user (`4429`), registers `user_<auth_user_id>` group on `channels_redis`, and emits `{ "type": "auth.ready", "status": "connected", "protocol_version": 1 }`.
4. **Supported Events in Phase 04:** `{ "type": "ping" }` -> `{ "type": "pong", "ts": "..." }`. Any chat/messaging/typing/receipt frame returns `unsupported_phase_operation` (`Phase 05` boundary).
