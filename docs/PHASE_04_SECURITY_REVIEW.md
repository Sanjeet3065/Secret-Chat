# PHASE 04 — Security & Phone-Privacy Audit

**Phase:** `PHASE 04 — Backend, Database & API Integration`  
**Document ID:** `PHASE-04-SEC-REV`

---

## 1. Threat Controls & Implementation Status

| Threat Vector | Implemented Control | Code / Verification Location |
|---|---|---|
| **Forged / Unsigned / Alg-Confusion JWT** | Allowlists asymmetric algorithms (`ES256`, `RS256`); verifies signature via cached Supabase JWKS; enforces `iss`, `aud="authenticated"`, `exp`, `nbf`, UUID `sub`, `role="authenticated"`. Fails closed when JWKS cannot be fetched. | `apps/common/authentication.py`, `tests/test_jwt_auth.py` |
| **Untrusted Client Headers / Editable Metadata** | Ignores custom user ID headers and ignores `user_metadata` role fields for authorization; derives principal identity exclusively from verified JWT `sub`. | `apps/common/authentication.py`, `tests/test_jwt_auth.py` |
| **Raw Phone Number Exposure** | Zero `phone` columns in Django models; `SupabasePrincipal` omits raw phone numbers; verified JWT phone (if present) converts transiently in memory into `HMAC-SHA256(PHONE_HMAC_SECRET, e164_phone)` (`BYTEA`), stored only in isolated `private_identity_mappings`; serializers expose zero phone or `phone_hmac` fields; no user/phone search API exists. | `apps/accounts/services.py`, `apps/profiles/serializers.py`, `tests/test_phone_privacy.py` |
| **Phone Dictionary / Hash Precomputation** | Strictly uses keyed `HMAC-SHA256` with server-side `PHONE_HMAC_SECRET` stored outside PostgreSQL + `hmac.compare_digest` constant-time checks (no raw/unsalted SHA-256). | `apps/accounts/services.py`, `tests/test_phone_privacy.py` |
| **PII / Token / OTP Leakage in Logs & Errors** | `PiiRedactingFilter` & `StructuredJsonFormatter` scrub JWTs, Bearer headers, E.164 phone patterns, `otp`, `password`, `ticket`, and `secret` values; `sanitized_exception_handler` strips tracebacks and sensitive details. | `apps/common/logging.py`, `apps/common/exceptions.py`, `tests/test_phone_privacy.py` |
| **Cross-User Data Access & Pool Bleed** | Every queryset filters strictly by verified `principal.auth_user_id`; PostgreSQL RLS migration enforces `FORCE ROW LEVEL SECURITY` on all 6 tables keyed to transaction-local `set_config(..., is_local=true)` cleared on exit & middleware; least-privilege DB role omits `BYPASSRLS`. | `apps/common/db_context.py`, `0002_enable_postgresql_rls.py`, `postgres_least_privilege_role.sql` |
| **WebSocket Token Leakage & Replay** | Rejects `?token=`/`?ticket=` query params (`4400`); validates `Origin` allowlist (`4403`); uses 30s single-use first-frame tickets stored ONLY as `SHA-256` hash in Redis and consumed atomically via `GETDEL`; rejects replays (`4401`) and enforces 5s unauthenticated timeout. | `apps/common/ws_auth.py`, `tests/test_websockets.py` |
| **Production Misconfiguration / CORS Wildcard** | `validate_runtime_env("production", ...)` fails startup on `DEBUG=True`, wildcard `ALLOWED_HOSTS`/`CORS`, HTTP CORS/Supabase URLs, short `DJANGO_SECRET_KEY`/`PHONE_HMAC_SECRET`, missing DB credentials, or non-TLS `redis://` URLs. | `config/env.py`, `config/settings/production.py`, `tests/test_foundation.py` |
| **Staff Admin Over-Exposure** | `PrivateIdentityMappingAdmin` and `AuditEventAdmin` block non-superuser staff visibility completely and exclude `phone_hmac`, `auth_user_id`, and `session_reference` fields. | `apps/accounts/admin.py`, `apps/sessions/admin.py`, `tests/test_db_security_rls.py` |

---

## 2. Unverified Live External Security Boundaries (Owner Pending)

1. **PostgreSQL `NOBYPASSRLS` Role Enforcement:** Verified at migration DDL and Python/Django `SET LOCAL` cursor level, but live policy rejection between `postgres` (migration owner) and `pmp_app_runtime` (`NOBYPASSRLS`) remains **pending Owner Supabase PostgreSQL provisioning**.
2. **Production TLS & Upstash `rediss://` Network Execution:** Redis TLS socket handling is verified via config & mocked Redis failure/TTL tests; live Upstash endpoint TLS verification remains **pending Owner Upstash provisioning**.
