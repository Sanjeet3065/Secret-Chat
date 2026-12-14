# Authentication & Account Security Architecture

**Document ID:** `AUTH-SEC-001`  
**Identity Provider:** Supabase Auth (`@supabase/supabase-js 2.120.0`)  
**Backend Verification:** Django (`PyJWT 2.15.1` + JWKS + Session Revocation Registry)  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`

---

## 1. Core Authentication Principles

1. **Supabase Auth Direct Frontend Integration:** The React frontend communicates directly with Supabase Auth via `@supabase/supabase-js` using the public `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` / `anon` key.
2. **Zero Service-Role Exposure:** `SUPABASE_SERVICE_ROLE_KEY` NEVER exists in frontend code, Vite environment variables (`VITE_*`), client bundles, or public source maps. It resides exclusively in Render backend environment secrets.
3. **Independent Backend Validation:** Django NEVER blindly trusts client headers or unverified JWT payloads. Every protected REST API request and WebSocket connection validates the Supabase access JWT cryptographically against Supabase's public JWKS endpoint.
4. **Mandatory Phone OTP Verification at Registration:** Accounts cannot activate messaging capabilities without a verified phone OTP tied to `auth.users`.

---

## 2. Authentication Flows

### 2.1 Registration & Mandatory Phone OTP
1. Client completes anti-bot challenge (CAPTCHA / Turnstile recommended on Auth forms to stop SMS bombing) and calls `supabase.auth.signUp({ phone, password })`.
2. Supabase Auth dispatches a 6-digit OTP via the configured SMS provider (or custom Send SMS Auth Hook) with a 60-second resend cooldown and expiry window (default 1 hour in Supabase; recommended tighter 5–10 min UX window).
3. Client submits OTP via `supabase.auth.verifyOtp({ phone, token, type: 'sms' })`.
4. Upon verified JWT issuance, client calls `POST /api/v1/auth/bootstrap/` (authenticated via Bearer JWT) with `{ display_name, device_name, platform, public_identity_keys }`:
   - Django verifies the JWT (`phone_verified` / `amr` / `auth.users` verification confirmed).
   - Django atomically creates `private_identity_mappings` (computing `phone_hmac` server-side and immediately discarding raw phone string from app memory), `user_profiles`, `privacy_settings`, `devices`, and `user_sessions`.
   - Accounts without an initialized `user_profiles` row cannot enter chat/group/call routes (`403 PROFILE_INCOMPLETE`).

### 2.2 Password Sign-In & Optional OTP Sign-In
- **Password Sign-In:** `supabase.auth.signInWithPassword({ phone, password })` $\to$ client calls `POST /api/v1/sessions/register/` to register/refresh its `device_id` and `user_session`.
- **Optional OTP Login:** `supabase.auth.signInWithOtp({ phone })` $\to$ `verifyOtp({ phone, token, type: 'sms' })` $\to$ device/session registration.

### 2.3 Forgot Password & OTP Recovery
1. Client initiates OTP challenge via `supabase.auth.signInWithOtp({ phone, options: { shouldCreateUser: false } })`.
2. User proves possession of phone via `verifyOtp({ phone, token, type: 'sms' })`.
3. User sets new password via `supabase.auth.updateUser({ password: new_password })`.
4. **Security Best Practice:** Django triggers optional "Revoke all other sessions on password reset" endpoint (`POST /api/v1/sessions/revoke-others/`) and broadcasts a security alert event across devices.

---

## 3. Cryptographic JWT Validation on Django (REST + WebSockets)

### 3.1 Asymmetric JWKS Architecture
Supabase projects default to asymmetric JWT signing (**`ES256`** ECDSA P-256 or **`RS256`**), exposing public keys at:
`https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`

*(Note: Legacy Supabase projects using symmetric `HS256` must migrate to asymmetric signing keys or explicitly enforce `HS256` with `SUPABASE_JWT_SECRET` in Render secrets—never mixing symmetric and asymmetric algorithms without strict algorithm allowlisting to prevent `alg` confusion attacks!)*

### 3.2 Mandatory Verification Checklist (Every Protected Request & WS Handshake)
1. **Signature Validation:** Decode header `kid`, resolve matching key from cached JWKS (`PyJWKClient` backed by in-memory + Upstash Redis 10-minute cache; refresh on unknown `kid` with rate-limited singleflight lock), verify signature strictly using `algorithms=["ES256", "RS256"]` (explicit allowlist; reject `none` and unexpected algorithms).
2. **Issuer (`iss`) Validation:** Exact match against `https://<project-ref>.supabase.co/auth/v1`.
3. **Audience (`aud`) Validation:** Exact match against `"authenticated"`.
4. **Expiration (`exp`) & Not-Before (`nbf`) Validation:** Strict UTC verification with minimal clock-skew leeway (`<= 10 seconds`).
5. **Subject & Session Validation:** Extract `sub` (`auth_user_id`) and `session_id`; check Redis revocation blocklist (`revoked:session:<session_id>`) and map `auth_user_id` $\to$ `internal_user_id` via cached mapping.
6. **Role Claim Enforcement:** Verify `role == "authenticated"`; reject `anon` tokens.

### 3.3 WebSocket Token Transmission Security
- **Avoid Query-String JWTs (`?token=...`):** Query URLs frequently appear in HTTP proxy logs, browser history, and Render edge access logs.
- **Approved Approach (First-Frame Auth):** Client opens `wss://<backend>/ws/v1/connect/` cleanly without credentials in the URL. The server keeps the socket in an `UNAUTHENTICATED` state for max **5 seconds**; client immediately sends `{ "type": "auth.hello", "access_token": "<jwt>", "device_id": "<uuid>" }`. Failure to authenticate within 5s or invalid JWT closes the socket with custom WebSocket close code `4401` (Unauthorized).
- **Token Refresh Over Long-Lived Sockets:** Supabase access tokens expire periodically (default 3600s). Before expiration, the client refreshes its token via Supabase JS SDK and sends `{ "type": "auth.refresh", "access_token": "<new_jwt>" }` on the active WebSocket so the connection stays alive seamlessly without dropping messages!

---

## 4. Multi-Device Sessions, Revocation & Account Deletion

- **Active Session Listing (`GET /api/v1/sessions/`):** Returns active devices (`device_name`, `platform`, `last_active_at`, `is_current`). Never returns raw IPs or phone numbers.
- **Session Revocation (`DELETE /api/v1/sessions/{session_id}/`):**
  1. Marks `user_sessions.revoked_at = now()` in PostgreSQL.
  2. Writes `revoked:session:<supabase_session_id>` into Upstash Redis (TTL = remaining max JWT lifetime, e.g., 1 hour) so REST requests fail immediately (`401 SESSION_REVOKED`) even before JWT expiry!
  3. Sends `session.revoked` control command via `channels_redis` to `device_<device_id>` group, forcing immediate WebSocket close (`4403`).
  4. Optionally invokes Supabase Admin API (`auth.admin.signOut` / session delete via service role on Render) to invalidate refresh tokens as well.
- **Secure Logout:** Revokes current `user_session`, clears memory/local storage auth tokens, unsubscribes Web Push, and clears session-bound cryptographic material according to user device persistence preference.
- **Account Deletion (`DELETE /api/v1/account/`):**
  1. Requires recent re-authentication (`auth_time` / step-up OTP confirmation within 5 minutes).
  2. Atomically purges/anonymizes `user_profiles`, `devices`, `contacts`, `device_key_records`, `push_subscriptions`, removes group memberships (triggering group E2EE epoch rotation for surviving members), deletes user-owned Supabase Storage blobs, and calls Supabase Admin `deleteUser(auth_user_id)` via Render service role.

---

## 5. SMS Provider Economics, Abuse Prevention & Rate Limiting

### 5.1 Real SMS Cost Reality (Do Not Assume Free)
- **Supabase Platform Layer:** Phone OTP primary login is included in Supabase Free/Pro MAU allocations (note: using SMS specifically for *Secondary Multi-Factor Auth [MFA]* requires Supabase's paid Phone MFA add-on starting at $75/month).
- **Third-Party SMS Gateway Costs:** **Phone OTP is NOT free.** Supabase requires connecting a commercial SMS provider:
  - **Built-in Native Providers:** Twilio, Twilio Verify, Vonage, MessageBird (Bird), TextLocal.
  - **Custom Providers (via Supabase Send SMS Auth Hook):** MSG91, AWS SNS, Termii, or regional DLT-compliant gateways.
  - Every OTP SMS incurs pay-as-you-go carrier fees per destination country, plus regional regulatory compliance (e.g., US 10DLC or India DLT template registration).
- **URL & Log Isolation:** Phone numbers MUST NEVER appear in REST URL path segments or query parameters (`/api/v1/...`), preventing accidental capture in Render edge access logs or analytics telemetry.
- **Suspended Hash Blocking:** Re-registration attempts matching a banned/suspended `phone_hmac` in `private_identity_mappings` are rejected cleanly without revealing internal moderation reasons or leaking phone strings.
- **Development Mitigation:** Use **Supabase Test Phone Numbers & Static QA OTPs** inside non-production environments so automated tests and QA never trigger paid SMS traffic.

### 5.2 Multi-Layer OTP & Brute-Force Protection
| Vector | Defense Control |
|---|---|
| **SMS Pumping / Bot Abuse** | Enforce CAPTCHA (Cloudflare Turnstile / hCaptcha supported natively by Supabase Auth) before triggering `signInWithOtp` / `signUp`; configure Supabase global SMS ceiling (default 30/hr, tune carefully) and per-user cooldown (60s). |
| **OTP Brute-Force Guessing** | Restrict max verification attempts per OTP window; lock/expire challenge after repeated failures; progressive exponential backoff on Render auth bootstrap endpoints. |
| **Password Brute-Force** | Supabase Auth built-in rate limits + Upstash Redis IP/account sliding-window rate limits on backend auth endpoints. |
| **Token Replay / Theft** | Short JWT expiry, TLS 1.2+ / WSS strictly enforced, `Authorization` header only (no URL query tokens), and instant Redis session-revocation blocklist. |
