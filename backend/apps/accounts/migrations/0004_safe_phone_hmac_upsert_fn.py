"""Add PostgreSQL SECURITY DEFINER upsert helper for safe phone_hmac reclaim & suspended blocking."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

SAFE_PHONE_HMAC_FORWARD_SQL = """
CREATE OR REPLACE FUNCTION public.upsert_private_identity_mapping_safe(
    p_auth_user_id UUID,
    p_phone_hmac BYTEA
)
RETURNS TEXT
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_current_uid UUID;
    v_existing_uid UUID;
    v_existing_status TEXT;
BEGIN
    IF pg_catalog.current_setting('app.allow_identity_mapping', true) IS DISTINCT FROM 'on' THEN
        RETURN 'denied';
    END IF;

    v_current_uid := NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid;
    IF p_auth_user_id IS NULL OR v_current_uid IS DISTINCT FROM p_auth_user_id THEN
        RETURN 'denied';
    END IF;

    IF p_phone_hmac IS NULL OR pg_catalog.octet_length(p_phone_hmac) <> 32 THEN
        RETURN 'denied';
    END IF;

    -- Serialize concurrent claims of the same phone_hmac without risking lock cycles.
    PERFORM pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtext('pmp_phone_hmac:' || pg_catalog.encode(p_phone_hmac, 'hex'))
    );

    SELECT auth_user_id INTO v_existing_uid
    FROM public.private_identity_mappings
    WHERE phone_hmac = p_phone_hmac
    FOR UPDATE;

    IF v_existing_uid IS NOT NULL AND v_existing_uid <> p_auth_user_id THEN
        SELECT account_status INTO v_existing_status
        FROM public.user_profiles
        WHERE auth_user_id = v_existing_uid;

        IF v_existing_status = 'suspended' THEN
            RETURN 'suspended';
        END IF;

        IF EXISTS (SELECT 1 FROM auth.users WHERE id = v_existing_uid) THEN
            RETURN 'conflict';
        END IF;

        -- Previous Supabase Auth account was deleted; reclaim orphaned phone_hmac safely.
        DELETE FROM public.private_identity_mappings
        WHERE auth_user_id = v_existing_uid;
    END IF;

    INSERT INTO public.private_identity_mappings (
        id,
        auth_user_id,
        phone_hmac,
        created_at,
        updated_at
    )
    VALUES (
        pg_catalog.gen_random_uuid(),
        p_auth_user_id,
        p_phone_hmac,
        pg_catalog.now(),
        pg_catalog.now()
    )
    ON CONFLICT (auth_user_id) DO UPDATE
        SET phone_hmac = EXCLUDED.phone_hmac,
            updated_at = pg_catalog.now()
        WHERE public.private_identity_mappings.phone_hmac IS DISTINCT FROM EXCLUDED.phone_hmac;

    RETURN 'ok';
END;
$$;

REVOKE ALL ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) FROM authenticated;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) TO pmp_app_runtime;';
    END IF;
END
$$;
"""

SAFE_PHONE_HMAC_REVERSE_SQL = """
DROP FUNCTION IF EXISTS public.upsert_private_identity_mapping_safe(UUID, BYTEA);
"""


def apply_safe_phone_hmac_fn(
    _apps: StateApps,
    schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT p.prosecdef
            FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public'
              AND p.proname = 'upsert_private_identity_mapping_safe';
            """
        )
        row = cursor.fetchone()
        if row and row[0]:
            # Already installed by migration-owner/DBA (e.g. least-privilege Supabase runtime).
            return
        cursor.execute(SAFE_PHONE_HMAC_FORWARD_SQL)


def revert_safe_phone_hmac_fn(
    _apps: StateApps,
    schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(SAFE_PHONE_HMAC_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_append_only_audit_events_rls"),
    ]

    operations = [
        migrations.RunPython(
            apply_safe_phone_hmac_fn,
            reverse_code=revert_safe_phone_hmac_fn,
        ),
    ]
