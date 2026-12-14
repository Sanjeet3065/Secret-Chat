# PHASE 03 — Environment & External Supabase Setup Guide

**Phase:** `PHASE 03 — Authentication & User Profile`  
**Document ID:** `PHASE-03-SETUP`  
**Target Service:** Supabase Auth (Approved Hosting Stack Service #3)

---

## 1. Environment Variables Required

Create a local untracked `.env` file in the workspace root by copying `.env.example` (never commit `.env` to Git; `.gitignore` already excludes `.env`, `.env.*`, and `*.local`):

```dotenv
VITE_SUPABASE_URL=https://<your-project-ref>.supabase.co
VITE_SUPABASE_ANON_KEY=<your-supabase-publishable-or-anon-key>
```

### Strict Rules
- **NEVER** define `SUPABASE_SERVICE_ROLE_KEY`, database passwords, JWT secrets, or SMS provider API keys in `.env` or any `VITE_*` variable (Vite inlines all `VITE_*` values into client JavaScript bundles).
- **Empty / Missing Configuration Behavior:** Leaving `VITE_SUPABASE_URL` or `VITE_SUPABASE_ANON_KEY` unset places the app safely in `config_missing` mode rather than using hardcoded or fake credentials.

---

## 2. Supabase Project & Phone Auth Configuration (Manual Owner Steps)

1. **Create / Select Development Supabase Project** inside the approved co-located region (Owner approval required before creating cloud resources).
2. **Retrieve Public Keys:** In Supabase Dashboard -> `Settings` -> `API`, copy the **Project URL** (`VITE_SUPABASE_URL`) and **anon / publishable key** (`VITE_SUPABASE_ANON_KEY`).
3. **Enable Phone Provider:** In `Authentication` -> `Providers` -> `Phone`:
   - Toggle **Enable Phone provider** ON.
   - Toggle **Confirm phone** / phone confirmation requirement ON so unverified phone numbers cannot obtain confirmed sessions.
   - Keep **Allow anonymous sign-ins** OFF.
4. **Configure SMS Delivery (Required for Real SMS — NOT Free):**
   - Phone OTP SMS is billed by third-party SMS carriers per destination country. Supabase Auth itself does not send free production SMS messages.
   - Supported built-in providers: **Twilio**, **Twilio Verify**, **Vonage**, **MessageBird (Bird)**, **TextLocal**, or a custom **Send SMS Auth Hook** (e.g., AWS SNS, MSG91, Termii).
   - **Recommended for QA / Zero-Cost Development:** Configure **Supabase Test Phone Numbers & Static QA OTPs** inside `Authentication` -> `Providers` -> `Phone` -> *Test Phone Numbers and OTPs* so development and QA testing never incur paid SMS charges or require carrier registration (such as US 10DLC or India DLT) until staging/production approval.
5. **Security & Abuse Controls Recommended in Supabase Dashboard:**
   - Enable **CAPTCHA protection** (Cloudflare Turnstile or hCaptcha) under `Authentication` -> `Attack Protection` before production launch.
   - Review SMS rate limits (default OTP frequency, per-user cooldown `>= 60s`, hourly project SMS ceiling) and geographic allowlists inside your SMS provider console to prevent SMS pumping bills.
   - Verify asymmetric JWT signing keys (**`ES256`** / JWKS enabled) under `Settings` -> `JWT Keys` for Phase 04 Django `PyJWT` JWKS validation.

---

## 3. Running & Verifying Locally

1. Install dependencies (if not already present):
   ```powershell
   npm install
   ```
2. Add real `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` to `.env` (optional — tests and build work without `.env`).
3. Run verification checks:
   ```powershell
   npm run typecheck
   npm run lint
   npm test
   npm run build
   ```
4. Launch development preview:
   ```powershell
   npm run dev
   ```

---

## 4. Handoff Dependencies for Phase 04

Before starting **PHASE 04 — Backend, Database & API Integration**, ensure the following Owner-controlled external prerequisites are ready:
1. Live Supabase project URL + `.well-known/jwks.json` endpoint + server-only `SUPABASE_SERVICE_ROLE_KEY` (kept strictly on Render, never frontend).
2. Supabase PostgreSQL connection strings (direct + Supavisor Transaction/Session pooler) for Django migrations and `DENY ALL` PostgREST RLS verification.
3. Upstash Redis TLS endpoint (`rediss://...`) for Django Channels (`channels_redis`) and sliding-window rate limiting / session revocation checks.
4. Owner approval for `PRIVACY_PHONE_HMAC_PEPPER` generation inside Render environment secrets.
