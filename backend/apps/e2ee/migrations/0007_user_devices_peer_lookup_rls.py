"""Allow authorized peer device SELECT via can_lookup_user_e2ee_keys; keep writes owner-only."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

USER_DEVICES_PEER_RLS_FORWARD_SQL = """
DROP POLICY IF EXISTS rls_user_devices_owner ON public.user_devices;

DROP POLICY IF EXISTS rls_user_devices_select ON public.user_devices;
CREATE POLICY rls_user_devices_select ON public.user_devices
    FOR SELECT
    USING (public.can_lookup_user_e2ee_keys(auth_user_id));

DROP POLICY IF EXISTS rls_user_devices_insert ON public.user_devices;
CREATE POLICY rls_user_devices_insert ON public.user_devices
    FOR INSERT
    WITH CHECK (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
    );

DROP POLICY IF EXISTS rls_user_devices_update ON public.user_devices;
CREATE POLICY rls_user_devices_update ON public.user_devices
    FOR UPDATE
    USING (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
    )
    WITH CHECK (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
    );

DROP POLICY IF EXISTS rls_user_devices_delete ON public.user_devices;
CREATE POLICY rls_user_devices_delete ON public.user_devices
    FOR DELETE
    USING (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
    );
"""

USER_DEVICES_PEER_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_user_devices_delete ON public.user_devices;
DROP POLICY IF EXISTS rls_user_devices_update ON public.user_devices;
DROP POLICY IF EXISTS rls_user_devices_insert ON public.user_devices;
DROP POLICY IF EXISTS rls_user_devices_select ON public.user_devices;

CREATE POLICY rls_user_devices_owner ON public.user_devices
    FOR ALL
    USING (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
    )
    WITH CHECK (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
    );
"""


def _apply_forward(
    _apps: StateApps,
    schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT qual
            FROM pg_catalog.pg_policies
            WHERE schemaname = 'public'
              AND tablename = 'user_devices'
              AND policyname = 'rls_user_devices_select';
            """
        )
        row = cursor.fetchone()
        qual = str(row[0]) if row and row[0] else ""
        if "can_lookup_user_e2ee_keys" in qual:
            return
        cursor.execute(USER_DEVICES_PEER_RLS_FORWARD_SQL)


def _apply_reverse(
    _apps: StateApps,
    schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(USER_DEVICES_PEER_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("e2ee", "0006_postgresql_rls_final_acceptance"),
        ("accounts", "0002_enable_postgresql_rls"),
        ("devices", "0002_userdevice_uq_user_device_identity"),
    ]

    operations = [
        migrations.RunPython(_apply_forward, reverse_code=_apply_reverse),
    ]
