"""Enable PostgreSQL RLS on all Phase 06 group tables and append-only audit protection."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

GROUPS_RLS_FORWARD_SQL = """
DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'group_conversations',
        'group_participants',
        'group_invitations',
        'group_join_requests',
        'group_messages',
        'group_message_user_hides',
        'group_message_receipts',
        'group_message_reactions',
        'group_membership_audit_events'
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

-- Non-recursive SECURITY DEFINER helpers scoped strictly to current_setting('app.current_auth_user_id')
CREATE OR REPLACE FUNCTION public.is_active_group_member(gid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.group_participants gp
        WHERE gp.group_id = gid
          AND gp.user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
          AND gp.status = 'active'
    );
$$;

CREATE OR REPLACE FUNCTION public.is_active_group_admin(gid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.group_participants gp
        WHERE gp.group_id = gid
          AND gp.user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
          AND gp.status = 'active'
          AND gp.role = 'admin'
    );
$$;

CREATE OR REPLACE FUNCTION public.share_active_group_or_request(peer_uid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.group_participants me
        JOIN public.group_participants peer ON me.group_id = peer.group_id
        WHERE me.user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
          AND me.status = 'active'
          AND peer.user_auth_user_id = peer_uid
          AND peer.status = 'active'
    )
    OR EXISTS (
        SELECT 1
        FROM public.group_join_requests req
        JOIN public.group_participants adm ON req.group_id = adm.group_id
        WHERE req.requester_auth_user_id = peer_uid
          AND adm.user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
          AND adm.status = 'active'
          AND adm.role = 'admin'
    );
$$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON FUNCTION public.is_active_group_member(UUID) FROM anon;
        REVOKE ALL ON FUNCTION public.is_active_group_admin(UUID) FROM anon;
        REVOKE ALL ON FUNCTION public.share_active_group_or_request(UUID) FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON FUNCTION public.is_active_group_member(UUID) FROM authenticated;
        REVOKE ALL ON FUNCTION public.is_active_group_admin(UUID) FROM authenticated;
        REVOKE ALL ON FUNCTION public.share_active_group_or_request(UUID) FROM authenticated;
    END IF;
END
$$;

-- group_conversations
DROP POLICY IF EXISTS rls_group_conversations_select ON public.group_conversations;
CREATE POLICY rls_group_conversations_select ON public.group_conversations
    FOR SELECT
    USING (
        public.is_active_group_member(id)
        OR current_setting('app.allow_group_invite_lookup', true) = 'on'
    );

DROP POLICY IF EXISTS rls_group_conversations_insert ON public.group_conversations;
CREATE POLICY rls_group_conversations_insert ON public.group_conversations
    FOR INSERT
    WITH CHECK (
        current_setting('app.allow_group_invite_lookup', true) = 'on'
    );

DROP POLICY IF EXISTS rls_group_conversations_update ON public.group_conversations;
CREATE POLICY rls_group_conversations_update ON public.group_conversations
    FOR UPDATE
    USING (public.is_active_group_member(id))
    WITH CHECK (public.is_active_group_member(id));

-- group_participants
DROP POLICY IF EXISTS rls_group_participants_select ON public.group_participants;
CREATE POLICY rls_group_participants_select ON public.group_participants
    FOR SELECT
    USING (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR public.is_active_group_member(group_id)
        OR current_setting('app.allow_group_invite_lookup', true) = 'on'
    );

DROP POLICY IF EXISTS rls_group_participants_write ON public.group_participants;
CREATE POLICY rls_group_participants_write ON public.group_participants
    FOR ALL
    USING (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR public.is_active_group_member(group_id)
        OR current_setting('app.allow_group_invite_lookup', true) = 'on'
    )
    WITH CHECK (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR public.is_active_group_member(group_id)
        OR current_setting('app.allow_group_invite_lookup', true) = 'on'
    );

-- group_invitations
DROP POLICY IF EXISTS rls_group_invitations_select ON public.group_invitations;
CREATE POLICY rls_group_invitations_select ON public.group_invitations
    FOR SELECT
    USING (
        public.is_active_group_admin(group_id)
        OR target_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_group_invite_lookup', true) = 'on'
    );

DROP POLICY IF EXISTS rls_group_invitations_write ON public.group_invitations;
CREATE POLICY rls_group_invitations_write ON public.group_invitations
    FOR ALL
    USING (
        public.is_active_group_member(group_id)
        OR target_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_group_invite_lookup', true) = 'on'
    )
    WITH CHECK (
        public.is_active_group_member(group_id)
        OR target_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_group_invite_lookup', true) = 'on'
    );

-- group_join_requests
DROP POLICY IF EXISTS rls_group_join_requests_access ON public.group_join_requests;
CREATE POLICY rls_group_join_requests_access ON public.group_join_requests
    FOR ALL
    USING (
        requester_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR public.is_active_group_admin(group_id)
    )
    WITH CHECK (
        requester_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR public.is_active_group_admin(group_id)
    );

-- group_messages (no DELETE; post-join floor enforced in RLS)
DROP POLICY IF EXISTS rls_group_messages_select ON public.group_messages;
CREATE POLICY rls_group_messages_select ON public.group_messages
    FOR SELECT
    USING (
        public.is_active_group_member(group_id)
        AND seq_num > COALESCE(
            (
                SELECT gp.min_visible_seq
                FROM public.group_participants gp
                WHERE gp.group_id = group_id
                  AND gp.user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
            ),
            0
        )
    );

DROP POLICY IF EXISTS rls_group_messages_insert ON public.group_messages;
CREATE POLICY rls_group_messages_insert ON public.group_messages
    FOR INSERT
    WITH CHECK (
        sender_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND public.is_active_group_member(group_id)
    );

DROP POLICY IF EXISTS rls_group_messages_update ON public.group_messages;
CREATE POLICY rls_group_messages_update ON public.group_messages
    FOR UPDATE
    USING (
        public.is_active_group_member(group_id)
        AND (
            sender_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
            OR public.is_active_group_admin(group_id)
        )
    )
    WITH CHECK (
        public.is_active_group_member(group_id)
    );

-- group_message_user_hides
DROP POLICY IF EXISTS rls_group_message_user_hides_owner ON public.group_message_user_hides;
CREATE POLICY rls_group_message_user_hides_owner ON public.group_message_user_hides
    FOR ALL
    USING (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- group_message_receipts
DROP POLICY IF EXISTS rls_group_message_receipts_select ON public.group_message_receipts;
CREATE POLICY rls_group_message_receipts_select ON public.group_message_receipts
    FOR SELECT
    USING (public.is_active_group_member(group_id));

DROP POLICY IF EXISTS rls_group_message_receipts_write ON public.group_message_receipts;
CREATE POLICY rls_group_message_receipts_write ON public.group_message_receipts
    FOR INSERT
    WITH CHECK (
        recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND public.is_active_group_member(group_id)
    );

DROP POLICY IF EXISTS rls_group_message_receipts_update ON public.group_message_receipts;
CREATE POLICY rls_group_message_receipts_update ON public.group_message_receipts
    FOR UPDATE
    USING (recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

-- group_message_reactions
DROP POLICY IF EXISTS rls_group_message_reactions_select ON public.group_message_reactions;
CREATE POLICY rls_group_message_reactions_select ON public.group_message_reactions
    FOR SELECT
    USING (
        EXISTS (
            SELECT 1 FROM public.group_messages gm
            WHERE gm.id = message_id AND public.is_active_group_member(gm.group_id)
        )
    );

DROP POLICY IF EXISTS rls_group_message_reactions_write ON public.group_message_reactions;
CREATE POLICY rls_group_message_reactions_write ON public.group_message_reactions
    FOR ALL
    USING (user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (user_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid);

-- group_membership_audit_events (strictly append-only)
DROP POLICY IF EXISTS rls_group_audit_select ON public.group_membership_audit_events;
CREATE POLICY rls_group_audit_select ON public.group_membership_audit_events
    FOR SELECT
    USING (public.is_active_group_admin(group_id));

DROP POLICY IF EXISTS rls_group_audit_insert ON public.group_membership_audit_events;
CREATE POLICY rls_group_audit_insert ON public.group_membership_audit_events
    FOR INSERT
    WITH CHECK (
        actor_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- Extend user_profiles SELECT safely for active group co-members & admin join-request review
DROP POLICY IF EXISTS rls_user_profiles_select ON public.user_profiles;
CREATE POLICY rls_user_profiles_select ON public.user_profiles
    FOR SELECT
    USING (
        auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_discovery_search', true) = 'on'
        OR public.share_active_group_or_request(auth_user_id)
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
        OR EXISTS (
            SELECT 1 FROM public.contact_relationships cr
            WHERE cr.owner_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              AND cr.contact_auth_user_id = auth_user_id
        )
        OR EXISTS (
            SELECT 1 FROM public.contact_requests creq
            WHERE (
                creq.requester_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                AND creq.recipient_auth_user_id = auth_user_id
            ) OR (
                creq.recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                AND creq.requester_auth_user_id = auth_user_id
            )
        )
        OR EXISTS (
            SELECT 1 FROM public.user_blocks ub
            WHERE ub.blocker_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
              AND ub.blocked_auth_user_id = auth_user_id
        )
    );
"""

GROUPS_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_group_audit_insert ON public.group_membership_audit_events;
DROP POLICY IF EXISTS rls_group_audit_select ON public.group_membership_audit_events;
DROP POLICY IF EXISTS rls_group_message_reactions_write ON public.group_message_reactions;
DROP POLICY IF EXISTS rls_group_message_reactions_select ON public.group_message_reactions;
DROP POLICY IF EXISTS rls_group_message_receipts_update ON public.group_message_receipts;
DROP POLICY IF EXISTS rls_group_message_receipts_write ON public.group_message_receipts;
DROP POLICY IF EXISTS rls_group_message_receipts_select ON public.group_message_receipts;
DROP POLICY IF EXISTS rls_group_message_user_hides_owner ON public.group_message_user_hides;
DROP POLICY IF EXISTS rls_group_messages_update ON public.group_messages;
DROP POLICY IF EXISTS rls_group_messages_insert ON public.group_messages;
DROP POLICY IF EXISTS rls_group_messages_select ON public.group_messages;
DROP POLICY IF EXISTS rls_group_join_requests_access ON public.group_join_requests;
DROP POLICY IF EXISTS rls_group_invitations_write ON public.group_invitations;
DROP POLICY IF EXISTS rls_group_invitations_select ON public.group_invitations;
DROP POLICY IF EXISTS rls_group_participants_write ON public.group_participants;
DROP POLICY IF EXISTS rls_group_participants_select ON public.group_participants;
DROP POLICY IF EXISTS rls_group_conversations_update ON public.group_conversations;
DROP POLICY IF EXISTS rls_group_conversations_insert ON public.group_conversations;
DROP POLICY IF EXISTS rls_group_conversations_select ON public.group_conversations;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'group_conversations',
        'group_participants',
        'group_invitations',
        'group_join_requests',
        'group_messages',
        'group_message_user_hides',
        'group_message_receipts',
        'group_message_reactions',
        'group_membership_audit_events'
    ]
    LOOP
        EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY;', tbl);
    END LOOP;
END
$$;

DROP FUNCTION IF EXISTS public.share_active_group_or_request(UUID);
DROP FUNCTION IF EXISTS public.is_active_group_admin(UUID);
DROP FUNCTION IF EXISTS public.is_active_group_member(UUID);
"""


def apply_groups_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(GROUPS_RLS_FORWARD_SQL)


def revert_groups_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(GROUPS_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("groups", "0001_initial"),
        ("contacts", "0002_enable_contacts_postgresql_rls"),
    ]

    operations = [
        migrations.RunPython(apply_groups_rls, reverse_code=revert_groups_rls),
    ]
