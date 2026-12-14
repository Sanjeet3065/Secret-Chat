"""Enable PostgreSQL RLS on Phase 05 messaging tables and scoped peer profile SELECT."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

MESSAGING_RLS_FORWARD_SQL = """
DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'direct_conversation_authorizations',
        'direct_conversations',
        'conversation_participants',
        'direct_messages',
        'message_user_hides',
        'message_receipts',
        'message_reactions'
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

-- direct_conversation_authorizations
DROP POLICY IF EXISTS rls_conv_auth_participants ON public.direct_conversation_authorizations;
CREATE POLICY rls_conv_auth_participants ON public.direct_conversation_authorizations
    FOR ALL
    USING (
        user_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR user_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        user_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR user_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- direct_conversations
DROP POLICY IF EXISTS rls_direct_conversations_participant ON public.direct_conversations;
CREATE POLICY rls_direct_conversations_participant ON public.direct_conversations
    FOR ALL
    USING (
        participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- conversation_participants (both participants visible; mutations restricted cleanly)
DROP POLICY IF EXISTS rls_conv_participants_select ON public.conversation_participants;
CREATE POLICY rls_conv_participants_select ON public.conversation_participants
    FOR SELECT
    USING (
        EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE dc.id = conversation_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_conv_participants_insert ON public.conversation_participants;
CREATE POLICY rls_conv_participants_insert ON public.conversation_participants
    FOR INSERT
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE dc.id = conversation_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_conv_participants_update ON public.conversation_participants;
CREATE POLICY rls_conv_participants_update ON public.conversation_participants
    FOR UPDATE
    USING (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- direct_messages (SELECT by either participant; INSERT/UPDATE strictly by sender; no DELETE)
DROP POLICY IF EXISTS rls_direct_messages_select ON public.direct_messages;
CREATE POLICY rls_direct_messages_select ON public.direct_messages
    FOR SELECT
    USING (
        EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE dc.id = conversation_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_direct_messages_insert ON public.direct_messages;
CREATE POLICY rls_direct_messages_insert ON public.direct_messages
    FOR INSERT
    WITH CHECK (
        sender_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE dc.id = conversation_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_direct_messages_update ON public.direct_messages;
CREATE POLICY rls_direct_messages_update ON public.direct_messages
    FOR UPDATE
    USING (
        sender_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE dc.id = conversation_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    )
    WITH CHECK (
        sender_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- message_user_hides (strictly owner-scoped for participant)
DROP POLICY IF EXISTS rls_message_user_hides_owner ON public.message_user_hides;
CREATE POLICY rls_message_user_hides_owner ON public.message_user_hides
    FOR ALL
    USING (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1
            FROM public.direct_messages m
            JOIN public.direct_conversations dc ON dc.id = m.conversation_id
            WHERE m.id = message_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    )
    WITH CHECK (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1
            FROM public.direct_messages m
            JOIN public.direct_conversations dc ON dc.id = m.conversation_id
            WHERE m.id = message_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

-- message_receipts (readable by participants; writable strictly by recipient)
DROP POLICY IF EXISTS rls_message_receipts_select ON public.message_receipts;
CREATE POLICY rls_message_receipts_select ON public.message_receipts
    FOR SELECT
    USING (
        EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE dc.id = conversation_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_message_receipts_insert ON public.message_receipts;
CREATE POLICY rls_message_receipts_insert ON public.message_receipts
    FOR INSERT
    WITH CHECK (
        recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE dc.id = conversation_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_message_receipts_update ON public.message_receipts;
CREATE POLICY rls_message_receipts_update ON public.message_receipts
    FOR UPDATE
    USING (
        recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- message_reactions (readable by participants; mutations strictly by reacting owner)
DROP POLICY IF EXISTS rls_message_reactions_select ON public.message_reactions;
CREATE POLICY rls_message_reactions_select ON public.message_reactions
    FOR SELECT
    USING (
        EXISTS (
            SELECT 1
            FROM public.direct_messages m
            JOIN public.direct_conversations dc ON dc.id = m.conversation_id
            WHERE m.id = message_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

DROP POLICY IF EXISTS rls_message_reactions_write ON public.message_reactions;
CREATE POLICY rls_message_reactions_write ON public.message_reactions
    FOR ALL
    USING (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND EXISTS (
            SELECT 1
            FROM public.direct_messages m
            JOIN public.direct_conversations dc ON dc.id = m.conversation_id
            WHERE m.id = message_id
              AND (
                  dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              )
        )
    );

-- Extend user_profiles SELECT safely to direct-conversation peers and active authorizations;
-- mutations remain strictly restricted to the profile owner.
DROP POLICY IF EXISTS rls_user_profiles_owner ON public.user_profiles;
DROP POLICY IF EXISTS rls_user_profiles_select ON public.user_profiles;
CREATE POLICY rls_user_profiles_select ON public.user_profiles
    FOR SELECT
    USING (
        auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE (
                dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                AND dc.participant_high_auth_id = auth_user_id
            ) OR (
                dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                AND dc.participant_low_auth_id = auth_user_id
            )
        )
        OR EXISTS (
            SELECT 1 FROM public.direct_conversation_authorizations authz
            WHERE authz.revoked_at IS NULL
              AND (
                  (
                      authz.user_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                      AND authz.user_high_auth_id = auth_user_id
                  ) OR (
                      authz.user_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                      AND authz.user_low_auth_id = auth_user_id
                  )
              )
        )
    );

DROP POLICY IF EXISTS rls_user_profiles_insert ON public.user_profiles;
CREATE POLICY rls_user_profiles_insert ON public.user_profiles
    FOR INSERT
    WITH CHECK (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_user_profiles_update ON public.user_profiles;
CREATE POLICY rls_user_profiles_update ON public.user_profiles
    FOR UPDATE
    USING (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_user_profiles_delete ON public.user_profiles;
CREATE POLICY rls_user_profiles_delete ON public.user_profiles
    FOR DELETE
    USING (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
            public.direct_conversation_authorizations,
            public.direct_conversations,
            public.conversation_participants,
            public.message_user_hides,
            public.message_receipts,
            public.message_reactions
        TO pmp_app_runtime;';
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.direct_messages TO pmp_app_runtime;';
    END IF;
END
$$;
"""

MESSAGING_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_user_profiles_delete ON public.user_profiles;
DROP POLICY IF EXISTS rls_user_profiles_update ON public.user_profiles;
DROP POLICY IF EXISTS rls_user_profiles_insert ON public.user_profiles;
DROP POLICY IF EXISTS rls_user_profiles_select ON public.user_profiles;
CREATE POLICY rls_user_profiles_owner ON public.user_profiles
    FOR ALL
    USING (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_message_reactions_write ON public.message_reactions;
DROP POLICY IF EXISTS rls_message_reactions_select ON public.message_reactions;
DROP POLICY IF EXISTS rls_message_receipts_update ON public.message_receipts;
DROP POLICY IF EXISTS rls_message_receipts_insert ON public.message_receipts;
DROP POLICY IF EXISTS rls_message_receipts_select ON public.message_receipts;
DROP POLICY IF EXISTS rls_message_user_hides_owner ON public.message_user_hides;
DROP POLICY IF EXISTS rls_direct_messages_update ON public.direct_messages;
DROP POLICY IF EXISTS rls_direct_messages_insert ON public.direct_messages;
DROP POLICY IF EXISTS rls_direct_messages_select ON public.direct_messages;
DROP POLICY IF EXISTS rls_conv_participants_update ON public.conversation_participants;
DROP POLICY IF EXISTS rls_conv_participants_insert ON public.conversation_participants;
DROP POLICY IF EXISTS rls_conv_participants_select ON public.conversation_participants;
DROP POLICY IF EXISTS rls_direct_conversations_participant ON public.direct_conversations;
DROP POLICY IF EXISTS rls_conv_auth_participants ON public.direct_conversation_authorizations;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'message_reactions',
        'message_receipts',
        'message_user_hides',
        'direct_messages',
        'conversation_participants',
        'direct_conversations',
        'direct_conversation_authorizations'
    ]
    LOOP
        EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY;', tbl);
    END LOOP;
END
$$;
"""


def apply_messaging_rls(_apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(MESSAGING_RLS_FORWARD_SQL)


def revert_messaging_rls(_apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(MESSAGING_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("messaging", "0001_initial"),
        ("accounts", "0003_append_only_audit_events_rls"),
        ("profiles", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(apply_messaging_rls, reverse_code=revert_messaging_rls),
    ]
