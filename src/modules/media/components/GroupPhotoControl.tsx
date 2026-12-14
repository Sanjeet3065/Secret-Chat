import { useEffect, useRef, useState, type ChangeEvent } from 'react'
import { Camera, ImageOff, Loader2, Trash2, Users } from 'lucide-react'
import { backendApi } from '../../../lib/apiClient'
import { Button } from '../../../components/ui/Button'
import { getApiErrorMessage } from '../../chats/utils'
import { formatFileSize, validateMediaFile } from '../types'
import { performAuthorizedMediaUpload } from '../uploadManager'

export interface GroupPhotoAvatarProps {
  groupId: string
  groupName: string
  hasPhoto?: boolean
  photoUpdatedAt?: string | null
  size?: 'sm' | 'md' | 'lg'
}

const AVATAR_SIZE_CLASS: Record<'sm' | 'md' | 'lg', string> = {
  sm: 'h-9 w-9 text-xs',
  md: 'h-10 w-10 text-sm',
  lg: 'h-16 w-16 text-lg',
}

export function GroupPhotoAvatar({
  groupId,
  groupName,
  hasPhoto = false,
  photoUpdatedAt,
  size = 'md',
}: GroupPhotoAvatarProps) {
  const [loadedState, setLoadedState] = useState<{
    key: string
    url: string | null
  }>({ key: '', url: null })

  const cacheKey = `${groupId}:${photoUpdatedAt ?? ''}`

  useEffect(() => {
    if (!hasPhoto) return
    let active = true
    const controller = new AbortController()
    backendApi
      .getGroupPhotoUrl(groupId, 'thumbnail', controller.signal)
      .then((res) => {
        if (!active) return
        setLoadedState({ key: cacheKey, url: res.url })
      })
      .catch(() => {
        if (!active || controller.signal.aborted) return
        setLoadedState({ key: cacheKey, url: null })
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [cacheKey, groupId, hasPhoto])

  const activeUrl = hasPhoto && loadedState.key === cacheKey ? loadedState.url : null

  return (
    <div
      className={`${AVATAR_SIZE_CLASS[size]} rounded-full border border-hairline bg-subtle text-ink-secondary flex items-center justify-center shrink-0 overflow-hidden font-semibold`}
    >
      {activeUrl ? (
        <img src={activeUrl} alt={`${groupName} photo`} className="h-full w-full object-cover" />
      ) : (
        <Users className="h-4 w-4" aria-hidden="true" />
      )}
    </div>
  )
}

export interface GroupPhotoSettingsSectionProps {
  groupId: string
  groupName: string
  hasPhoto: boolean
  photoUpdatedAt: string | null
  canEdit: boolean
  onPhotoChanged: (next: {
    has_photo: boolean
    photo_attachment_id: string | null
    photo_updated_at: string | null
  }) => void
}

export function GroupPhotoSettingsSection({
  groupId,
  groupName,
  hasPhoto,
  photoUpdatedAt,
  canEdit,
  onPhotoChanged,
}: GroupPhotoSettingsSectionProps) {
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [stagedFile, setStagedFile] = useState<{
    file: File
    filename: string
    mimeType: string
    previewUrl: string
  } | null>(null)
  const [uploading, setUploading] = useState(false)
  const [progress, setProgress] = useState(0)
  const [removing, setRemoving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    return () => {
      if (stagedFile?.previewUrl) {
        URL.revokeObjectURL(stagedFile.previewUrl)
      }
    }
  }, [stagedFile])

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    setError(null)
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return

    const validated = validateMediaFile(file, 'group_photo')
    if (!validated.ok) {
      setError(validated.error)
      return
    }
    const previewUrl =
      typeof URL.createObjectURL === 'function' ? URL.createObjectURL(file) : ''
    setStagedFile({
      file,
      filename: validated.filename,
      mimeType: validated.mimeType,
      previewUrl,
    })
  }

  const handleSavePhoto = async () => {
    if (!stagedFile) return
    setUploading(true)
    setProgress(0)
    setError(null)
    try {
      const att = await performAuthorizedMediaUpload({
        targetType: 'group_photo',
        targetId: groupId,
        category: 'group_photo',
        file: stagedFile.file,
        filename: stagedFile.filename,
        mimeType: stagedFile.mimeType,
        clientUploadId: `gp-${groupId}-${Date.now()}`,
        onProgress: (pct) => setProgress(pct),
      })
      setStagedFile(null)
      onPhotoChanged({
        has_photo: true,
        photo_attachment_id: att.id,
        photo_updated_at: att.ready_at ?? new Date().toISOString(),
      })
    } catch (err) {
      setError(getApiErrorMessage(err, 'Unable to upload group photo.'))
    } finally {
      setUploading(false)
    }
  }

  const handleRemovePhoto = async () => {
    setRemoving(true)
    setError(null)
    try {
      await backendApi.removeGroupPhoto(groupId)
      setStagedFile(null)
      onPhotoChanged({
        has_photo: false,
        photo_attachment_id: null,
        photo_updated_at: new Date().toISOString(),
      })
    } catch (err) {
      setError(getApiErrorMessage(err, 'Unable to remove group photo.'))
    } finally {
      setRemoving(false)
    }
  }

  return (
    <div className="rounded-[var(--radius-md)] border border-hairline bg-subtle p-3 space-y-3">
      <div className="flex items-center gap-3">
        {stagedFile?.previewUrl ? (
          <img
            src={stagedFile.previewUrl}
            alt="Selected group photo preview"
            className="h-16 w-16 rounded-full object-cover border border-hairline shrink-0"
          />
        ) : (
          <GroupPhotoAvatar
            groupId={groupId}
            groupName={groupName}
            hasPhoto={hasPhoto}
            photoUpdatedAt={photoUpdatedAt}
            size="lg"
          />
        )}

        <div className="min-w-0 flex-1 space-y-1">
          <p className="text-xs font-semibold text-ink-primary">Group photo</p>
          <p className="text-[11px] text-ink-muted leading-relaxed">
            Stored privately for active group members only. JPG, PNG, or WebP up to 5 MB (EXIF stripped).
          </p>
        </div>
      </div>

      {canEdit && (
        <div className="space-y-2">
          <input
            ref={fileInputRef}
            type="file"
            accept="image/jpeg,image/png,image/webp"
            aria-label="Choose group photo image"
            tabIndex={-1}
            className="hidden"
            data-testid="group-photo-input"
            onChange={handleFileChange}
          />

          {stagedFile ? (
            <div className="space-y-2 rounded-[var(--radius-sm)] border border-hairline bg-surface p-2.5">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="font-medium text-ink-primary truncate">
                  Preview: {stagedFile.filename}
                </span>
                <span className="text-ink-muted tabular-nums-strict shrink-0">
                  {formatFileSize(stagedFile.file.size)}
                </span>
              </div>
              {uploading && (
                <progress
                  aria-label="Group photo upload progress"
                  value={progress}
                  max={100}
                  className="pmp-progress h-1.5 w-full overflow-hidden rounded-full"
                />
              )}
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  variant="primary"
                  loading={uploading}
                  onClick={() => {
                    void handleSavePhoto()
                  }}
                >
                  {uploading ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin mr-1" aria-hidden="true" />
                      Saving...
                    </>
                  ) : (
                    'Save group photo'
                  )}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={uploading}
                  onClick={() => setStagedFile(null)}
                >
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={removing}
                onClick={() => fileInputRef.current?.click()}
                leftIcon={<Camera className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                {hasPhoto ? 'Replace photo' : 'Upload photo'}
              </Button>
              {hasPhoto && (
                <Button
                  size="sm"
                  variant="ghost"
                  loading={removing}
                  onClick={() => {
                    void handleRemovePhoto()
                  }}
                  leftIcon={
                    hasPhoto ? (
                      <Trash2 className="h-3.5 w-3.5 text-danger" aria-hidden="true" />
                    ) : (
                      <ImageOff className="h-3.5 w-3.5" aria-hidden="true" />
                    )
                  }
                >
                  Remove photo
                </Button>
              )}
            </div>
          )}
        </div>
      )}

      {error && (
        <p role="alert" className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  )
}
