# PHASE 04 — Database Schema, RLS Policies & Migration Strategy

**Phase:** `PHASE 04 — Backend, Database & API Integration`  
**Document ID:** `PHASE-04-DB-SCHEMA`  
**Database Target:** Supabase PostgreSQL (Public Application Schema — Zero Modifications to `auth.*`)

---

## 1. Schema Isolation Guarantee

- Supabase-managed authentication schema (`auth.users`, `auth.sessions`, etc.) is **never modified, migrated, or queried** directly by Django models or migrations.
- `apps.sessions` explicitly registers `label = "user_sessions"` so Django ORM never collides with `django.contrib.sessions`.
- All six Phase 04 application tables reside cleanly in `public.*` with **zero raw phone-number columns** and **zero plaintext tokens/OTPs/passwords**.

---

## 2. Normalized Table Catalog

### A. `user_profiles` (`apps.profiles.UserProfile`)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `id` | `UUID` | PK (`uuid4`) | Internal database record ID (omitted from ordinary public/self payloads) |
| `auth_user_id` | `UUID` | `UNIQUE`, indexed | Verified Supabase Auth subject (`sub`) |
| `display_name` | `VARCHAR(64)` | Non-empty trimmed, no `@` | User display name shown to contacts/groups |
| `account_status` | `VARCHAR(24)` | Check in `active`, `suspended`, `pending_delete`; default `active` | Operational lifecycle status |
| `created_at` | `TIMESTAMPTZ` | `auto_now_add` | Profile creation time |
| `updated_at` | `TIMESTAMPTZ` | `auto_now` | Last profile update time |

### B. `private_identity_mappings` (`apps.accounts.PrivateIdentityMapping`)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `id` | `UUID` | PK (`uuid4`) | Mapping identifier |
| `auth_user_id` | `UUID` | `UNIQUE`, indexed | Supabase Auth subject UUID |
| `phone_hmac` | `BYTEA(32)` | `UNIQUE` | Keyed `HMAC-SHA256(PHONE_HMAC_SECRET, e164_phone)` digest; server pepper stored outside DB |
| `created_at` | `TIMESTAMPTZ` | `auto_now_add` | Creation timestamp |
| `updated_at` | `TIMESTAMPTZ` | `auto_now` | Last rotation timestamp |

### C. `privacy_settings` (`apps.privacy.PrivacySettings`)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `id` | `UUID` | PK (`uuid4`) | Settings identifier |
| `auth_user_id` | `UUID` | `UNIQUE`, indexed | Owner Supabase `sub` |
| `group_add_permission` | `VARCHAR(24)` | Check `contacts \| invite_approval_only \| nobody`; default **`invite_approval_only`** | Group addition protection |
| `last_seen_visibility` | `VARCHAR(16)` | Check `everyone \| contacts \| nobody`; default **`nobody`** | Presence visibility restriction |
| `read_receipts_enabled` | `BOOLEAN` | Default **`False`** | 1:1 seen-receipt toggle |
| `contact_discovery_enabled` | `BOOLEAN` | Default **`False`** | Opt-in display-name search gate |
| `notification_content_visibility` | `VARCHAR(16)` | Check `hidden \| sender_only`; default **`hidden`** | Push/notification privacy |
| `created_at` | `TIMESTAMPTZ` | `auto_now_add` | Creation timestamp |
| `updated_at` | `TIMESTAMPTZ` | `auto_now` | Last update timestamp |

### D. `user_devices` (`apps.devices.UserDevice`)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `id` | `UUID` | PK (`uuid4`) | Safe device identifier |
| `auth_user_id` | `UUID` | Indexed (`idx_device_user_active`) | Owner Supabase `sub` |
| `device_label` | `VARCHAR(64)` | Non-fingerprint sanitized label | Human-readable label (e.g., `"Web Browser"`) |
| `platform` | `VARCHAR(16)` | Choices `web \| ios \| android`; default `web` | Client platform class |
| `created_at` | `TIMESTAMPTZ` | `auto_now_add` | First seen timestamp |
| `last_active_at` | `TIMESTAMPTZ` | Indexed (`-last_active_at`) | Recent verified API activity |
| `revoked_at` | `TIMESTAMPTZ` | `NULL` | Revocation timestamp if revoked |

### E. `user_sessions` (`apps.sessions.UserSession`)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `id` | `UUID` | PK (`uuid4`) | Safe session ledger identifier |
| `auth_user_id` | `UUID` | Indexed (`idx_session_user_revoked`) | Owner Supabase `sub` |
| `session_reference` | `VARCHAR(64)` | `UNIQUE(auth_user_id, session_reference)` | One-way `SHA-256` hex of JWT `session_id` (NEVER raw access/refresh tokens!) |
| `created_at` | `TIMESTAMPTZ` | `auto_now_add` | Session start timestamp |
| `last_active_at` | `TIMESTAMPTZ` | Indexed | Last verified request activity |
| `revoked_at` | `TIMESTAMPTZ` | `NULL` | Revocation timestamp if revoked |

### F. `audit_events` (`apps.accounts.AuditEvent`)
| Column | Type | Constraints / Default | Purpose |
|---|---|---|---|
| `id` | `UUID` | PK (`uuid4`) | Audit row identifier |
| `actor_auth_user_id` | `UUID` | Indexed (`idx_audit_actor_created`) | Actor Supabase `sub` |
| `event_type` | `VARCHAR(64)` | Indexed | Action slug (e.g., `profile.updated`) |
| `event_reference` | `VARCHAR(64)` | PII-scrubbed opaque reference | Non-sensitive event target reference |
| `created_at` | `TIMESTAMPTZ` | `auto_now_add`, indexed | Event timestamp |

---

## 3. PostgreSQL Row Level Security (RLS) & Least-Privilege Role Model

Applied automatically for PostgreSQL in [`0002_enable_postgresql_rls.py`](../backend/apps/accounts/migrations/0002_enable_postgresql_rls.py):

1. **Direct PostgREST Access Blocked:** `REVOKE ALL ON TABLE public.<tbl> FROM anon, authenticated;` ensures Supabase's PostgREST endpoint cannot read or write any application table regardless of client JWTs.
2. **Mandatory Forced RLS:** Every table executes `ALTER TABLE public.<tbl> ENABLE ROW LEVEL SECURITY; ALTER TABLE public.<tbl> FORCE ROW LEVEL SECURITY;` so even table owners are guarded unless explicitly running migrations or holding `BYPASSRLS`.
3. **Least-Privilege Application Role ([`postgres_least_privilege_role.sql`](../backend/scripts/postgres_least_privilege_role.sql)):**
   - Migrations execute under the migration-owner PostgreSQL credential (never shared at runtime).
   - Runtime Django connections on Render connect via `pmp_app_runtime` configured with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS` and explicit `REVOKE ALL ON SCHEMA auth FROM pmp_app_runtime;`.
4. **Transaction-Local User Context (`SET LOCAL` / `is_local = true`):**
   - Because Supavisor Transaction Mode (`port 6543`) pools sessions across unrelated users, `rls_user_atomic()` executes `SELECT set_config('app.current_auth_user_id', %s, true), set_config('app.allow_identity_mapping', %s, true)` **only** after cryptographic JWT verification and clears both settings cleanly in `finally` + middleware.
   - Normal requests run with `app.allow_identity_mapping = 'off'`, blocking even the Django runtime role from querying `private_identity_mappings` unless inside `upsert_private_identity_mapping()`.
5. **Honest Verification Boundary:** RLS DDL and SQL context helpers are implemented and unit-tested against mocked Postgres cursors (`test_db_security_rls.py`), while live PostgreSQL policy execution requires live Supabase DB credentials from the Owner (`UNVERIFIED` live against cloud PostgreSQL until provisioned).

---

## 4. Migration Ownership & Rollback Procedure

- **Migration Owner:** Django (`python manage.py migrate`) connecting directly via Session/Direct owner URL (or non-transaction migration job) during Render pre-deploy.
- **Reversing RLS cleanly:** `python manage.py migrate accounts 0001` invokes `POSTGRES_RLS_REVERSE_SQL`, dropping the policies cleanly while preserving data.
- **Rolling back Phase 04 tables completely:** `python manage.py migrate <app> zero` drops app tables cleanly without touching Supabase `auth.*`.
