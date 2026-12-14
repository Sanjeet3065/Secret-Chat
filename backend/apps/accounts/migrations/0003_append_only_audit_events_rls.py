"""Replace permissive FOR ALL audit_events RLS policy with strict append-only policies."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

AUDIT_EVENTS_APPEND_ONLY_FORWARD_SQL = """
DROP POLICY IF EXISTS rls_audit_events_actor ON public.audit_events;
DROP POLICY IF EXISTS rls_audit_events_actor_select ON public.audit_events;
CREATE POLICY rls_audit_events_actor_select ON public.audit_events
    FOR SELECT
    USING (actor_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_audit_events_actor_insert ON public.audit_events;
CREATE POLICY rls_audit_events_actor_insert ON public.audit_events
    FOR INSERT
    WITH CHECK (actor_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'REVOKE UPDATE, DELETE ON TABLE public.audit_events FROM pmp_app_runtime;';
    END IF;
END
$$;
"""

AUDIT_EVENTS_APPEND_ONLY_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_audit_events_actor_insert ON public.audit_events;
DROP POLICY IF EXISTS rls_audit_events_actor_select ON public.audit_events;
DROP POLICY IF EXISTS rls_audit_events_actor ON public.audit_events;
CREATE POLICY rls_audit_events_actor ON public.audit_events
    FOR ALL
    USING (actor_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (actor_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'GRANT UPDATE, DELETE ON TABLE public.audit_events TO pmp_app_runtime;';
    END IF;
END
$$;
"""


def apply_append_only_audit_rls(
    _apps: StateApps,
    schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(AUDIT_EVENTS_APPEND_ONLY_FORWARD_SQL)


def revert_append_only_audit_rls(
    _apps: StateApps,
    schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(AUDIT_EVENTS_APPEND_ONLY_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_enable_postgresql_rls"),
    ]

    operations = [
        migrations.RunPython(
            apply_append_only_audit_rls,
            reverse_code=revert_append_only_audit_rls,
        ),
    ]
