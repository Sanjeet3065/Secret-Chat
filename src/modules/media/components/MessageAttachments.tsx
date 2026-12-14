import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Download,
  FileText,
  Film,
  Loader2,
  Maximize2,
  Mic,
  Music,
  ShieldAlert,
} from 'lucide-react'
import { backendApi, type MediaAttachmentDto } from '../../../lib/apiClient'
import { Badge } from '../../../components/ui/Badge'
import { Button } from '../../../components/ui/Button'
import { Dialog } from '../../../components/ui/Dialog'
import { formatFileSize, formatMediaDuration } from '../types'
import { triggerSignedAttachmentDownload } from '../uploadManager'
import { decryptAttachmentClientSide } from '../../e2ee/webCryptoHelpers'
import type { EncryptedAttachmentKeyMeta } from '../../e2ee/types'

export interface MessageAttachmentsProps {
  attachments: MediaAttachmentDto[]
  isFromSelf?: boolean
  encryptedMetaById?: Record<string, EncryptedAttachmentKeyMeta>
}

const SPEED_OPTIONS = [1, 1.25, 1.5, 2] as const

interface SignedCacheEntry {
  url: string
  expiresAtMs: number
}

export function MessageAttachments({
  attachments,
  isFromSelf = false,
  encryptedMetaById,
}: MessageAttachmentsProps) {
  const [thumbUrls, setThumbUrls] = useState<Record<string, SignedCacheEntry>>({})
  const [mediaUrls, setMediaUrls] = useState<Record<string, SignedCacheEntry>>({})
  const [urlErrors, setUrlErrors] = useState<Record<string, string>>({})
  const [loadingMediaIds, setLoadingMediaIds] = useState<Record<string, boolean>>({})
  const [downloadingId, setDownloadingId] = useState<string | null>(null)
  const [downloadError, setDownloadError] = useState<string | null>(null)

  const [lightboxAtt, setLightboxAtt] = useState<MediaAttachmentDto | null>(null)
  const [lightboxUrl, setLightboxUrl] = useState<string | null>(null)
  const [lightboxLoading, setLightboxLoading] = useState(false)

  const [speedByAtt, setSpeedByAtt] = useState<Record<string, number>>({})
  const audioRefs = useRef<Record<string, HTMLAudioElement | null>>({})
  const createdBlobUrlsRef = useRef<Set<string>>(new Set())

  useEffect(() => {
    const urlsRef = createdBlobUrlsRef.current
    return () => {
      for (const objUrl of urlsRef) {
        if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
          URL.revokeObjectURL(objUrl)
        }
      }
      urlsRef.clear()
    }
  }, [])

  const resolveAttachmentMediaUrl = useCallback(
    async (
      att: MediaAttachmentDto,
      variant: 'original' | 'thumbnail',
      signal?: AbortSignal,
    ): Promise<SignedCacheEntry> => {
      const res = signal
        ? await backendApi.getMediaDownloadUrl(att.id, { variant }, signal)
        : await backendApi.getMediaDownloadUrl(att.id, { variant })
      if (att.encryption_scheme === 'client_e2ee_aes_gcm') {
        const meta = encryptedMetaById?.[att.id]
        if (!meta) {
          throw new Error('Encrypted attachment key unavailable on this device.')
        }
        const ivB64 =
          variant === 'thumbnail' && meta.thumbIvB64 ? meta.thumbIvB64 : meta.blobIvB64
        const blobResp = await fetch(res.url, { signal })
        if (!blobResp.ok) {
          throw new Error('Failed to fetch encrypted media blob.')
        }
        const cipherBytes = new Uint8Array(await blobResp.arrayBuffer())
        const plainBytes = await decryptAttachmentClientSide({
          ciphertextBytes: cipherBytes,
          cekB64: meta.cekB64,
          ivB64,
          expectedSha256: variant === 'original' ? meta.ciphertextSha256 : undefined,
        })
        const outMime = variant === 'thumbnail' ? 'image/webp' : meta.mimeType
        const objUrl = URL.createObjectURL(new Blob([plainBytes], { type: outMime }))
        createdBlobUrlsRef.current.add(objUrl)
        return {
          url: objUrl,
          expiresAtMs: Date.now() + 60 * 60 * 1000,
        }
      }
      return {
        url: res.url,
        expiresAtMs: Date.now() + Math.max(15, res.expires_in - 10) * 1000,
      }
    },
    [encryptedMetaById],
  )

  useEffect(() => {
    let active = true
    const controller = new AbortController()

    const preloadTargets = attachments.filter((att) => {
      if (att.status !== 'ready') return false
      if (att.encryption_scheme === 'client_e2ee_aes_gcm' && !encryptedMetaById?.[att.id]) {
        return false
      }
      if (att.media_category === 'image') {
        return !thumbUrls[att.id]
      }
      if (att.media_category === 'voice' || att.media_category === 'audio') {
        return !mediaUrls[att.id]
      }
      return false
    })

    for (const att of preloadTargets) {
      const variant =
        att.media_category === 'image' && att.has_thumbnail ? 'thumbnail' : 'original'
      resolveAttachmentMediaUrl(att, variant, controller.signal)
        .then((entry) => {
          if (!active) return
          if (att.media_category === 'image') {
            setThumbUrls((prev) => ({ ...prev, [att.id]: entry }))
          } else {
            setMediaUrls((prev) => ({ ...prev, [att.id]: entry }))
          }
        })
        .catch(() => {
          if (!active || controller.signal.aborted) return
          setUrlErrors((prev) => ({
            ...prev,
            [att.id]: 'Media preview unavailable.',
          }))
        })
    }

    return () => {
      active = false
      controller.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attachments, encryptedMetaById])

  const loadOriginalPlaybackUrl = useCallback(
    async (att: MediaAttachmentDto) => {
      setLoadingMediaIds((prev) => ({ ...prev, [att.id]: true }))
      setUrlErrors((prev) => {
        const next = { ...prev }
        delete next[att.id]
        return next
      })
      try {
        const entry = await resolveAttachmentMediaUrl(att, 'original')
        setMediaUrls((prev) => ({ ...prev, [att.id]: entry }))
        return entry.url
      } catch {
        setUrlErrors((prev) => ({
          ...prev,
          [att.id]: 'Unable to load authorized media stream.',
        }))
        return null
      } finally {
        setLoadingMediaIds((prev) => ({ ...prev, [att.id]: false }))
      }
    },
    [resolveAttachmentMediaUrl],
  )

  const openImageViewer = async (att: MediaAttachmentDto) => {
    setLightboxAtt(att)
    setLightboxUrl(null)
    setLightboxLoading(true)
    try {
      const entry = await resolveAttachmentMediaUrl(att, 'original')
      setLightboxUrl(entry.url)
    } catch {
      setLightboxUrl(null)
    } finally {
      setLightboxLoading(false)
    }
  }

  const handleDownload = async (att: MediaAttachmentDto) => {
    setDownloadError(null)
    setDownloadingId(att.id)
    const meta = encryptedMetaById?.[att.id]
    const displayFilename = meta?.filename ?? att.original_filename
    try {
      await triggerSignedAttachmentDownload(att.id, displayFilename, meta)
    } catch {
      setDownloadError(`Could not download "${displayFilename}".`)
    } finally {
      setDownloadingId(null)
    }
  }

  const cyclePlaybackSpeed = (attId: string) => {
    const curr = speedByAtt[attId] ?? 1
    const idx = SPEED_OPTIONS.indexOf(curr as (typeof SPEED_OPTIONS)[number])
    const next: number = SPEED_OPTIONS[(idx + 1) % SPEED_OPTIONS.length] ?? 1
    setSpeedByAtt((prev) => ({ ...prev, [attId]: next }))
    const audioEl = audioRefs.current[attId]
    if (audioEl) {
      audioEl.playbackRate = next
    }
  }

  if (attachments.length === 0) return null

  const cardSurface = isFromSelf
    ? 'bg-surface border-accent/25 text-ink-primary'
    : 'bg-surface border-hairline text-ink-primary'

  const mutedText = 'text-ink-muted'

  return (
    <div className="mt-2 space-y-2 max-w-full">
      {attachments.map((att) => {
        if (att.status === 'pending_scan') {
          return (
            <div
              key={att.id}
              className={`flex items-center gap-2 rounded-[var(--radius-md)] border px-3 py-2 text-xs ${cardSurface}`}
            >
              <ShieldAlert className="h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
              <span className="truncate">
                Security scan pending for {att.original_filename}
              </span>
            </div>
          )
        }

        if (
          att.status === 'rejected' ||
          att.status === 'failed' ||
          att.status === 'expired' ||
          att.status === 'deleted'
        ) {
          return (
            <div
              key={att.id}
              className={`flex items-center gap-2 rounded-[var(--radius-md)] border px-3 py-2 text-xs italic ${cardSurface}`}
            >
              <ShieldAlert className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="truncate">
                Attachment unavailable ({att.failure_reason || att.status})
              </span>
            </div>
          )
        }

        if (att.media_category === 'image') {
          const src = thumbUrls[att.id]?.url
          return (
            <div
              key={att.id}
              className={`rounded-[var(--radius-md)] border overflow-hidden ${cardSurface}`}
            >
              <div className="relative bg-subtle min-h-[120px] flex items-center justify-center">
                {src ? (
                  <button
                    type="button"
                    onClick={() => {
                      void openImageViewer(att)
                    }}
                    aria-label={`View full image ${att.original_filename}`}
                    className="block w-full focus:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                  >
                    <img
                      src={src}
                      alt={att.original_filename}
                      loading="lazy"
                      className="max-h-64 w-full object-cover"
                    />
                  </button>
                ) : (
                  <div className="px-4 py-6 text-xs text-ink-muted flex items-center gap-2">
                    {urlErrors[att.id] ? (
                      <span>{urlErrors[att.id]}</span>
                    ) : (
                      <>
                        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                        <span>Loading preview...</span>
                      </>
                    )}
                  </div>
                )}
              </div>
              <div className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-xs">
                <div className="min-w-0">
                  <p className="truncate font-medium">{att.original_filename}</p>
                  <p className={`text-[11px] tabular-nums-strict ${mutedText}`}>
                    {formatFileSize(att.size_bytes)}
                    {att.width && att.height ? ` • ${att.width}×${att.height}` : ''}
                  </p>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={`Open full size ${att.original_filename}`}
                    onClick={() => {
                      void openImageViewer(att)
                    }}
                  >
                    <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={downloadingId === att.id}
                    aria-label={`Download ${att.original_filename}`}
                    onClick={() => {
                      void handleDownload(att)
                    }}
                  >
                    <Download className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                </div>
              </div>
            </div>
          )
        }

        if (att.media_category === 'video_attachment') {
          const videoUrl = mediaUrls[att.id]?.url
          const isLoading = Boolean(loadingMediaIds[att.id])
          return (
            <div
              key={att.id}
              className={`rounded-[var(--radius-md)] border p-2.5 space-y-2 ${cardSurface}`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <Film className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <div className="min-w-0">
                    <p className="text-xs font-medium truncate">{att.original_filename}</p>
                    <p className={`text-[11px] tabular-nums-strict ${mutedText}`}>
                      Video file • {formatFileSize(att.size_bytes)}
                      {att.duration_ms ? ` • ${formatMediaDuration(att.duration_ms)}` : ''}
                    </p>
                  </div>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  loading={downloadingId === att.id}
                  onClick={() => {
                    void handleDownload(att)
                  }}
                  leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
                >
                  Save
                </Button>
              </div>
              {videoUrl ? (
                <video
                  controls
                  preload="metadata"
                  src={videoUrl}
                  aria-label={`Video attachment ${att.original_filename}`}
                  className="w-full max-h-60 rounded-[var(--radius-sm)] bg-black"
                />
              ) : (
                <div className="flex items-center justify-between gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={isLoading}
                    onClick={() => {
                      void loadOriginalPlaybackUrl(att)
                    }}
                  >
                    Load video player
                  </Button>
                  {urlErrors[att.id] && (
                    <span className="text-xs text-danger">{urlErrors[att.id]}</span>
                  )}
                </div>
              )}
            </div>
          )
        }

        if (att.media_category === 'voice' || att.media_category === 'audio') {
          const src = mediaUrls[att.id]?.url
          const speed = speedByAtt[att.id] ?? 1
          const AudioIcon = att.media_category === 'voice' ? Mic : Music
          return (
            <div
              key={att.id}
              className={`rounded-[var(--radius-md)] border p-2.5 space-y-2 ${cardSurface}`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <AudioIcon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <div className="min-w-0">
                    <p className="text-xs font-medium truncate">
                      {att.media_category === 'voice' ? 'Voice message' : att.original_filename}
                    </p>
                    <p className={`text-[11px] tabular-nums-strict ${mutedText}`}>
                      {att.duration_ms ? `${formatMediaDuration(att.duration_ms)} • ` : ''}
                      {formatFileSize(att.size_bytes)}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <Button
                    size="sm"
                    variant="secondary"
                    aria-label={`Playback speed ${speed}x for ${att.original_filename}`}
                    onClick={() => cyclePlaybackSpeed(att.id)}
                  >
                    {speed}x
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={downloadingId === att.id}
                    aria-label={`Download ${att.original_filename}`}
                    onClick={() => {
                      void handleDownload(att)
                    }}
                  >
                    <Download className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                </div>
              </div>
              {src ? (
                <audio
                  ref={(el) => {
                    audioRefs.current[att.id] = el
                    if (el) el.playbackRate = speed
                  }}
                  controls
                  preload="metadata"
                  src={src}
                  aria-label={
                    att.media_category === 'voice'
                      ? 'Voice message player'
                      : `Audio player for ${att.original_filename}`
                  }
                  className="w-full h-9"
                />
              ) : (
                <div className="text-xs flex items-center gap-2">
                  {urlErrors[att.id] ? (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        void loadOriginalPlaybackUrl(att)
                      }}
                    >
                      Retry audio
                    </Button>
                  ) : (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                      <span>Preparing audio...</span>
                    </>
                  )}
                </div>
              )}
            </div>
          )
        }

        // PDF & Office/Text documents (never executed or rendered as HTML)
        return (
          <div
            key={att.id}
            className={`flex items-center justify-between gap-3 rounded-[var(--radius-md)] border p-2.5 ${cardSurface}`}
          >
            <div className="flex items-center gap-2.5 min-w-0">
              <div className="h-9 w-9 rounded-[var(--radius-sm)] bg-subtle border border-hairline flex items-center justify-center shrink-0 text-ink-secondary">
                <FileText className="h-4 w-4" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <p className="text-xs font-medium truncate" title={att.original_filename}>
                  {att.original_filename}
                </p>
                <div className="flex items-center gap-1.5 mt-0.5">
                  <Badge variant="neutral" size="sm">
                    {att.file_extension.toUpperCase()}
                  </Badge>
                  <span className={`text-[11px] tabular-nums-strict ${mutedText}`}>
                    {formatFileSize(att.size_bytes)}
                  </span>
                </div>
              </div>
            </div>
            <Button
              size="sm"
              variant="secondary"
              loading={downloadingId === att.id}
              aria-label={`Download ${att.original_filename}`}
              onClick={() => {
                void handleDownload(att)
              }}
              leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
            >
              Download
            </Button>
          </div>
        )
      })}

      {downloadError && (
        <p role="alert" className="text-xs text-danger">
          {downloadError}
        </p>
      )}

      <Dialog
        isOpen={lightboxAtt !== null}
        onClose={() => {
          setLightboxAtt(null)
          setLightboxUrl(null)
        }}
        title={lightboxAtt?.original_filename ?? 'Image preview'}
        size="lg"
        footer={
          lightboxAtt ? (
            <div className="flex items-center justify-between gap-3">
              <span className="text-xs text-ink-muted tabular-nums-strict">
                {formatFileSize(lightboxAtt.size_bytes)}
                {lightboxAtt.width && lightboxAtt.height
                  ? ` • ${lightboxAtt.width}×${lightboxAtt.height}`
                  : ''}
                {lightboxAtt.exif_stripped ? ' • EXIF stripped' : ''}
              </span>
              <Button
                size="sm"
                variant="primary"
                onClick={() => {
                  void handleDownload(lightboxAtt)
                }}
                leftIcon={<Download className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                Download original
              </Button>
            </div>
          ) : undefined
        }
      >
        <div className="flex items-center justify-center bg-subtle rounded-[var(--radius-md)] min-h-[240px] max-h-[65vh] overflow-hidden p-2">
          {lightboxLoading ? (
            <div className="flex items-center gap-2 text-sm text-ink-secondary">
              <Loader2 className="h-5 w-5 animate-spin" aria-hidden="true" />
              <span>Loading full-resolution image...</span>
            </div>
          ) : lightboxUrl && lightboxAtt ? (
            <img
              src={lightboxUrl}
              alt={lightboxAtt.original_filename}
              className="max-h-[60vh] max-w-full object-contain rounded-[var(--radius-sm)]"
            />
          ) : (
            <p className="text-sm text-danger">Could not load full image preview.</p>
          )}
        </div>
      </Dialog>
    </div>
  )
}
