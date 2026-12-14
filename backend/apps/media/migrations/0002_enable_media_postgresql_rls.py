"""Enable PostgreSQL RLS on Phase 07 media_attachments table."""

from __future__ import annotations

from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps

MEDIA_RLS_FORWARD_SQL = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE public.media_attachments FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE public.media_attachments FROM authenticated;
    END IF;
    ALTER TABLE public.media_attachments ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.media_attachments FORCE ROW LEVEL SECURITY;
END
$$;

DROP POLICY IF EXISTS rls_media_attachments_select ON public.media_attachments;
CREATE POLICY rls_media_attachments_select ON public.media_attachments
    FOR SELECT
    USING (
        current_setting('app.allow_media_cleanup', true) = 'on'
        OR uploader_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR (
            direct_message_id IS NOT NULL
            AND direct_conversation_id IS NOT NULL
            AND EXISTS (
                SELECT 1
                FROM public.direct_conversations dc
                WHERE dc.id = media_attachments.direct_conversation_id
                  AND (
                      dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                      OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                  )
            )
        )
        OR (
            group_id IS NOT NULL
            AND (group_message_id IS NOT NULL OR target_type = 'group_photo')
            AND public.is_active_group_member(group_id)
        )
    );

DROP POLICY IF EXISTS rls_media_attachments_insert ON public.media_attachments;
CREATE POLICY rls_media_attachments_insert ON public.media_attachments
    FOR INSERT
    WITH CHECK (
        uploader_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND (
            (
                target_type = 'direct_conversation'
                AND direct_conversation_id IS NOT NULL
                AND EXISTS (
                    SELECT 1
                    FROM public.direct_conversations dc
                    WHERE dc.id = media_attachments.direct_conversation_id
                      AND (
                          dc.participant_low_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                          OR dc.participant_high_auth_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
                      )
                )
            )
            OR (
                target_type IN ('group', 'group_photo')
                AND group_id IS NOT NULL
                AND public.is_active_group_member(group_id)
            )
        )
    );

DROP POLICY IF EXISTS rls_media_attachments_update ON public.media_attachments;
CREATE POLICY rls_media_attachments_update ON public.media_attachments
    FOR UPDATE
    USING (
        current_setting('app.allow_media_cleanup', true) = 'on'
        OR uploader_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR (
            group_id IS NOT NULL
            AND public.is_active_group_admin(group_id)
        )
    )
    WITH CHECK (
        current_setting('app.allow_media_cleanup', true) = 'on'
        OR uploader_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        OR (
            group_id IS NOT NULL
            AND public.is_active_group_admin(group_id)
        )
    );

DROP POLICY IF EXISTS rls_media_attachments_delete ON public.media_attachments;
CREATE POLICY rls_media_attachments_delete ON public.media_attachments
    FOR DELETE
    USING (
        uploader_auth_user_id = NULLIF(current_setting('app.current_auth_user_id', true), '')::uuid
        AND direct_message_id IS NULL
        AND group_message_id IS NULL
    );
"""

MEDIA_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_media_attachments_delete ON public.media_attachments;
DROP POLICY IF EXISTS rls_media_attachments_update ON public.media_attachments;
DROP POLICY IF EXISTS rls_media_attachments_insert ON public.media_attachments;
DROP POLICY IF EXISTS rls_media_attachments_select ON public.media_attachments;
ALTER TABLE public.media_attachments DISABLE ROW LEVEL SECURITY;
"""


def apply_media_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(MEDIA_RLS_FORWARD_SQL)


def revert_media_rls(apps: StateApps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(MEDIA_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("media", "0001_initial"),
        ("groups", "0003_groupconversation_photo_attachment_and_more"),
    ]

    operations = [
        migrations.RunPython(apply_media_rls, reverse_code=revert_media_rls),
    ]
