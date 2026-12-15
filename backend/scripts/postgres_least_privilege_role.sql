-- ============================================================================
-- Supabase PostgreSQL Least-Privilege Runtime Role Setup (Owner/DBA Step)
-- Run with migration-owner privileges (e.g. `postgres`) AFTER running Django
-- migrations so Django runtime connections enforce RLS via NOBYPASSRLS.
-- Replace `<STRONG_GENERATED_PASSWORD>` before running in Supabase SQL Editor.
-- ============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pmp_app_runtime') THEN
        CREATE ROLE pmp_app_runtime
            WITH LOGIN
            PASSWORD '<STRONG_GENERATED_PASSWORD>'
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOREPLICATION
            NOBYPASSRLS;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO pmp_app_runtime;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.user_profiles,
    public.private_identity_mappings,
    public.privacy_settings,
    public.user_devices,
    public.user_sessions,
    public.direct_conversation_authorizations,
    public.direct_conversations,
    public.conversation_participants,
    public.message_user_hides,
    public.message_receipts,
    public.message_reactions,
    public.contact_invitations,
    public.contact_requests,
    public.contact_relationships,
    public.user_blocks,
    public.group_conversations,
    public.group_participants,
    public.group_invitations,
    public.group_join_requests,
    public.group_message_user_hides,
    public.group_message_receipts,
    public.group_message_reactions,
    public.media_attachments
TO pmp_app_runtime;

GRANT SELECT, INSERT, UPDATE ON TABLE
    public.direct_messages,
    public.group_messages
TO pmp_app_runtime;

GRANT SELECT, INSERT, UPDATE ON TABLE
    public.audio_calls,
    public.call_participants
TO pmp_app_runtime;

GRANT SELECT, INSERT ON TABLE
    public.audit_events
TO pmp_app_runtime;

GRANT SELECT, INSERT ON TABLE
    public.group_membership_audit_events
TO pmp_app_runtime;

GRANT SELECT, INSERT ON TABLE
    public.call_events
TO pmp_app_runtime;

GRANT INSERT ON TABLE
    public.user_reports
TO pmp_app_runtime;

-- Django metadata/session/admin tables if hosted on the same DB without superuser bypass
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.django_migrations,
    public.django_content_type,
    public.django_session
TO pmp_app_runtime;

REVOKE ALL ON TABLE
    public.django_migrations,
    public.django_content_type,
    public.django_session
FROM PUBLIC;

DO $$
DECLARE
    meta_tbl TEXT;
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON TABLE public.django_migrations, public.django_content_type, public.django_session FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON TABLE public.django_migrations, public.django_content_type, public.django_session FROM authenticated;';
    END IF;
    FOREACH meta_tbl IN ARRAY ARRAY['django_migrations', 'django_content_type', 'django_session'] LOOP
        EXECUTE format('DROP POLICY IF EXISTS rls_django_meta_runtime ON public.%I;', meta_tbl);
        EXECUTE format(
            'CREATE POLICY rls_django_meta_runtime ON public.%I FOR ALL TO pmp_app_runtime USING (true) WITH CHECK (true);',
            meta_tbl
        );
    END LOOP;
END
$$;

REVOKE ALL ON SCHEMA auth FROM pmp_app_runtime;


-- Phase 09 Final Remediation: durable LiveKit cleanup table & SECURITY DEFINER function grants
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM pmp_app_runtime;

GRANT SELECT, INSERT, UPDATE ON TABLE
    public.call_pending_livekit_cleanups
TO pmp_app_runtime;

REVOKE ALL ON FUNCTION public.can_access_audio_call(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.is_active_group_member(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.is_active_group_admin(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.share_active_group_or_request(UUID) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.can_access_audio_call(UUID) TO pmp_app_runtime;
GRANT EXECUTE ON FUNCTION public.is_active_group_member(UUID) TO pmp_app_runtime;
GRANT EXECUTE ON FUNCTION public.is_active_group_admin(UUID) TO pmp_app_runtime;
GRANT EXECUTE ON FUNCTION public.share_active_group_or_request(UUID) TO pmp_app_runtime;


-- Phase 10 E2EE Tables & Helper Function Least-Privilege Grants
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    public.e2ee_device_keys,
    public.e2ee_key_packages,
    public.e2ee_peer_verifications,
    public.e2ee_device_provisions,
    public.e2ee_encrypted_backups,
    public.audio_call_e2ee_keys
TO pmp_app_runtime;

GRANT SELECT, INSERT, UPDATE ON TABLE
    public.e2ee_mls_welcomes
TO pmp_app_runtime;

GRANT SELECT, INSERT ON TABLE
    public.e2ee_mls_commits
TO pmp_app_runtime;

REVOKE ALL ON FUNCTION public.can_lookup_user_e2ee_keys(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.can_lookup_user_e2ee_keys(UUID) TO pmp_app_runtime;

-- Phase 10 Final Security Acceptance: non-GUC-bypassable call SFrame helper & cleanup grants
REVOKE ALL ON FUNCTION public.is_active_call_participant_or_caller(UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.purge_inactive_call_e2ee_keys(UUID, UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.is_active_call_participant_or_caller(UUID) TO pmp_app_runtime;
GRANT EXECUTE ON FUNCTION public.purge_inactive_call_e2ee_keys(UUID, UUID) TO pmp_app_runtime;

REVOKE ALL ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) FROM anon;';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) FROM authenticated;';
    END IF;
END
$$;
GRANT EXECUTE ON FUNCTION public.upsert_private_identity_mapping_safe(UUID, BYTEA) TO pmp_app_runtime;
