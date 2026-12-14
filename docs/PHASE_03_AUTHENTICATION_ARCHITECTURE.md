# PHASE 03 — Authentication & User Profile Architecture

**Phase:** `PHASE 03 — Authentication & User Profile`  
**Document ID:** `PHASE-03-AUTH-ARCH`  
**Identity Provider:** Supabase Auth via official `@supabase/supabase-js` (`^2.120.0`, resolved `2.120.0`)  
**Neutral Working Identity:** Privacy Messaging Platform

---

## 1. Architecture Overview & Phase 03 Boundary

Phase 03 connects the React + TypeScript + Vite + Tailwind CSS v4 frontend directly to **Supabase Auth** using the official `@supabase/supabase-js` SDK without introducing a Django authentication proxy or backend services:

- **Direct Frontend-to-Supabase Auth Boundary:** `src/lib/supabase.ts` instantiates a single optional `SupabaseClient` from validated public environment variables (`VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`) read via `readSupabaseEnvConfig()` in `src/lib/env.ts`.
- **Zero Service-Role Exposure:** Only public `VITE_*` client keys are ever referenced on the client. Service-role credentials (`SUPABASE_SERVICE_ROLE_KEY`) and direct database secrets are strictly excluded.
- **No Unconfigured Crashes or Fake Fallbacks:** When `VITE_SUPABASE_URL` or `VITE_SUPABASE_ANON_KEY` is missing or uses a non-HTTP(S) URL, `supabase` evaluates to `null`, `AuthProvider` transitions cleanly to `status = 'config_missing'`, and auth forms display an inline alert while keeping submit buttons disabled.
- **Session Storage Delegation:** The Supabase client is configured with `{ auth: { autoRefreshToken: true, persistSession: true, detectSessionInUrl: false } }`, delegating token refresh and session persistence solely to `@supabase/supabase-js` rather than duplicating tokens in custom `localStorage` keys.
- **Deferred Backend Scope (Phase 04):** Django REST Framework (`PyJWT` + JWKS verification), PostgreSQL tables (`private_identity_mappings`, `user_profiles`, `devices`, `user_sessions`), and Upstash Redis session revocation blocklists intentionally remain deferred to Phase 04.

---

## 2. Centralized Authentication State Machine (`AuthContext`)

Authentication state is managed in one central provider ([`src/context/AuthContext.tsx`](../src/context/AuthContext.tsx)) exposed via [`useAuth()`](../src/hooks/useAppContexts.ts). No parallel auth stores exist.

### 2.1 Auth Lifecycle States (`AuthStatus`)
| State | Meaning | Route Access Policy |
|---|---|---|
| `initializing` | Initial `getSession()` restoration in flight | Renders `WorkspaceSkeleton` in route guards to prevent UI flickering |
| `config_missing` | Missing or invalid `VITE_SUPABASE_URL` / `VITE_SUPABASE_ANON_KEY` | Allows auth routes with disabled submit controls and explicit configuration notice |
| `unauthenticated` | No valid phone-confirmed Supabase session | Allowed on `/auth/*` public routes; redirects from protected routes to `/auth/sign-in` (preserving `location.state.from`) |
| `recovery_pending` | OTP verified inside recovery flow (`recoveryActiveRef = true`) | Locked strictly to `/auth/reset-password` via `RecoveryOnlyRoute` until `updateUser({ password })` completes or user cancels & signs out |
| `authenticated` | Valid Supabase session with `user.phone_confirmed_at` present | Full access to protected workspace routes (`/chats`, `/contacts`, `/groups`, `/calls`, `/notifications`, `/privacy`, `/settings`, `/profile`, `/account`); redirects away from `/auth/*` to `/chats` |

### 2.2 Session Lifecycle & Subscriptions
- **Single Subscription:** `AuthProvider` calls `client.getSession()` once on mount and registers a single `client.onAuthStateChange(...)` subscription with cleanup (`subscription.unsubscribe()`) on unmount.
- **Unconfirmed Phone Guard:** Even if a session payload is returned without `user.phone_confirmed_at` outside recovery mode, `applySession()` rejects it and sets status to `unauthenticated` so unverified phone numbers cannot enter protected workspace routes.
- **Session Expiry / External Sign-Out Detection:** When `hadActiveSessionRef.current` is `true`, `manualSignOutRef.current` is `false`, and `onAuthStateChange` fires `'SIGNED_OUT'`, `AuthProvider` records `"Your session expired or was signed out. Please sign in again."` and returns the user to `/auth/sign-in`.

---

## 3. Authentication Flows

### 3.1 Registration & Mandatory Phone OTP (`/auth/sign-up` -> `/auth/verify-otp`)
1. `CreateAccountPage` validates:
   - Display name (`1`–`64` trimmed characters, `@handle` prefixes rejected via `validateDisplayName`).
   - Phone number (`normalizePhoneToE164`, stripping formatting spaces/hyphens/parentheses/periods and enforcing strict `^\+[1-9]\d{6,14}$`).
   - Password (`validatePassword`: `8`–`72` characters, at least one ASCII letter and one digit).
   - Password confirmation (`validatePasswordConfirmation`).
   - Explicit Terms & Privacy Notice checkbox (`acceptedTerms`) with an accessible summary `Dialog`.
2. Calls `client.signUp({ phone, password, options: { channel: 'sms', data: { display_name, terms_accepted_at } } })`.
3. Unless the server returns an immediately phone-confirmed session, `AuthProvider` stores `pendingFlow = { mode: 'signup', phone, resendAvailableAt }` strictly in React memory (never persisted to `localStorage`/`sessionStorage`) and navigates to `/auth/verify-otp`.
4. `OtpVerificationPage` collects the 6-digit numeric code via `OtpInput` (supporting single-digit advance, Backspace/Arrow navigation, and multi-digit SMS paste/autofill) and calls `client.verifyOtp({ phone, token, type: 'sms' })`.
5. Confirmed verification transitions to `authenticated` and redirects to `/chats`. Resends invoke `client.resend({ type: 'sms', phone })` with a 60-second cooldown (`OTP_RESEND_COOLDOWN_MS = 60_000`).

### 3.2 Password Login (`/auth/sign-in`)
1. `SignInPage` normalizes phone input to E.164, validates non-empty password, prevents duplicate submissions via `isSubmitting`, and invokes `client.signInWithPassword({ phone, password })`.
2. `signInWithPassword` checks `Boolean(data.session?.user?.phone_confirmed_at)` before granting `authenticated` state; unconfirmed accounts receive `"Your phone number must be verified before signing in."`.
3. On success, navigates to `location.state.from` (default `/chats`).

### 3.3 Optional OTP Login (`/auth/otp-login` -> `/auth/verify-otp`)
1. `OtpLoginPage` validates E.164 phone format and calls `client.signInWithOtp({ phone, options: { channel: 'sms', shouldCreateUser: false } })`.
2. Passing `shouldCreateUser: false` ensures OTP login cannot bypass registration rules or silently register unverified phone numbers without password and terms acceptance.
3. On `/auth/verify-otp`, `verifyOtp({ phone, token, type: 'sms' })` establishes an authenticated session, and resends enforce the 60-second cooldown via `signInWithOtp` (`shouldCreateUser: false`).

### 3.4 Phone-Based Password Recovery (`/auth/forgot-password` -> `/auth/verify-otp` -> `/auth/reset-password`)
Because Supabase SMS recovery is a phone possession check followed by password replacement on the verified session:
1. `ForgotPasswordPage` requests a recovery SMS OTP via `client.signInWithOtp({ phone, options: { channel: 'sms', shouldCreateUser: false } })` with `pendingFlow.mode = 'recovery'`.
2. When `verifyPhoneOtp` runs in `'recovery'` mode, `recoveryActiveRef.current` is set to `true` before calling `verifyOtp({ phone, token, type: 'sms' })`.
3. Verified OTP transitions `AuthStatus` to `'recovery_pending'` rather than `'authenticated'`. Both `ProtectedRoute` and `PublicOnlyRoute` redirect `'recovery_pending'` users strictly to `/auth/reset-password` (`RecoveryOnlyRoute`).
4. `ResetPasswordPage` validates the new password and confirmation, invokes `completePasswordRecovery` -> `client.updateUser({ password: newPassword })`, clears `recoveryActiveRef`, promotes status to `'authenticated'`, and enters `/chats`.
5. Clicking `"Cancel & sign out"` calls `signOut('local')` and returns to `/auth/sign-in`.

### 3.5 Secure Logout (`/account` & Recovery Cancellation)
- `AccountSettingsPage` provides two explicit sign-out controls:
  - **Sign out this device:** Calls `signOut('local')` -> `client.signOut({ scope: 'local' })`, clearing memory state and SDK session storage, then redirects to `/auth/sign-in`.
  - **Sign out all devices:** Opens a destructive `ConfirmationDialog` and invokes `signOut('global')` -> `client.signOut({ scope: 'global' })` to revoke active sessions globally where supported by the Supabase project.

---

## 4. Initial User Profile & Self-Only Account Settings

Phase 03 stores initial user profile attributes inside the authenticated Supabase Auth user record without adding a public directory, `@handle` system, or Phase 04 database tables:

- **User Profile (`/profile`, [`UserProfilePage.tsx`](../src/modules/auth/pages/UserProfilePage.tsx)):**
  - Displays current `displayName` (`user.user_metadata.display_name`), avatar initial badge, verification status badge (`Verified session` / `Verification pending`), and formatted account creation date (`user.created_at`).
  - Supports inline display-name validation (`1`–`64` characters, no `@handle`) and saving via `client.updateUser({ data: { display_name } })`.
  - Optimistically keeps user draft input intact if an update error occurs so unsaved edits are never lost.
  - Connected directly from `SettingsPage` (`Manage profile`) and the `AppShell` navigation rail/drawer (`Profile`).
- **Account Settings (`/account`, [`AccountSettingsPage.tsx`](../src/modules/auth/pages/AccountSettingsPage.tsx)):**
  - Restricted exclusively to the authenticated self-session (`user.phone`).
  - Renders the user's own phone number **masked by default** via `maskPhoneNumber()` (e.g., `+1 •••••• 2671`) with an explicit `"Reveal number"` / `"Hide number"` toggle (`aria-pressed`).
  - Never renders another user's phone number or internal Supabase UUID (`user.id`).

---

## 5. UI Screens & Routing Map

| Route | Component | Guard |
|---|---|---|
| `/auth/sign-in` | `SignInPage` | `PublicOnlyRoute` |
| `/auth/sign-up` | `CreateAccountPage` | `PublicOnlyRoute` |
| `/auth/otp-login` | `OtpLoginPage` | `PublicOnlyRoute` |
| `/auth/forgot-password` | `ForgotPasswordPage` | `PublicOnlyRoute` |
| `/auth/verify-otp` | `OtpVerificationPage` | `PublicOnlyRoute` |
| `/auth/reset-password` | `ResetPasswordPage` | `RecoveryOnlyRoute` |
| `/profile` | `UserProfilePage` | `ProtectedRoute` (`AppShell`) |
| `/account` | `AccountSettingsPage` | `ProtectedRoute` (`AppShell`) |
| `/chats`, `/contacts`, `/groups`, `/calls`, `/notifications`, `/privacy`, `/settings`, `*` | Phase 02 Workspace Modules & `NotFoundPage` | `ProtectedRoute` (`AppShell`) |
