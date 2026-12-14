"""Phase 10 PostgreSQL RLS policies & least-privilege grants for E2EE tables."""

from __future__ import annotations

from django.db import migrations

E2EE_RLS_FORWARD_SQL = """
-- Helper: authorized cross-user public key bundle check (zero global enumeration)
CREATE OR REPLACE FUNCTION public.can_lookup_user_e2ee_keys(target_uid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT
        target_uid = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        OR pg_catalog.current_setting('app.allow_e2ee_lookup', true) = 'on'
        OR EXISTS (
            SELECT 1
            FROM public.direct_conversations dc
            WHERE dc.status = 'active'
              AND (
                  (dc.participant_low_auth_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid AND dc.participant_high_auth_id = target_uid)
                  OR (dc.participant_high_auth_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid AND dc.participant_low_auth_id = target_uid)
              )
        )
        OR EXISTS (
            SELECT 1
            FROM public.group_participants me
            JOIN public.group_participants peer ON peer.group_id = me.group_id
            JOIN public.group_conversations g ON g.id = me.group_id
            WHERE g.is_deleted = FALSE
              AND me.user_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
              AND me.status = 'active'
              AND peer.user_auth_user_id = target_uid
              AND peer.status = 'active'
        );
$$;

REVOKE ALL ON FUNCTION public.can_lookup_user_e2ee_keys(UUID) FROM PUBLIC;

DO $$
DECLARE
    tbl TEXT;
    tables TEXT[] := ARRAY[
        'e2ee_device_keys',
        'e2ee_key_packages',
        'e2ee_mls_commits',
        'e2ee_mls_welcomes',
        'e2ee_peer_verifications',
        'e2ee_device_provisions',
        'e2ee_encrypted_backups',
        'audio_call_e2ee_keys'
    ];
BEGIN
    FOREACH tbl IN ARRAY tables LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY;', tbl);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY;', tbl);
        EXECUTE format('REVOKE ALL ON TABLE public.%I FROM PUBLIC;', tbl);
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM anon;', tbl);
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM authenticated;', tbl);
        END IF;
    END LOOP;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.can_lookup_user_e2ee_keys(UUID) FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.can_lookup_user_e2ee_keys(UUID) FROM authenticated;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.can_lookup_user_e2ee_keys(UUID) TO pmp_app_runtime;';
    END IF;
END
$$;

-- e2ee_device_keys
DROP POLICY IF EXISTS rls_e2ee_device_keys_select ON public.e2ee_device_keys;
CREATE POLICY rls_e2ee_device_keys_select ON public.e2ee_device_keys
    FOR SELECT
    USING (public.can_lookup_user_e2ee_keys(auth_user_id));

DROP POLICY IF EXISTS rls_e2ee_device_keys_write ON public.e2ee_device_keys;
CREATE POLICY rls_e2ee_device_keys_write ON public.e2ee_device_keys
    FOR ALL
    USING (auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid);

-- e2ee_key_packages (select via authorized conversation/group lookup; consume via allow_e2ee_lookup or owner)
DROP POLICY IF EXISTS rls_e2ee_kp_select ON public.e2ee_key_packages;
CREATE POLICY rls_e2ee_kp_select ON public.e2ee_key_packages
    FOR SELECT
    USING (public.can_lookup_user_e2ee_keys(auth_user_id));

DROP POLICY IF EXISTS rls_e2ee_kp_insert ON public.e2ee_key_packages;
CREATE POLICY rls_e2ee_kp_insert ON public.e2ee_key_packages
    FOR INSERT
    WITH CHECK (auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_e2ee_kp_update ON public.e2ee_key_packages;
CREATE POLICY rls_e2ee_kp_update ON public.e2ee_key_packages
    FOR UPDATE
    USING (
        auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        OR pg_catalog.current_setting('app.allow_e2ee_lookup', true) = 'on'
    )
    WITH CHECK (
        auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        OR pg_catalog.current_setting('app.allow_e2ee_lookup', true) = 'on'
    );

DROP POLICY IF EXISTS rls_e2ee_kp_delete ON public.e2ee_key_packages;
CREATE POLICY rls_e2ee_kp_delete ON public.e2ee_key_packages
    FOR DELETE
    USING (auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid);

-- e2ee_mls_commits (append-only per authorized conversation/group)
DROP POLICY IF EXISTS rls_e2ee_commits_select ON public.e2ee_mls_commits;
CREATE POLICY rls_e2ee_commits_select ON public.e2ee_mls_commits
    FOR SELECT
    USING (
        (
            target_type = 'direct_conversation'
            AND EXISTS (
                SELECT 1 FROM public.direct_conversations dc
                WHERE dc.id = direct_conversation_id
                  AND (
                      dc.participant_low_auth_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                      OR dc.participant_high_auth_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                  )
            )
        )
        OR (
            target_type = 'group'
            AND group_id IS NOT NULL
            AND public.is_active_group_member(group_id)
        )
    );

DROP POLICY IF EXISTS rls_e2ee_commits_insert ON public.e2ee_mls_commits;
CREATE POLICY rls_e2ee_commits_insert ON public.e2ee_mls_commits
    FOR INSERT
    WITH CHECK (
        sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        AND (
            (
                target_type = 'direct_conversation'
                AND EXISTS (
                    SELECT 1 FROM public.direct_conversations dc
                    WHERE dc.id = direct_conversation_id
                      AND (dc.participant_low_auth_id = sender_auth_user_id OR dc.participant_high_auth_id = sender_auth_user_id)
                )
            )
            OR (
                target_type = 'group'
                AND group_id IS NOT NULL
                AND public.is_active_group_member(group_id)
            )
        )
    );

-- e2ee_mls_welcomes (strictly scoped to intended recipient user/device; removed members denied group welcomes)
DROP POLICY IF EXISTS rls_e2ee_welcomes_select ON public.e2ee_mls_welcomes;
CREATE POLICY rls_e2ee_welcomes_select ON public.e2ee_mls_welcomes
    FOR SELECT
    USING (
        recipient_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        AND (
            target_type = 'direct_conversation'
            OR (group_id IS NOT NULL AND public.is_active_group_member(group_id))
        )
    );

DROP POLICY IF EXISTS rls_e2ee_welcomes_insert ON public.e2ee_mls_welcomes;
CREATE POLICY rls_e2ee_welcomes_insert ON public.e2ee_mls_welcomes
    FOR INSERT
    WITH CHECK (
        pg_catalog.current_setting('app.allow_e2ee_lookup', true) = 'on'
        OR EXISTS (
            SELECT 1 FROM public.e2ee_mls_commits c
            WHERE c.id = commit_id
              AND c.sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        )
    );

DROP POLICY IF EXISTS rls_e2ee_welcomes_update ON public.e2ee_mls_welcomes;
CREATE POLICY rls_e2ee_welcomes_update ON public.e2ee_mls_welcomes
    FOR UPDATE
    USING (recipient_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (recipient_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid);

-- e2ee_peer_verifications, e2ee_device_provisions, e2ee_encrypted_backups (strict owner-only)
DROP POLICY IF EXISTS rls_e2ee_peer_verif_owner ON public.e2ee_peer_verifications;
CREATE POLICY rls_e2ee_peer_verif_owner ON public.e2ee_peer_verifications
    FOR ALL
    USING (owner_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (owner_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_e2ee_prov_owner ON public.e2ee_device_provisions;
CREATE POLICY rls_e2ee_prov_owner ON public.e2ee_device_provisions
    FOR ALL
    USING (owner_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (owner_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid);

DROP POLICY IF EXISTS rls_e2ee_backup_owner ON public.e2ee_encrypted_backups;
CREATE POLICY rls_e2ee_backup_owner ON public.e2ee_encrypted_backups
    FOR ALL
    USING (auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid)
    WITH CHECK (auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid);

-- audio_call_e2ee_keys (append-only call media key envelopes)
DROP POLICY IF EXISTS rls_call_e2ee_keys_select ON public.audio_call_e2ee_keys;
CREATE POLICY rls_call_e2ee_keys_select ON public.audio_call_e2ee_keys
    FOR SELECT
    USING (
        public.can_access_audio_call(call_id)
        AND (
            recipient_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
            OR sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        )
    );

DROP POLICY IF EXISTS rls_call_e2ee_keys_insert ON public.audio_call_e2ee_keys;
CREATE POLICY rls_call_e2ee_keys_insert ON public.audio_call_e2ee_keys
    FOR INSERT
    WITH CHECK (
        sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        AND public.can_access_audio_call(call_id)
    );
"""

E2EE_RLS_REVERSE_SQL = """
DO $$
DECLARE
    tbl TEXT;
    tables TEXT[] := ARRAY[
        'audio_call_e2ee_keys',
        'e2ee_encrypted_backups',
        'e2ee_device_provisions',
        'e2ee_peer_verifications',
        'e2ee_mls_welcomes',
        'e2ee_mls_commits',
        'e2ee_key_packages',
        'e2ee_device_keys'
    ];
BEGIN
    FOREACH tbl IN ARRAY tables LOOP
        EXECUTE format('ALTER TABLE IF EXISTS public.%I DISABLE ROW LEVEL SECURITY;', tbl);
    END LOOP;
END
$$;
DROP FUNCTION IF EXISTS public.can_lookup_user_e2ee_keys(UUID);
"""


def _apply_forward(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(E2EE_RLS_FORWARD_SQL)


def _apply_reverse(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(E2EE_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("e2ee", "0001_initial"),
        ("calls", "0007_livekit_cleanup_rls_and_fn_hardening"),
        ("groups", "0002_enable_groups_postgresql_rls"),
    ]

    operations = [
        migrations.RunPython(_apply_forward, reverse_code=_apply_reverse),
    ]
