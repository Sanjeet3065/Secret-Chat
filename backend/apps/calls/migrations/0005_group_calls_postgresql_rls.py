"""Extend PostgreSQL RLS policies for Phase 09 group audio calling safely."""

from __future__ import annotations

import importlib

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

GROUP_CALLS_RLS_FORWARD_SQL = """
CREATE OR REPLACE FUNCTION public.can_access_audio_call(cid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.audio_calls c
        WHERE c.id = cid
          AND (
              current_setting('app.allow_call_cleanup', true) = 'on'
              OR current_setting('app.allow_call_webhook', true) = 'on'
              OR (
                  c.call_scope = 'individual'
                  AND (
                      c.caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                      OR c.callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  )
              )
              OR (
                  c.call_scope = 'group'
                  AND c.group_conversation_id IS NOT NULL
                  AND public.is_active_group_member(c.group_conversation_id)
              )
          )
    );
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM authenticated;';
    END IF;
END
$$;

-- audio_calls
DROP POLICY IF EXISTS rls_audio_calls_select ON public.audio_calls;
CREATE POLICY rls_audio_calls_select ON public.audio_calls
    FOR SELECT
    USING (public.can_access_audio_call(id));

DROP POLICY IF EXISTS rls_audio_calls_insert ON public.audio_calls;
CREATE POLICY rls_audio_calls_insert ON public.audio_calls
    FOR INSERT
    WITH CHECK (
        caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND (
            (
                call_scope = 'individual'
                AND callee_auth_user_id IS NOT NULL
                AND callee_auth_user_id <> caller_auth_user_id
            )
            OR (
                call_scope = 'group'
                AND group_conversation_id IS NOT NULL
                AND public.is_active_group_member(group_conversation_id)
            )
        )
    );

DROP POLICY IF EXISTS rls_audio_calls_update ON public.audio_calls;
CREATE POLICY rls_audio_calls_update ON public.audio_calls
    FOR UPDATE
    USING (public.can_access_audio_call(id))
    WITH CHECK (public.can_access_audio_call(id));

-- call_participants
DROP POLICY IF EXISTS rls_call_participants_select ON public.call_participants;
CREATE POLICY rls_call_participants_select ON public.call_participants
    FOR SELECT
    USING (public.can_access_audio_call(call_id));

DROP POLICY IF EXISTS rls_call_participants_insert ON public.call_participants;
CREATE POLICY rls_call_participants_insert ON public.call_participants
    FOR INSERT
    WITH CHECK (public.can_access_audio_call(call_id));

DROP POLICY IF EXISTS rls_call_participants_update ON public.call_participants;
CREATE POLICY rls_call_participants_update ON public.call_participants
    FOR UPDATE
    USING (public.can_access_audio_call(call_id))
    WITH CHECK (public.can_access_audio_call(call_id));

-- call_events (append-only SELECT + INSERT; NO UPDATE/DELETE)
DROP POLICY IF EXISTS rls_call_events_select ON public.call_events;
CREATE POLICY rls_call_events_select ON public.call_events
    FOR SELECT
    USING (public.can_access_audio_call(call_id));

DROP POLICY IF EXISTS rls_call_events_insert ON public.call_events;
CREATE POLICY rls_call_events_insert ON public.call_events
    FOR INSERT
    WITH CHECK (public.can_access_audio_call(call_id));
"""


def _apply_forward(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(GROUP_CALLS_RLS_FORWARD_SQL)


def _apply_reverse(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    base_mod = importlib.import_module("apps.calls.migrations.0002_enable_calls_postgresql_rls")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(base_mod.CALLS_RLS_FORWARD_SQL)
        cursor.execute("DROP FUNCTION IF EXISTS public.can_access_audio_call(UUID);")


class Migration(migrations.Migration):
    dependencies = [
        ("calls", "0004_remove_audiocall_chk_audio_call_scope_individual_and_more"),
        ("groups", "0002_enable_groups_postgresql_rls"),
    ]

    operations = [
        migrations.RunPython(_apply_forward, _apply_reverse),
    ]
