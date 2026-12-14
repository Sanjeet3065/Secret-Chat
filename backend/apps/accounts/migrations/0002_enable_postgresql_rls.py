"""Enable PostgreSQL Row Level Security (RLS) and PostgREST role lockdown on application tables."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

POSTGRES_RLS_FORWARD_SQL = """
DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'user_profiles',
        'private_identity_mappings',
        'privacy_settings',
        'user_devices',
        'user_sessions',
        'audit_events'
    ]
    LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM anon;', tbl);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM authenticated;', tbl);
        END IF;
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY;', tbl);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY;', tbl);
    END LOOP;
END
$$;

DROP POLICY IF EXISTS rls_user_profiles_owner ON public.user_profiles;
CREATE POLICY rls_user_profiles_owner ON public.user_profiles
    FOR ALL
    USING (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_privacy_settings_owner ON public.privacy_settings;
CREATE POLICY rls_privacy_settings_owner ON public.privacy_settings
    FOR ALL
    USING (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_user_devices_owner ON public.user_devices;
CREATE POLICY rls_user_devices_owner ON public.user_devices
    FOR ALL
    USING (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_user_sessions_owner ON public.user_sessions;
CREATE POLICY rls_user_sessions_owner ON public.user_sessions
    FOR ALL
    USING (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_private_identity_isolated ON public.private_identity_mappings;
CREATE POLICY rls_private_identity_isolated ON public.private_identity_mappings
    FOR ALL
    USING (
        current_setting('app.allow_identity_mapping', true) = 'on'
        AND auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        current_setting('app.allow_identity_mapping', true) = 'on'
        AND auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

DROP POLICY IF EXISTS rls_audit_events_actor ON public.audit_events;
CREATE POLICY rls_audit_events_actor ON public.audit_events
    FOR ALL
    USING (actor_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (actor_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);
"""

POSTGRES_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_audit_events_actor ON public.audit_events;
DROP POLICY IF EXISTS rls_private_identity_isolated ON public.private_identity_mappings;
DROP POLICY IF EXISTS rls_user_sessions_owner ON public.user_sessions;
DROP POLICY IF EXISTS rls_user_devices_owner ON public.user_devices;
DROP POLICY IF EXISTS rls_privacy_settings_owner ON public.privacy_settings;
DROP POLICY IF EXISTS rls_user_profiles_owner ON public.user_profiles;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'user_profiles',
        'private_identity_mappings',
        'privacy_settings',
        'user_devices',
        'user_sessions',
        'audit_events'
    ]
    LOOP
        EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY;', tbl);
    END LOOP;
END
$$;
"""


def apply_postgresql_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(POSTGRES_RLS_FORWARD_SQL)


def revert_postgresql_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(POSTGRES_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0001_initial"),
        ("profiles", "0001_initial"),
        ("privacy", "0001_initial"),
        ("devices", "0001_initial"),
        ("user_sessions", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(apply_postgresql_rls, reverse_code=revert_postgresql_rls),
    ]
