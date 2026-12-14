"""Phase 10 remediation PostgreSQL RLS policies for audio_call_e2ee_keys & runtime grants."""

from __future__ import annotations

from django.db import migrations

REMEDIATION_RLS_FORWARD_SQL = """
-- F-01: Add explicit, narrowly scoped UPDATE & DELETE RLS policies for audio_call_e2ee_keys.
-- Transaction-scoped administrative cleanup relies strictly on `app.allow_call_cleanup`
-- configured via `set_config(..., is_local=True)` inside `rls_elevated_scope`.
DROP POLICY IF EXISTS rls_call_e2ee_keys_update ON public.audio_call_e2ee_keys;
CREATE POLICY rls_call_e2ee_keys_update ON public.audio_call_e2ee_keys
    FOR UPDATE
    USING (
        public.can_access_audio_call(call_id)
        AND sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        public.can_access_audio_call(call_id)
        AND sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
    );

DROP POLICY IF EXISTS rls_call_e2ee_keys_delete ON public.audio_call_e2ee_keys;
CREATE POLICY rls_call_e2ee_keys_delete ON public.audio_call_e2ee_keys
    FOR DELETE
    USING (
        pg_catalog.current_setting('app.allow_call_cleanup', true) = 'on'
        OR sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        OR recipient_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
    );

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.audio_call_e2ee_keys TO pmp_app_runtime;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON TABLE public.audio_call_e2ee_keys FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON TABLE public.audio_call_e2ee_keys FROM authenticated;';
    END IF;
END
$$;
"""

REMEDIATION_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_call_e2ee_keys_update ON public.audio_call_e2ee_keys;
DROP POLICY IF EXISTS rls_call_e2ee_keys_delete ON public.audio_call_e2ee_keys;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'REVOKE UPDATE, DELETE ON TABLE public.audio_call_e2ee_keys FROM pmp_app_runtime;';
    END IF;
END
$$;
"""


def _apply_forward(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REMEDIATION_RLS_FORWARD_SQL)


def _apply_reverse(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REMEDIATION_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("e2ee", "0003_remediation_schema"),
        ("calls", "0009_remediation_schema"),
    ]

    operations = [
        migrations.RunPython(_apply_forward, reverse_code=_apply_reverse),
    ]
