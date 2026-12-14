"""Enable PostgreSQL RLS on Phase 06 contacts/blocking/reporting tables."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

CONTACTS_RLS_FORWARD_SQL = """
DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'contact_invitations',
        'contact_requests',
        'contact_relationships',
        'user_blocks',
        'user_reports'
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

-- contact_invitations (creator-owned; token lookup strictly gated inside transaction-local lookup flag)
DROP POLICY IF EXISTS rls_contact_invitations_select ON public.contact_invitations;
CREATE POLICY rls_contact_invitations_select ON public.contact_invitations
    FOR SELECT
    USING (
        creator_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_invite_lookup', true) = 'on'
    );

DROP POLICY IF EXISTS rls_contact_invitations_insert ON public.contact_invitations;
CREATE POLICY rls_contact_invitations_insert ON public.contact_invitations
    FOR INSERT
    WITH CHECK (
        creator_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

DROP POLICY IF EXISTS rls_contact_invitations_update ON public.contact_invitations;
CREATE POLICY rls_contact_invitations_update ON public.contact_invitations
    FOR UPDATE
    USING (
        creator_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_invite_lookup', true) = 'on'
    )
    WITH CHECK (
        creator_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_invite_lookup', true) = 'on'
    );

-- contact_requests (participants only)
DROP POLICY IF EXISTS rls_contact_requests_participant ON public.contact_requests;
CREATE POLICY rls_contact_requests_participant ON public.contact_requests
    FOR ALL
    USING (
        requester_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        requester_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR recipient_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- contact_relationships (owner isolated; bilateral edge sync gated cleanly)
DROP POLICY IF EXISTS rls_contact_relationships_select ON public.contact_relationships;
CREATE POLICY rls_contact_relationships_select ON public.contact_relationships
    FOR SELECT
    USING (
        owner_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

DROP POLICY IF EXISTS rls_contact_relationships_write ON public.contact_relationships;
CREATE POLICY rls_contact_relationships_write ON public.contact_relationships
    FOR ALL
    USING (
        owner_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_contact_sync', true) = 'on'
    )
    WITH CHECK (
        owner_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_contact_sync', true) = 'on'
    );

-- user_blocks (strictly blocker-owned; symmetric enforcement allowed strictly inside server block gate)
DROP POLICY IF EXISTS rls_user_blocks_select ON public.user_blocks;
CREATE POLICY rls_user_blocks_select ON public.user_blocks
    FOR SELECT
    USING (
        blocker_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_block_check', true) = 'on'
    );

DROP POLICY IF EXISTS rls_user_blocks_write ON public.user_blocks;
CREATE POLICY rls_user_blocks_write ON public.user_blocks
    FOR ALL
    USING (
        blocker_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        blocker_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- user_reports (strictly append-only INSERT by reporter; zero ordinary SELECT/UPDATE/DELETE)
DROP POLICY IF EXISTS rls_user_reports_insert ON public.user_reports;
CREATE POLICY rls_user_reports_insert ON public.user_reports
    FOR INSERT
    WITH CHECK (
        reporter_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
    );

-- Scoped read gate on privacy_settings for server-side discovery & group_add_permission evaluation
DROP POLICY IF EXISTS rls_privacy_settings_service_eval ON public.privacy_settings;
CREATE POLICY rls_privacy_settings_service_eval ON public.privacy_settings
    FOR SELECT
    USING (
        auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_privacy_eval', true) = 'on'
    );

-- Extend user_profiles SELECT safely for contacts, pending request peers, blocks & opt-in discovery
DROP POLICY IF EXISTS rls_user_profiles_select ON public.user_profiles;
CREATE POLICY rls_user_profiles_select ON public.user_profiles
    FOR SELECT
    USING (
        auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR current_setting('app.allow_discovery_search', true) = 'on'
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

CONTACTS_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_privacy_settings_service_eval ON public.privacy_settings;
DROP POLICY IF EXISTS rls_user_reports_insert ON public.user_reports;
DROP POLICY IF EXISTS rls_user_blocks_write ON public.user_blocks;
DROP POLICY IF EXISTS rls_user_blocks_select ON public.user_blocks;
DROP POLICY IF EXISTS rls_contact_relationships_write ON public.contact_relationships;
DROP POLICY IF EXISTS rls_contact_relationships_select ON public.contact_relationships;
DROP POLICY IF EXISTS rls_contact_requests_participant ON public.contact_requests;
DROP POLICY IF EXISTS rls_contact_invitations_update ON public.contact_invitations;
DROP POLICY IF EXISTS rls_contact_invitations_insert ON public.contact_invitations;
DROP POLICY IF EXISTS rls_contact_invitations_select ON public.contact_invitations;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'contact_invitations',
        'contact_requests',
        'contact_relationships',
        'user_blocks',
        'user_reports'
    ]
    LOOP
        EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY;', tbl);
    END LOOP;
END
$$;
"""


def apply_contacts_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(CONTACTS_RLS_FORWARD_SQL)


def revert_contacts_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(CONTACTS_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0001_initial"),
        ("messaging", "0002_enable_messaging_postgresql_rls"),
    ]

    operations = [
        migrations.RunPython(apply_contacts_rls, reverse_code=revert_contacts_rls),
    ]
