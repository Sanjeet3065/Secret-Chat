"""Enable PostgreSQL RLS on Phase 08 audio_calls, call_participants, and call_events."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

CALLS_RLS_FORWARD_SQL = """
DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['audio_calls', 'call_participants', 'call_events']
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

-- audio_calls
DROP POLICY IF EXISTS rls_audio_calls_select ON public.audio_calls;
CREATE POLICY rls_audio_calls_select ON public.audio_calls
    FOR SELECT
    USING (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

DROP POLICY IF EXISTS rls_audio_calls_insert ON public.audio_calls;
CREATE POLICY rls_audio_calls_insert ON public.audio_calls
    FOR INSERT
    WITH CHECK (
        caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND callee_auth_user_id <> caller_auth_user_id
    );

DROP POLICY IF EXISTS rls_audio_calls_update ON public.audio_calls;
CREATE POLICY rls_audio_calls_update ON public.audio_calls
    FOR UPDATE
    USING (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- call_participants (authorized strictly via parent audio_calls ownership)
DROP POLICY IF EXISTS rls_call_participants_select ON public.call_participants;
CREATE POLICY rls_call_participants_select ON public.call_participants
    FOR SELECT
    USING (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR EXISTS (
            SELECT 1 FROM public.audio_calls c
            WHERE c.id = call_id
              AND (
                  c.caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR c.callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_call_participants_insert ON public.call_participants;
CREATE POLICY rls_call_participants_insert ON public.call_participants
    FOR INSERT
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM public.audio_calls c
            WHERE c.id = call_id
              AND (
                  c.caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR c.callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_call_participants_update ON public.call_participants;
CREATE POLICY rls_call_participants_update ON public.call_participants
    FOR UPDATE
    USING (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR EXISTS (
            SELECT 1 FROM public.audio_calls c
            WHERE c.id = call_id
              AND (
                  c.caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR c.callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    )
    WITH CHECK (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR EXISTS (
            SELECT 1 FROM public.audio_calls c
            WHERE c.id = call_id
              AND (
                  c.caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR c.callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

-- call_events (append-only SELECT + INSERT; NO UPDATE/DELETE)
DROP POLICY IF EXISTS rls_call_events_select ON public.call_events;
CREATE POLICY rls_call_events_select ON public.call_events
    FOR SELECT
    USING (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR EXISTS (
            SELECT 1 FROM public.audio_calls c
            WHERE c.id = call_id
              AND (
                  c.caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR c.callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_call_events_insert ON public.call_events;
CREATE POLICY rls_call_events_insert ON public.call_events
    FOR INSERT
    WITH CHECK (
        current_setting('app.allow_call_cleanup', true) = 'on'
        OR current_setting('app.allow_call_webhook', true) = 'on'
        OR EXISTS (
            SELECT 1 FROM public.audio_calls c
            WHERE c.id = call_id
              AND (
                  c.caller_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR c.callee_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );
"""

CALLS_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_call_events_insert ON public.call_events;
DROP POLICY IF EXISTS rls_call_events_select ON public.call_events;
DROP POLICY IF EXISTS rls_call_participants_update ON public.call_participants;
DROP POLICY IF EXISTS rls_call_participants_insert ON public.call_participants;
DROP POLICY IF EXISTS rls_call_participants_select ON public.call_participants;
DROP POLICY IF EXISTS rls_audio_calls_update ON public.audio_calls;
DROP POLICY IF EXISTS rls_audio_calls_insert ON public.audio_calls;
DROP POLICY IF EXISTS rls_audio_calls_select ON public.audio_calls;
"""


def _apply_forward(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(CALLS_RLS_FORWARD_SQL)


def _apply_reverse(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(CALLS_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("calls", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(_apply_forward, _apply_reverse),
    ]
