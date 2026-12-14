"""Phase 09 final remediation: RLS on durable cleanup queue & SECURITY DEFINER hardening."""

from __future__ import annotations

from django.db import migrations

PHASE09_FINAL_RLS_FORWARD_SQL = """
-- 1. Durable LiveKit cleanup queue RLS (internal worker scope only)
ALTER TABLE public.call_pending_livekit_cleanups ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.call_pending_livekit_cleanups FORCE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.call_pending_livekit_cleanups FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON TABLE public.call_pending_livekit_cleanups FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON TABLE public.call_pending_livekit_cleanups FROM authenticated;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE ON TABLE public.call_pending_livekit_cleanups TO pmp_app_runtime;';
    END IF;
END
$$;

DROP POLICY IF EXISTS rls_pending_lk_cleanups_worker ON public.call_pending_livekit_cleanups;
CREATE POLICY rls_pending_lk_cleanups_worker ON public.call_pending_livekit_cleanups
    FOR ALL
    USING (pg_catalog.current_setting('app.allow_call_cleanup', true) = 'on')
    WITH CHECK (pg_catalog.current_setting('app.allow_call_cleanup', true) = 'on');

-- 2. Harden group & call SECURITY DEFINER helpers (immutable search_path, schema-qualified, active-group check)
CREATE OR REPLACE FUNCTION public.is_active_group_member(gid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.group_participants gp
        JOIN public.group_conversations g ON g.id = gp.group_id
        WHERE gp.group_id = gid
          AND g.is_deleted = FALSE
          AND gp.user_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
          AND gp.status = 'active'
    );
$$;

CREATE OR REPLACE FUNCTION public.is_active_group_admin(gid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.group_participants gp
        JOIN public.group_conversations g ON g.id = gp.group_id
        WHERE gp.group_id = gid
          AND g.is_deleted = FALSE
          AND gp.user_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
          AND gp.status = 'active'
          AND gp.role = 'admin'
    );
$$;

CREATE OR REPLACE FUNCTION public.share_active_group_or_request(peer_uid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.group_participants me
        JOIN public.group_participants peer ON me.group_id = peer.group_id
        JOIN public.group_conversations g ON g.id = me.group_id
        WHERE g.is_deleted = FALSE
          AND me.user_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
          AND me.status = 'active'
          AND peer.user_auth_user_id = peer_uid
          AND peer.status = 'active'
    )
    OR EXISTS (
        SELECT 1
        FROM public.group_join_requests req
        JOIN public.group_participants adm ON req.group_id = adm.group_id
        JOIN public.group_conversations g ON g.id = req.group_id
        WHERE g.is_deleted = FALSE
          AND req.requester_auth_user_id = peer_uid
          AND adm.user_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
          AND adm.status = 'active'
          AND adm.role = 'admin'
    );
$$;

CREATE OR REPLACE FUNCTION public.can_access_audio_call(cid UUID)
RETURNS BOOLEAN
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM public.audio_calls c
        WHERE c.id = cid
          AND (
              pg_catalog.current_setting('app.allow_call_cleanup', true) = 'on'
              OR pg_catalog.current_setting('app.allow_call_webhook', true) = 'on'
              OR (
                  c.call_scope = 'individual'
                  AND (
                      c.caller_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                      OR c.callee_auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                      OR EXISTS (
                          SELECT 1
                          FROM public.call_participants cp
                          WHERE cp.call_id = c.id
                            AND cp.auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                      )
                  )
              )
              OR (
                  c.call_scope = 'group'
                  AND c.group_conversation_id IS NOT NULL
                  AND public.is_active_group_member(c.group_conversation_id)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM public.call_participants cp_rem
                      WHERE cp_rem.call_id = c.id
                        AND cp_rem.auth_user_id = NULLIF(pg_catalog.current_setting('app.current_auth_user_id', true), '')::uuid
                        AND cp_rem.state = 'removed'
                  )
              )
          )
    );
$$;

-- 3. Explicit PUBLIC/anon/authenticated FUNCTION EXECUTE revokes & least-privilege runtime grants
REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.is_active_group_member(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.is_active_group_admin(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.share_active_group_or_request(UUID) FROM PUBLIC;

DO $$
BEGIN
    BEGIN
        EXECUTE 'REVOKE CREATE ON SCHEMA public FROM PUBLIC;';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL;
    END;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM anon;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.is_active_group_member(UUID) FROM anon;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.is_active_group_admin(UUID) FROM anon;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.share_active_group_or_request(UUID) FROM anon;';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM authenticated;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.is_active_group_member(UUID) FROM authenticated;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.is_active_group_admin(UUID) FROM authenticated;';
        EXECUTE 'REVOKE ALL ON FUNCTION public.share_active_group_or_request(UUID) FROM authenticated;';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        EXECUTE 'REVOKE CREATE ON SCHEMA public FROM pmp_app_runtime;';
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.can_access_audio_call(UUID) TO pmp_app_runtime;';
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.is_active_group_member(UUID) TO pmp_app_runtime;';
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.is_active_group_admin(UUID) TO pmp_app_runtime;';
        EXECUTE 'GRANT EXECUTE ON FUNCTION public.share_active_group_or_request(UUID) TO pmp_app_runtime;';
    END IF;
END
$$;
"""

PHASE09_FINAL_RLS_REVERSE_SQL = """
DROP POLICY IF EXISTS rls_pending_lk_cleanups_worker ON public.call_pending_livekit_cleanups;
ALTER TABLE IF EXISTS public.call_pending_livekit_cleanups DISABLE ROW LEVEL SECURITY;
"""


def _apply_forward(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(PHASE09_FINAL_RLS_FORWARD_SQL)


def _apply_reverse(apps, schema_editor) -> None:
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(PHASE09_FINAL_RLS_REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("calls", "0006_livekitpendingcleanup"),
        ("groups", "0002_enable_groups_postgresql_rls"),
    ]

    operations = [
        migrations.RunPython(_apply_forward, reverse_code=_apply_reverse),
    ]
