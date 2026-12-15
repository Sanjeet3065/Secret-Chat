"""Extend user_profiles SELECT RLS strictly for active contact invitation creator lookup."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

INVITE_LOOKUP_PROFILE_RLS_FORWARD_SQL = """
DROP POLICY IF EXISTS rls_user_profiles_select ON public.user_profiles;
CREATE POLICY rls_user_profiles_select ON public.user_profiles
    FOR SELECT
    USING (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
        OR pg_catalog.current_setting('app.allow_discovery_search', true) = 'on'
        OR public.share_active_group_or_request(auth_user_id)
        OR EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE (
                dc.participant_low_auth_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND dc.participant_high_auth_id = user_profiles.auth_user_id
            ) OR (
                dc.participant_high_auth_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND dc.participant_low_auth_id = user_profiles.auth_user_id
            )
        )
        OR EXISTS (
            SELECT 1 FROM public.direct_conversation_authorizations authz
            WHERE authz.revoked_at IS NULL
              AND (
                  (
                      authz.user_low_auth_id = NULLIF(
                          pg_catalog.current_setting('app.current_auth_user_id', true), ''
                      )::uuid
                      AND authz.user_high_auth_id = user_profiles.auth_user_id
                  ) OR (
                      authz.user_high_auth_id = NULLIF(
                          pg_catalog.current_setting('app.current_auth_user_id', true), ''
                      )::uuid
                      AND authz.user_low_auth_id = user_profiles.auth_user_id
                  )
              )
        )
        OR EXISTS (
            SELECT 1 FROM public.contact_relationships cr
            WHERE cr.owner_auth_user_id = NULLIF(
                pg_catalog.current_setting('app.current_auth_user_id', true), ''
            )::uuid
              AND cr.contact_auth_user_id = user_profiles.auth_user_id
        )
        OR EXISTS (
            SELECT 1 FROM public.contact_requests creq
            WHERE (
                creq.requester_auth_user_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND creq.recipient_auth_user_id = user_profiles.auth_user_id
            ) OR (
                creq.recipient_auth_user_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND creq.requester_auth_user_id = user_profiles.auth_user_id
            )
        )
        OR EXISTS (
            SELECT 1 FROM public.user_blocks ub
            WHERE ub.blocker_auth_user_id = NULLIF(
                pg_catalog.current_setting('app.current_auth_user_id', true), ''
            )::uuid
              AND ub.blocked_auth_user_id = user_profiles.auth_user_id
        )
        OR (
            pg_catalog.current_setting('app.allow_invite_lookup', true) = 'on'
            AND EXISTS (
                SELECT 1
                FROM public.contact_invitations ci
                WHERE ci.creator_auth_user_id = user_profiles.auth_user_id
                  AND ci.revoked_at IS NULL
            )
        )
    );
"""

INVITE_LOOKUP_PROFILE_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_user_profiles_select ON public.user_profiles;
CREATE POLICY rls_user_profiles_select ON public.user_profiles
    FOR SELECT
    USING (
        auth_user_id = NULLIF(
            pg_catalog.current_setting('app.current_auth_user_id', true), ''
        )::uuid
        OR pg_catalog.current_setting('app.allow_discovery_search', true) = 'on'
        OR public.share_active_group_or_request(auth_user_id)
        OR EXISTS (
            SELECT 1 FROM public.direct_conversations dc
            WHERE (
                dc.participant_low_auth_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND dc.participant_high_auth_id = user_profiles.auth_user_id
            ) OR (
                dc.participant_high_auth_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND dc.participant_low_auth_id = user_profiles.auth_user_id
            )
        )
        OR EXISTS (
            SELECT 1 FROM public.direct_conversation_authorizations authz
            WHERE authz.revoked_at IS NULL
              AND (
                  (
                      authz.user_low_auth_id = NULLIF(
                          pg_catalog.current_setting('app.current_auth_user_id', true), ''
                      )::uuid
                      AND authz.user_high_auth_id = user_profiles.auth_user_id
                  ) OR (
                      authz.user_high_auth_id = NULLIF(
                          pg_catalog.current_setting('app.current_auth_user_id', true), ''
                      )::uuid
                      AND authz.user_low_auth_id = user_profiles.auth_user_id
                  )
              )
        )
        OR EXISTS (
            SELECT 1 FROM public.contact_relationships cr
            WHERE cr.owner_auth_user_id = NULLIF(
                pg_catalog.current_setting('app.current_auth_user_id', true), ''
            )::uuid
              AND cr.contact_auth_user_id = user_profiles.auth_user_id
        )
        OR EXISTS (
            SELECT 1 FROM public.contact_requests creq
            WHERE (
                creq.requester_auth_user_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND creq.recipient_auth_user_id = user_profiles.auth_user_id
            ) OR (
                creq.recipient_auth_user_id = NULLIF(
                    pg_catalog.current_setting('app.current_auth_user_id', true), ''
                )::uuid
                AND creq.requester_auth_user_id = user_profiles.auth_user_id
            )
        )
        OR EXISTS (
            SELECT 1 FROM public.user_blocks ub
            WHERE ub.blocker_auth_user_id = NULLIF(
                pg_catalog.current_setting('app.current_auth_user_id', true), ''
            )::uuid
              AND ub.blocked_auth_user_id = user_profiles.auth_user_id
        )
    );
"""


def apply_invite_lookup_profile_rls(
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
              AND tablename = 'user_profiles'
              AND policyname = 'rls_user_profiles_select';
            """
        )
        row = cursor.fetchone()
        qual = str(row[0]) if row and row[0] else ""
        if "allow_invite_lookup" in qual and "contact_invitations" in qual:
            # Already updated by migration-owner/DBA (e.g. least-privilege Supabase runtime).
            return
        cursor.execute(INVITE_LOOKUP_PROFILE_RLS_FORWARD_SQL)


def revert_invite_lookup_profile_rls(
    _apps: StateApps,
    schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(INVITE_LOOKUP_PROFILE_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0002_enable_contacts_postgresql_rls"),
        ("groups", "0002_enable_groups_postgresql_rls"),
    ]

    operations = [
        migrations.RunPython(
            apply_invite_lookup_profile_rls,
            reverse_code=revert_invite_lookup_profile_rls,
        ),
    ]
