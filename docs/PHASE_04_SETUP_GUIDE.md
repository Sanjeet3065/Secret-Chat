# PHASE 04 — Setup, Migration & Render Preparation Guide

**Phase:** `PHASE 04 — Backend, Database & API Integration`  
**Document ID:** `PHASE-04-SETUP`  
**Approved Services Used:** Vercel (Frontend), Render (Backend ASGI), Supabase (PostgreSQL & Auth), Upstash (Redis TLS)

---

## 1. Local Backend Environment Setup

1. Create and activate an isolated virtual environment inside `backend/`:
   ```powershell
   python -m venv backend\.venv
   backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
   ```
2. Copy `backend\.env.example` to `backend\.env` (never commit `.env` files!) and configure:
   - `DJANGO_SECRET_KEY` (32+ random characters)
   - `PHONE_HMAC_SECRET` (32+ random characters, stored outside Postgres)
   - `SUPABASE_URL` + `SUPABASE_JWT_ISSUER` + `SUPABASE_JWKS_URL`
   - Supabase PostgreSQL connection (`SUPABASE_DB_HOST`, `PORT=6543` Supavisor Transaction Mode or `5432`, `NAME`, `USER`, `PASSWORD`)
   - `UPSTASH_REDIS_URL` (`rediss://...`)
3. Copy root `.env.example` to `.env` for Vite and set public client values ONLY:
   ```dotenv
   VITE_SUPABASE_URL=https://<your-project>.supabase.co
   VITE_SUPABASE_ANON_KEY=<your-publishable-or-anon-key>
   VITE_API_BASE_URL=http://127.0.0.1:8000
   ```
   *(NEVER put `PHONE_HMAC_SECRET`, DB credentials, `SUPABASE_SERVICE_ROLE_KEY`, or `UPSTASH_REDIS_URL` into `VITE_*` variables.)*

---

## 2. Database Migration & Supabase Least-Privilege Role Setup

1. **Run Migrations as Migration Owner (Session/Direct Connection):**
   Use Supabase Direct/Session port (`5432`) with the migration-owner credential when applying DDL migrations:
   ```powershell
   cd backend
   $env:DJANGO_SETTINGS_MODULE="config.settings.production"
   .venv\Scripts\python.exe manage.py migrate --noinput
   ```
   This applies Django core tables + all 5 domain initial migrations + `accounts.0002_enable_postgresql_rls` (enabling `FORCE ROW LEVEL SECURITY` on all 6 application tables and revoking PostgREST `anon`/`authenticated` privileges).
2. **Create the Least-Privilege Runtime Role (`pmp_app_runtime`):**
   Open Supabase SQL Editor, set a strong generated password inside [`backend/scripts/postgres_least_privilege_role.sql`](../backend/scripts/postgres_least_privilege_role.sql), and execute it.
3. **Configure Render Runtime DB Credentials:**
   Point `SUPABASE_DB_USER` on Render to the `pmp_app_runtime` role (or pooled `pmp_app_runtime.<project_ref>` on Supavisor port `6543` with `SUPABASE_DB_TRANSACTION_POOLING=True`) so runtime requests execute under `NOBYPASSRLS`.

---

## 3. Running Locally (ASGI + Vite)

- **Backend ASGI (Uvicorn):**
  ```powershell
  cd backend
  .venv\Scripts\uvicorn.exe config.asgi:application --host 127.0.0.1 --port 8000
  ```
- **Frontend SPA:**
  ```powershell
  npm run dev
  ```
- **Run Full Verification Locally:**
  ```powershell
  cd backend; .venv\Scripts\ruff.exe check .; .venv\Scripts\pytest.exe -v
  cd ..; npm run typecheck; npm run lint; npm test; npm run build
  ```

---

## 4. Render Production Preparation Checklist (Do Not Provision Without Owner Approval)

| Render Web Service Field | Recommended Value |
|---|---|
| **Root Directory** | `backend` |
| **Build Command** | `pip install -r requirements.txt && python manage.py collectstatic --noinput` |
| **Pre-Deploy Command** | `DJANGO_SETTINGS_MODULE=config.settings.production python manage.py migrate --noinput` *(via migration owner env if separated from runtime role)* |
| **Start Command** | `uvicorn config.asgi:application --host 0.0.0.0 --port $PORT --workers 2` |
| **Health Check Path** | `/api/v1/health/` |
| **Mandatory Environment Vars** | `DJANGO_SETTINGS_MODULE=config.settings.production`, `DJANGO_DEBUG=False`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CORS_ALLOWED_ORIGINS`, `FRONTEND_BASE_URL`, `WS_ALLOWED_ORIGINS`, `SUPABASE_URL`, `SUPABASE_DB_HOST`, `SUPABASE_DB_PORT=6543`, `SUPABASE_DB_NAME=postgres`, `SUPABASE_DB_USER`, `SUPABASE_DB_PASSWORD`, `SUPABASE_DB_TRANSACTION_POOLING=True`, `PHONE_HMAC_SECRET`, `UPSTASH_REDIS_URL` (`rediss://...`) |
