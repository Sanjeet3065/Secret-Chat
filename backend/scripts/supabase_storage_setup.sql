-- ============================================================================
-- Supabase Storage Private Bucket & Object RLS Configuration (Owner/DBA Step)
-- Execute in Supabase SQL Editor with Storage Owner privileges.
-- Ensures all media/attachment & group photo buckets remain STRICTLY PRIVATE:
--   - public = false
--   - direct client browsing/listing/upload/download via PostgREST or anon/authenticated JWT denied
--   - objects accessed exclusively via backend-minted short-lived Signed URLs
-- ============================================================================

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES
    (
        'private-media',
        'private-media',
        false,
        26214400,
        ARRAY[
            'image/jpeg',
            'image/png',
            'image/webp',
            'image/gif',
            'video/mp4',
            'video/webm',
            'video/quicktime',
            'application/pdf',
            'application/msword',
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            'application/vnd.ms-excel',
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'application/vnd.ms-powerpoint',
            'application/vnd.openxmlformats-officedocument.presentationml.presentation',
            'text/plain',
            'text/csv',
            'audio/mpeg',
            'audio/wav',
            'audio/mp4',
            'audio/ogg',
            'audio/webm'
        ]
    ),
    (
        'private-group-photos',
        'private-group-photos',
        false,
        5242880,
        ARRAY['image/jpeg', 'image/png', 'image/webp']
    )
ON CONFLICT (id) DO UPDATE
SET
    public = EXCLUDED.public,
    file_size_limit = EXCLUDED.file_size_limit,
    allowed_mime_types = EXCLUDED.allowed_mime_types;

-- Ensure RLS is active on storage.objects & direct client access is denied across private buckets
ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS pmp_deny_direct_client_media_select ON storage.objects;
CREATE POLICY pmp_deny_direct_client_media_select ON storage.objects
    FOR SELECT
    TO anon, authenticated
    USING (bucket_id NOT IN ('private-media', 'private-group-photos'));

DROP POLICY IF EXISTS pmp_deny_direct_client_media_insert ON storage.objects;
CREATE POLICY pmp_deny_direct_client_media_insert ON storage.objects
    FOR INSERT
    TO anon, authenticated
    WITH CHECK (bucket_id NOT IN ('private-media', 'private-group-photos'));

DROP POLICY IF EXISTS pmp_deny_direct_client_media_update ON storage.objects;
CREATE POLICY pmp_deny_direct_client_media_update ON storage.objects
    FOR UPDATE
    TO anon, authenticated
    USING (bucket_id NOT IN ('private-media', 'private-group-photos'))
    WITH CHECK (bucket_id NOT IN ('private-media', 'private-group-photos'));

DROP POLICY IF EXISTS pmp_deny_direct_client_media_delete ON storage.objects;
CREATE POLICY pmp_deny_direct_client_media_delete ON storage.objects
    FOR DELETE
    TO anon, authenticated
    USING (bucket_id NOT IN ('private-media', 'private-group-photos'));
