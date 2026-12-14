import { useRef, type ChangeEvent } from 'react'
import {
  AlertCircle,
  CheckCircle2,
  FileText,
  Film,
  Image as ImageIcon,
  Loader2,
  Mic,
  Music,
  Paperclip,
  RotateCcw,
  ShieldAlert,
  X,
} from 'lucide-react'
import type { MediaCategory } from '../../../lib/apiClient'
import { DropdownMenu } from '../../../components/ui/DropdownMenu'
import { IconButton } from '../../../components/ui/IconButton'
import { formatFileSize, formatMediaDuration, type MediaDraftItem } from '../types'

export interface AttachmentPickerButtonProps {
  disabled?: boolean
  onSelectFiles: (files: FileList | File[], category?: MediaCategory) => void
}

export function AttachmentPickerButton({
  disabled = false,
  onSelectFiles,
}: AttachmentPickerButtonProps) {
  const imageInputRef = useRef<HTMLInputElement>(null)
  const videoInputRef = useRef<HTMLInputElement>(null)
  const docInputRef = useRef<HTMLInputElement>(null)
  const audioInputRef = useRef<HTMLInputElement>(null)

  const handleInputChange =
    (category: MediaCategory) => (event: ChangeEvent<HTMLInputElement>) => {
      if (event.target.files && event.target.files.length > 0) {
        onSelectFiles(event.target.files, category)
      }
      event.target.value = ''
    }

  const handleDocChange = (event: ChangeEvent<HTMLInputElement>) => {
    if (event.target.files && event.target.files.length > 0) {
      onSelectFiles(event.target.files)
    }
    event.target.value = ''
  }

  return (
    <>
      <input
        ref={imageInputRef}
        type="file"
        multiple
        accept="image/jpeg,image/png,image/webp,image/gif"
        aria-label="Attach image files"
        tabIndex={-1}
        className="hidden"
        data-testid="media-input-image"
        onChange={handleInputChange('image')}
      />
      <input
        ref={videoInputRef}
        type="file"
        multiple
        accept="video/mp4,video/webm,video/quicktime,.mp4,.webm,.mov"
        aria-label="Attach video files"
        tabIndex={-1}
        className="hidden"
        data-testid="media-input-video"
        onChange={handleInputChange('video_attachment')}
      />
      <input
        ref={docInputRef}
        type="file"
        multiple
        accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv,application/pdf,text/plain,text/csv"
        aria-label="Attach document or PDF files"
        tabIndex={-1}
        className="hidden"
        data-testid="media-input-document"
        onChange={handleDocChange}
      />
      <input
        ref={audioInputRef}
        type="file"
        multiple
        accept="audio/mpeg,audio/wav,audio/mp4,audio/ogg,audio/webm,.mp3,.wav,.m4a,.ogg,.webm"
        aria-label="Attach audio files"
        tabIndex={-1}
        className="hidden"
        data-testid="media-input-audio"
        onChange={handleInputChange('audio')}
      />

      <DropdownMenu
        align="left"
        placement="top"
        label="Attach file"
        trigger={(props) => (
          <IconButton
            {...props}
            label="Attach file"
            size="md"
            disabled={disabled}
            icon={<Paperclip className="h-4 w-4" aria-hidden="true" />}
          />
        )}
        items={[
          {
            id: 'attach-image',
            label: 'Image (JPG, PNG, WebP, GIF)',
            icon: <ImageIcon className="h-4 w-4" aria-hidden="true" />,
            disabled,
            onSelect: () => imageInputRef.current?.click(),
          },
          {
            id: 'attach-document',
            label: 'Document or PDF',
            icon: <FileText className="h-4 w-4" aria-hidden="true" />,
            disabled,
            onSelect: () => docInputRef.current?.click(),
          },
          {
            id: 'attach-video',
            label: 'Video file (MP4, WebM, MOV)',
            icon: <Film className="h-4 w-4" aria-hidden="true" />,
            disabled,
            onSelect: () => videoInputRef.current?.click(),
          },
          {
            id: 'attach-audio',
            label: 'Audio file (MP3, WAV, M4A, OGG)',
            icon: <Music className="h-4 w-4" aria-hidden="true" />,
            disabled,
            onSelect: () => audioInputRef.current?.click(),
          },
        ]}
      />
    </>
  )
}

export interface StagedAttachmentsTrayProps {
  items: MediaDraftItem[]
  validationError: string | null
  onClearError: () => void
  onRetry: (localId: string) => void
  onRemove: (localId: string) => void
}

function CategoryThumb({ item }: { item: MediaDraftItem }) {
  if (item.previewUrl) {
    return (
      <img
        src={item.previewUrl}
        alt={item.filename}
        className="h-10 w-10 rounded-[var(--radius-sm)] object-cover border border-hairline shrink-0"
      />
    )
  }
  const Icon =
    item.category === 'video_attachment'
      ? Film
      : item.category === 'voice'
        ? Mic
        : item.category === 'audio'
          ? Music
          : item.category === 'image'
            ? ImageIcon
            : FileText
  return (
    <div className="h-10 w-10 rounded-[var(--radius-sm)] bg-surface border border-hairline flex items-center justify-center shrink-0 text-ink-secondary">
      <Icon className="h-4 w-4" aria-hidden="true" />
    </div>
  )
}

export function StagedAttachmentsTray({
  items,
  validationError,
  onClearError,
  onRetry,
  onRemove,
}: StagedAttachmentsTrayProps) {
  if (!validationError && items.length === 0) return null

  return (
    <div className="mb-2 space-y-2" data-testid="staged-attachments-tray">
      {validationError && (
        <div
          role="alert"
          className="flex items-center justify-between gap-2 rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-3 py-2 text-xs text-danger"
        >
          <span className="flex items-center gap-2 min-w-0">
            <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span className="truncate">{validationError}</span>
          </span>
          <button
            type="button"
            onClick={onClearError}
            aria-label="Dismiss attachment error"
            className="text-danger hover:underline shrink-0 font-medium"
          >
            Dismiss
          </button>
        </div>
      )}

      {items.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {items.map((item) => (
            <div
              key={item.localId}
              className="flex items-center gap-2.5 rounded-[var(--radius-md)] border border-hairline bg-subtle p-2 max-w-full sm:max-w-[290px]"
            >
              <CategoryThumb item={item} />
              <div className="min-w-0 flex-1 space-y-1">
                <p className="text-xs font-medium text-ink-primary truncate" title={item.filename}>
                  {item.filename}
                </p>
                <div className="flex items-center gap-2 text-[11px] text-ink-muted tabular-nums-strict">
                  <span>{formatFileSize(item.sizeBytes)}</span>
                  {typeof item.durationMs === 'number' && item.durationMs > 0 && (
                    <span>• {formatMediaDuration(item.durationMs)}</span>
                  )}
                  {item.status === 'uploading' && <span>• {item.progress}%</span>}
                  {item.status === 'verifying' && (
                    <span className="inline-flex items-center gap-1 text-ink-secondary">
                      <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                      Verifying
                    </span>
                  )}
                  {item.status === 'ready' && (
                    <span className="inline-flex items-center gap-1 text-success font-medium">
                      <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                      Ready
                    </span>
                  )}
                  {item.status === 'pending_scan' && (
                    <span className="inline-flex items-center gap-1 text-warning font-medium">
                      <ShieldAlert className="h-3 w-3" aria-hidden="true" />
                      Scanning
                    </span>
                  )}
                </div>

                {(item.status === 'uploading' || item.status === 'queued') && (
                  <progress
                    aria-label={`Upload progress for ${item.filename}`}
                    value={item.progress}
                    max={100}
                    className="pmp-progress h-1 w-full overflow-hidden rounded-full"
                  />
                )}

                {item.status === 'error' && (
                  <div className="flex items-center gap-2">
                    <span className="text-[11px] text-danger truncate">
                      {item.errorMessage ?? 'Upload failed'}
                    </span>
                    <button
                      type="button"
                      onClick={() => onRetry(item.localId)}
                      className="inline-flex items-center gap-1 text-[11px] font-medium text-accent hover:underline shrink-0"
                    >
                      <RotateCcw className="h-3 w-3" aria-hidden="true" />
                      Retry
                    </button>
                  </div>
                )}
              </div>

              <IconButton
                label={`Remove ${item.filename}`}
                size="sm"
                onClick={() => {
                  void onRemove(item.localId)
                }}
                icon={<X className="h-3.5 w-3.5" aria-hidden="true" />}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
