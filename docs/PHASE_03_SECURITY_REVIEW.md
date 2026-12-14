# PHASE 03 — Security & Privacy Review

**Phase:** `PHASE 03 — Authentication & User Profile`  
**Document ID:** `PHASE-03-SEC-REV`  
**Scope:** Frontend authentication flows, session lifecycle, error sanitization, phone-number isolation, and Phase 03 threat controls

---

## 1. Security Controls Implemented

| Control Area | Implementation Details | Verification Evidence |
|---|---|---|
| **Credential & Key Hygiene** | Only `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` are read in `src/lib/env.ts`. Zero `SUPABASE_SERVICE_ROLE_KEY`, database secrets, or fallback hardcoded keys exist in `src/`, `.env.example`, or docs. `.gitignore` excludes `.env`, `.env.*`, and `*.local`. | `src/lib/env.ts`, `.env.example`, `.gitignore` |
| **No Custom Password / Token Storage** | Passwords are never saved to `localStorage`, `sessionStorage`, or custom frontend stores. `AuthProvider` delegates access/refresh token persistence strictly to `@supabase/supabase-js` and checks `getSession()` + `onAuthStateChange()`. | `src/lib/supabase.ts`, `src/context/AuthContext.tsx` |
| **Mandatory Phone Verification Gate** | `applySession()` and `signInWithPassword()` explicitly check `Boolean(user.phone_confirmed_at)`. Unconfirmed phone accounts cannot enter `authenticated` workspace routes. | `src/context/AuthContext.tsx` |
| **No Silent Signup via OTP Login / Recovery** | Both `requestOtpLogin()` and `requestPasswordRecovery()` pass `options: { channel: 'sms', shouldCreateUser: false }` so unregistered phones cannot skip password creation and terms acceptance. | `src/context/AuthContext.tsx`, verified in `src/test/auth.test.tsx` |
| **Strict Recovery Session Isolation** | Verified recovery OTP places the app into `status = 'recovery_pending'` (`RecoveryOnlyRoute`), blocking access to `/chats`, `/profile`, `/account`, etc., until `client.updateUser({ password })` succeeds or the user signs out. | `src/modules/auth/components/RouteGuards.tsx`, verified in `src/test/auth.test.tsx` |
| **Duplicate Submission & Resend Abuse Prevention** | Every form guards concurrent submissions with `isSubmitting` / `isVerifying` checks and disabled loading buttons. `AuthContext` enforces a 60-second in-memory OTP resend cooldown (`OTP_RESEND_COOLDOWN_MS = 60_000`) backed by live countdown UI on `OtpVerificationPage`. | `SignInPage.tsx`, `CreateAccountPage.tsx`, `OtpLoginPage.tsx`, `ForgotPasswordPage.tsx`, `OtpVerificationPage.tsx`, `ResetPasswordPage.tsx` |
| **Safe Error Translation** | `mapAuthErrorMessage()` translates Supabase error codes/messages into non-sensitive user prompts, neutralizing raw internal stack details, tokens, phone numbers, rate-limit diagnostics, and signup user-existence leaks (`user_already_exists` returns generic guidance). | `src/modules/auth/utils/errors.ts` |
| **Zero Secret / PII Console Logging** | Auth flows avoid `console.log`/`console.warn`/`console.error` of phone numbers, passwords, OTPs, or session tokens. Tested automatically with `vi.spyOn(console, ...)` assertions across auth flows and verified via clean Chrome DevTools console inspection. | `src/test/auth.test.tsx` |

---

## 2. Critical Phone-Number Privacy Audit

Phase 03 upholds all non-negotiable phone-number privacy guarantees in the frontend:

1. **No Other-User Phone Visibility:** Zero interfaces allow looking up, searching, or reading another user's phone number.
2. **Self-Only Masked Display:** Only `AccountSettingsPage` (`/account`, protected inside `ProtectedRoute`) renders the signed-in user's own `verifiedPhone`, **masked by default** (`+1 •••••• 2671`), requiring an explicit button press (`Reveal number`) to toggle plaintext display.
3. **Ephemeral In-Memory Target Masking on OTP Screen:** `OtpVerificationPage` holds `pendingFlow.phone` strictly in React component/provider memory (`pendingFlow` state — never in `localStorage`, `sessionStorage`, or URL query params) and renders only `maskPhoneNumber(pendingFlow.phone)`.
4. **No `@handles` or Public Usernames:** `validateDisplayName()` explicitly rejects `@`-prefixed handles (`Display names do not use @handles.`), and `UserProfilePage` reinforces display-name-only identity without `@handles` or internal Supabase UUID exposure.
5. **Group Member List Privacy Intact:** `GroupRosterDrawer` continues rendering strictly alphabetically sorted `display_name` values with zero avatars, roles, handles, IDs, or phone numbers (`privacyAndRoutes.test.tsx`).

### Honest Architectural Caveat (Frontend vs. Server Enforcement)
Frontend masking, route guards, and omitting fields in React UI are **necessary UX safeguards** and do **NOT** constitute backend data-isolation enforcement. Server-side cryptographic JWT validation (JWKS), PostgreSQL `private_identity_mappings` (`phone_hmac`), `DENY ALL` PostgREST RLS rules, and strict serializer field filtering will be enforced in **Phase 04**.

---

## 3. Known Security Constraints & Pending External Hardening

1. **CAPTCHA / Bot Protection Pending Live Supabase Configuration:** While `SignInPage`/`CreateAccountPage`/`OtpLoginPage`/`ForgotPasswordPage` enforce client validation and 60s resend cooldowns, commercial anti-bot verification (Cloudflare Turnstile / hCaptcha widget + Supabase Auth CAPTCHA toggle) requires live site-key configuration when the Owner provisions the Supabase Auth project (documented in [PHASE_03_SETUP_GUIDE.md](PHASE_03_SETUP_GUIDE.md)).
2. **Phone Number Re-Verification & Multi-Device Session Registry:** Listing individual connected browsers/devices and revoking arbitrary single devices remotely requires the Phase 04 backend database (`devices`, `user_sessions`) and Upstash Redis blocklist (`signOut('global')` is available immediately in Phase 03 via Supabase Auth).
3. **Live SMS Provider Rate Limits:** Protection against SMS pumping/carrier billing exhaustion relies on configuring Supabase Auth rate limits, destination geo-restrictions, and commercial provider spending caps (Twilio / Verify / Vonage / MessageBird / TextLocal / Send SMS Hook) outside frontend code.
