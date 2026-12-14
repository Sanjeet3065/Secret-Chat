"""Phase 10 final acceptance PostgreSQL RLS hardening: eliminate custom-GUC cleanup bypass on audio_call_e2ee_keys."""

from __future__ import annotations

from django.db import migrations

FINAL_ACCEPTANCE_RLS_FORWARD_SQL = """
-- F-01: Eliminate freely settable `app.allow_call_cleanup` GUC from `audio_call_e2ee_keys`
-- authorization policies and replace with DB-state-enforced SECURITY DEFINER cleanup.

CREATE OR REPLACE FUNCTION public.is_active_call_participant_or_caller(p_call_id UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.audio_calls c
        WHERE c.id = p_call_id
          AND c.status NOT IN ('ended', 'rejected', 'cancelled', 'missed', 'failed')
          AND NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '') IS NOT NULL
          AND (
              (
                  c.call_scope = 'individual'
                  AND (
                      c.caller_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                      OR c.callee_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM public.call_participants cp_blocked
                      WHERE cp_blocked.call_id = c.id
                        AND cp_blocked.auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                        AND cp_blocked.state IN ('removed', 'declined', 'left', 'missed')
                  )
              )
              OR (
                  c.call_scope = 'group'
                  AND c.group_conversation_id IS NOT NULL
                  AND public.is_active_group_member(c.group_conversation_id)
                  AND EXISTS (
                      SELECT 1
                      FROM public.call_participants cp_active
                      WHERE cp_active.call_id = c.id
                        AND cp_active.auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                        AND cp_active.is_active = TRUE
                        AND cp_active.state NOT IN ('removed', 'declined', 'left', 'missed')
                  )
              )
          )
    );
$$;

CREATE OR REPLACE FUNCTION public.purge_inactive_call_e2ee_keys(
    p_call_id UUID,
    p_target_user_id UUID DEFAULT NULL
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_call_status TEXT;
    v_deleted INTEGER := 0;
BEGIN
    IF p_call_id IS NULL THEN
        RETURN 0;
    END IF;

    SELECT c.status INTO v_call_status
    FROM public.audio_calls c
    WHERE c.id = p_call_id;

    IF NOT FOUND THEN
        RETURN 0;
    END IF;

    IF p_target_user_id IS NULL THEN
        IF v_call_status IN ('ended', 'rejected', 'cancelled', 'missed', 'failed') THEN
            DELETE FROM public.audio_call_e2ee_keys WHERE call_id = p_call_id;
            GET DIAGNOSTICS v_deleted = ROW_COUNT;
        END IF;
        RETURN v_deleted;
    END IF;

    IF v_call_status IN ('ended', 'rejected', 'cancelled', 'missed', 'failed')
       OR NOT EXISTS (
           SELECT 1
           FROM public.call_participants cp
           WHERE cp.call_id = p_call_id
             AND cp.auth_user_id = p_target_user_id
             AND cp.is_active = TRUE
       )
    THEN
        DELETE FROM public.audio_call_e2ee_keys
        WHERE call_id = p_call_id
          AND (recipient_auth_user_id = p_target_user_id OR sender_auth_user_id = p_target_user_id);
        GET DIAGNOSTICS v_deleted = ROW_COUNT;
    END IF;

    RETURN v_deleted;
END;
$$;

ALTER TABLE public.audio_call_e2ee_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.audio_call_e2ee_keys FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS rls_call_e2ee_keys_select ON public.audio_call_e2ee_keys;
CREATE POLICY rls_call_e2ee_keys_select ON public.audio_call_e2ee_keys
    FOR SELECT
    USING (
        public.is_active_call_participant_or_caller(call_id)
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
        AND public.is_active_call_participant_or_caller(call_id)
    );

DROP POLICY IF EXISTS rls_call_e2ee_keys_update ON public.audio_call_e2ee_keys;
CREATE POLICY rls_call_e2ee_keys_update ON public.audio_call_e2ee_keys
    FOR UPDATE
    USING (
        public.is_active_call_participant_or_caller(call_id)
        AND sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
    )
    WITH CHECK (
        public.is_active_call_participant_or_caller(call_id)
        AND sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
    );

DROP POLICY IF EXISTS rls_call_e2ee_keys_delete ON public.audio_call_e2ee_keys;
CREATE POLICY rls_call_e2ee_keys_delete ON public.audio_call_e2ee_keys
    FOR DELETE
    USING (
        sender_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
        OR recipient_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
    );

REVOKE ALL ON FUNCTION public.is_active_call_participant_or_caller(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.purge_inactive_call_e2ee_keys(UUID, UUID) FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.is_active_call_participant_or_caller(UUID) FROM anon;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.purge_inactive_call_e2ee_keys(UUID, UUID) FROM anon;';
        EXECUTE 'REVOKE ALL ON TABLE public.audio_call_e2ee_keys FROM anon;';
        EXECUTE 'REVOKE ALL ON TABLE public.e2ee_mls_commits FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.is_active_call_participant_or_caller(UUID) FROM authenticated;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.purge_inactive_call_e2ee_keys(UUID, UUID) FROM authenticated;';
        EXECUTE 'REVOKE ALL ON TABLE public.audio_call_e2ee_keys FROM authenticated;';
        EXECUTE 'REVOKE ALL ON TABLE public.e2ee_mls_commits FROM authenticated;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.is_active_call_participant_or_caller(UUID) TO pmp_app_runtime;';
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.purge_inactive_call_e2ee_keys(UUID, UUID) TO pmp_app_runtime;';
        EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.audio_call_e2ee_keys TO pmp_app_runtime;';
        EXECUTE 'REVOKE UPDATE, DELETE ON TABLE public.e2ee_mls_commits FROM pmp_app_runtime;';
        EXECUTE 'GRANT SELECT, INSERT ON TABLE public.e2ee_mls_commits TO pmp_app_runtime;';
    END IF;
END
$$;
"""

FINAL_ACCEPTANCE_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_call_e2ee_keys_delete ON public.audio_call_e2ee_keys;
DROP POLICY IF EXISTS rls_call_e2ee_keys_update ON public.audio_call_e2ee_keys;
DROP POLICY IF EXISTS rls_call_e2ee_keys_insert ON public.audio_call_e2ee_keys;
DROP POLICY IF EXISTS rls_call_e2ee_keys_select ON public.audio_call_e2ee_keys;
DROP FUNCTION IF EXISTS public.purge_inactive_call_e2ee_keys(UUID, UUID);
DROP FUNCTION IF EXISTS public.is_active_call_participant_or_caller(UUID);
"""


def _apply_forward(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FINAL_ACCEPTANCE_RLS_FORWARD_SQL)


def _apply_reverse(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FINAL_ACCEPTANCE_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("e2ee", "0005_final_acceptance_schema"),
        ("e2ee", "0004_postgresql_rls_remediation"),
    ]

    operations = [
        migrations.RunPython(_apply_forward, reverse_code=_apply_reverse),
    ]
