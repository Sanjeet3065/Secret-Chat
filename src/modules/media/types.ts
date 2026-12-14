import type { MediaAttachmentDto, MediaCategory } from '../../lib/apiClient'

export const MAX_ATTACHMENTS_PER_MESSAGE = 6

export interface MediaCategoryRule {
  category: MediaCategory
  label: string
  maxBytes: number
  extensions: readonly string[]
  mimes: readonly string[]
}

export const MEDIA_CATEGORY_RULES: Record<MediaCategory, MediaCategoryRule> = {
  image: {
    category: 'image',
    label: 'Image',
    maxBytes: 15 * 1024 * 1024,
    extensions: ['jpg', 'jpeg', 'png', 'webp', 'gif'],
    mimes: ['image/jpeg', 'image/png', 'image/webp', 'image/gif'],
  },
  video_attachment: {
    category: 'video_attachment',
    label: 'Video attachment',
    maxBytes: 25 * 1024 * 1024,
    extensions: ['mp4', 'webm', 'mov'],
    mimes: ['video/mp4', 'video/webm', 'video/quicktime'],
  },
  pdf: {
    category: 'pdf',
    label: 'PDF document',
    maxBytes: 25 * 1024 * 1024,
    extensions: ['pdf'],
    mimes: ['application/pdf'],
  },
  document: {
    category: 'document',
    label: 'Document',
    maxBytes: 25 * 1024 * 1024,
    extensions: ['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'txt', 'csv'],
    mimes: [
      'application/msword',
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      'application/vnd.ms-excel',
      'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      'application/vnd.ms-powerpoint',
      'application/vnd.openxmlformats-officedocument.presentationml.presentation',
      'text/plain',
      'text/csv',
      'application/csv',
    ],
  },
  audio: {
    category: 'audio',
    label: 'Audio file',
    maxBytes: 20 * 1024 * 1024,
    extensions: ['mp3', 'wav', 'm4a', 'ogg', 'webm'],
    mimes: ['audio/mpeg', 'audio/mp3', 'audio/wav', 'audio/x-wav', 'audio/mp4', 'audio/x-m4a', 'audio/ogg', 'audio/webm'],
  },
  voice: {
    category: 'voice',
    label: 'Voice message',
    maxBytes: 10 * 1024 * 1024,
    extensions: ['webm', 'ogg', 'm4a', 'wav', 'mp3'],
    mimes: ['audio/webm', 'audio/ogg', 'audio/mp4', 'audio/x-m4a', 'audio/wav', 'audio/x-wav', 'audio/mpeg'],
  },
  group_photo: {
    category: 'group_photo',
    label: 'Group photo',
    maxBytes: 5 * 1024 * 1024,
    extensions: ['jpg', 'jpeg', 'png', 'webp'],
    mimes: ['image/jpeg', 'image/png', 'image/webp'],
  },
}

const DISALLOWED_EXTENSIONS = new Set([
  'svg',
  'svgz',
  'html',
  'htm',
  'xhtml',
  'js',
  'mjs',
  'cjs',
  'ts',
  'exe',
  'bat',
  'cmd',
  'ps1',
  'sh',
  'msi',
  'dll',
  'php',
  'py',
])

import type { EncryptedAttachmentKeyMeta } from '../e2ee/types'

export type StagedUploadStatus =
  | 'queued'
  | 'uploading'
  | 'verifying'
  | 'ready'
  | 'pending_scan'
  | 'error'
  | 'cancelled'

export interface MediaDraftItem {
  localId: string
  file: File
  category: MediaCategory
  filename: string
  mimeType: string
  sizeBytes: number
  durationMs?: number | null
  previewUrl: string | null
  progress: number
  status: StagedUploadStatus
  errorMessage?: string
  attachment?: MediaAttachmentDto
  e2eeMeta?: EncryptedAttachmentKeyMeta
}

export type MediaValidationResult =
  | {
      ok: true
      category: MediaCategory
      filename: string
      extension: string
      mimeType: string
      sizeBytes: number
    }
  | {
      ok: false
      error: string
    }

export function extractFileExtension(filename: string): string {
  const cleaned = filename.trim()
  const idx = cleaned.lastIndexOf('.')
  if (idx <= 0 || idx === cleaned.length - 1) return ''
  return cleaned.slice(idx + 1).toLowerCase()
}

export function inferMediaCategory(file: File, forcedCategory?: MediaCategory): MediaCategory | null {
  if (forcedCategory) return forcedCategory
  const ext = extractFileExtension(file.name)
  const mime = (file.type || '').split(';')[0]?.trim().toLowerCase() ?? ''

  if (MEDIA_CATEGORY_RULES.image.extensions.includes(ext)) return 'image'
  if (ext === 'pdf') return 'pdf'
  if (MEDIA_CATEGORY_RULES.document.extensions.includes(ext)) return 'document'
  if (ext === 'mp4' || ext === 'mov' || mime.startsWith('video/')) return 'video_attachment'
  if (ext === 'webm') {
    return mime.startsWith('audio/') ? 'audio' : 'video_attachment'
  }
  if (MEDIA_CATEGORY_RULES.audio.extensions.includes(ext) || mime.startsWith('audio/')) {
    return 'audio'
  }
  if (mime.startsWith('image/')) return 'image'
  if (mime === 'application/pdf') return 'pdf'
  return null
}

export function validateMediaFile(
  file: File,
  forcedCategory?: MediaCategory,
): MediaValidationResult {
  const filename = (file.name || '').trim()
  if (!filename) {
    return { ok: false, error: 'File must have a valid name.' }
  }
  if (file.size <= 0) {
    return { ok: false, error: `"${filename}" is empty (0 bytes) and cannot be uploaded.` }
  }

  const ext = extractFileExtension(filename)
  if (!ext || DISALLOWED_EXTENSIONS.has(ext)) {
    return {
      ok: false,
      error: `File type ".${ext || 'unknown'}" is not permitted for security reasons.`,
    }
  }

  const category = inferMediaCategory(file, forcedCategory)
  if (!category) {
    return {
      ok: false,
      error: `Unsupported file format ".${ext}". Choose an approved image, video file, document, or audio file.`,
    }
  }

  const rule = MEDIA_CATEGORY_RULES[category]
  if (!rule.extensions.includes(ext)) {
    return {
      ok: false,
      error: `"${filename}" uses extension ".${ext}", which is not allowed for ${rule.label.toLowerCase()}.`,
    }
  }

  if (file.size > rule.maxBytes) {
    return {
      ok: false,
      error: `"${filename}" (${formatFileSize(file.size)}) exceeds the ${formatFileSize(rule.maxBytes)} limit for ${rule.label.toLowerCase()}.`,
    }
  }

  const rawMime = (file.type || '').split(';')[0]?.trim().toLowerCase() ?? ''
  const canonicalFallback = rule.mimes[0] ?? 'application/octet-stream'
  const mimeType = rawMime && rule.mimes.includes(rawMime) ? rawMime : canonicalFallback

  return {
    ok: true,
    category,
    filename: filename.slice(0, 180),
    extension: ext,
    mimeType,
    sizeBytes: file.size,
  }
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function formatMediaDuration(durationMs: number | null | undefined): string {
  if (typeof durationMs !== 'number' || !Number.isFinite(durationMs) || durationMs <= 0) {
    return '0:00'
  }
  const totalSeconds = Math.round(durationMs / 1000)
  const mins = Math.floor(totalSeconds / 60)
  const secs = totalSeconds % 60
  return `${mins}:${secs.toString().padStart(2, '0')}`
}

export function summarizeMessagePreview(msg: {
  content: string
  message_type?: string
  is_deleted?: boolean
  attachments?: MediaAttachmentDto[]
}): string {
  if (msg.is_deleted) return 'This message was deleted.'
  const trimmed = (msg.content || '').trim()
  if (trimmed) return trimmed
  const atts = msg.attachments ?? []
  const firstAtt = atts[0]
  if (atts.length === 1 && firstAtt) {
    const cat = firstAtt.media_category
    if (cat === 'image') return 'Photo attachment'
    if (cat === 'voice') return 'Voice message'
    if (cat === 'video_attachment') return 'Video attachment'
    if (cat === 'pdf') return 'PDF document'
    if (cat === 'audio') return 'Audio attachment'
    return `File: ${firstAtt.original_filename}`
  }
  if (atts.length > 1) {
    return `${atts.length} attachments`
  }
  return 'Attachment'
}

export const ALLOWED_MEDIA_CATEGORIES: Array<{
  category: MediaCategory
  label: string
  note: string
}> = Object.values(MEDIA_CATEGORY_RULES).map((rule) => ({
  category: rule.category,
  label: rule.label,
  note: `${rule.extensions.map((ext) => ext.toUpperCase()).join(', ')} up to ${formatFileSize(rule.maxBytes)}`,
}))
