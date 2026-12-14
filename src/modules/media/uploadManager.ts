import {
  ApiClientError,
  backendApi,
  type MediaAttachmentDto,
  type MediaCategory,
  type MediaTargetType,
} from '../../lib/apiClient'
import {
  decryptAttachmentClientSide,
  encryptAttachmentClientSide,
} from '../e2ee/webCryptoHelpers'
import type { EncryptedAttachmentKeyMeta } from '../e2ee/types'

const UPLOAD_TIMEOUT_MS = 90_000
const MAX_TRANSIENT_RETRIES = 2

export interface UploadSignedUrlParams {
  url: string
  method?: 'PUT'
  headers?: Record<string, string>
  file: Blob
  contentType: string
  signal?: AbortSignal
  onProgress?: (percent: number) => void
}

function sleepWithAbort(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiClientError('aborted', 'Upload cancelled.'))
      return
    }
    const timer = window.setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      window.clearTimeout(timer)
      reject(new ApiClientError('aborted', 'Upload cancelled.'))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

function putOnceWithXhr({
  url,
  method = 'PUT',
  headers = {},
  file,
  contentType,
  signal,
  onProgress,
}: UploadSignedUrlParams): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiClientError('aborted', 'Upload cancelled.'))
      return
    }

    const xhr = new XMLHttpRequest()
    let settled = false

    const finishError = (err: ApiClientError) => {
      if (settled) return
      settled = true
      signal?.removeEventListener('abort', handleAbort)
      reject(err)
    }

    const handleAbort = () => {
      xhr.abort()
      finishError(new ApiClientError('aborted', 'Upload cancelled.'))
    }

    signal?.addEventListener('abort', handleAbort, { once: true })

    xhr.open(method, url, true)
    xhr.timeout = UPLOAD_TIMEOUT_MS

    const hasContentType = Object.keys(headers).some(
      (k) => k.toLowerCase() === 'content-type',
    )
    if (!hasContentType && contentType) {
      xhr.setRequestHeader('Content-Type', contentType)
    }
    for (const [key, value] of Object.entries(headers)) {
      if (key.toLowerCase() === 'host' || key.toLowerCase() === 'content-length') continue
      xhr.setRequestHeader(key, value)
    }

    xhr.upload.onprogress = (event: ProgressEvent) => {
      if (!onProgress) return
      if (event.lengthComputable && event.total > 0) {
        const pct = Math.max(0, Math.min(99, Math.round((event.loaded / event.total) * 100)))
        onProgress(pct)
      }
    }

    xhr.onload = () => {
      if (settled) return
      signal?.removeEventListener('abort', handleAbort)
      if (xhr.status >= 200 && xhr.status < 300) {
        settled = true
        onProgress?.(100)
        resolve()
        return
      }
      const kind = xhr.status >= 500 ? 'service_unavailable' : 'validation'
      settled = true
      reject(
        new ApiClientError(
          kind,
          `Storage upload rejected with status ${xhr.status}.`,
          xhr.status,
        ),
      )
    }

    xhr.onerror = () => {
      finishError(
        new ApiClientError('network_unavailable', 'Network error interrupted media upload.'),
      )
    }

    xhr.ontimeout = () => {
      finishError(
        new ApiClientError('network_unavailable', 'Media upload timed out. Please retry.'),
      )
    }

    xhr.onabort = () => {
      finishError(new ApiClientError('aborted', 'Upload cancelled.'))
    }

    xhr.send(file)
  })
}

export async function uploadFileToSignedUrl(params: UploadSignedUrlParams): Promise<void> {
  let attempt = 0
  while (true) {
    try {
      await putOnceWithXhr(params)
      return
    } catch (err) {
      const retryable =
        err instanceof ApiClientError &&
        (err.kind === 'network_unavailable' || err.kind === 'service_unavailable')
      if (!retryable || attempt >= MAX_TRANSIENT_RETRIES) {
        throw err
      }
      attempt += 1
      await sleepWithAbort(300 * 2 ** (attempt - 1), params.signal)
    }
  }
}

export interface RunAuthorizedUploadParams {
  targetType: MediaTargetType
  targetId: string
  category: MediaCategory
  file: File
  filename: string
  mimeType: string
  durationMs?: number | null
  clientUploadId: string
  encryptClientSide?: boolean
  signal?: AbortSignal
  onSessionCreated?: (attachment: MediaAttachmentDto) => void
  onEncryptedMetaReady?: (meta: EncryptedAttachmentKeyMeta) => void
  onProgress?: (percent: number) => void
  onVerifying?: (attachmentId: string) => void
  onWsNotify?: (frame: Record<string, unknown>) => void
}

export async function performAuthorizedMediaUpload({
  targetType,
  targetId,
  category,
  file,
  filename,
  mimeType,
  durationMs,
  clientUploadId,
  encryptClientSide = false,
  signal,
  onSessionCreated,
  onEncryptedMetaReady,
  onProgress,
  onVerifying,
  onWsNotify,
}: RunAuthorizedUploadParams): Promise<MediaAttachmentDto> {
  if (encryptClientSide && targetType !== 'group_photo') {
    const encrypted = await encryptAttachmentClientSide({
      file,
      filename,
      mimeType,
    })
    const session = await backendApi.createMediaUploadSession(
      {
        target_type: targetType,
        target_id: targetId,
        media_category: category,
        filename: 'encrypted.bin',
        declared_mime_type: 'application/octet-stream',
        size_bytes: encrypted.encryptedFileBlob.size,
        client_upload_id: clientUploadId,
        encryption_scheme: 'client_e2ee_aes_gcm',
        ciphertext_sha256: encrypted.ciphertextSha256,
        has_encrypted_thumbnail: Boolean(encrypted.encryptedThumbBlob),
        thumbnail_size_bytes: encrypted.encryptedThumbBlob?.size,
        exif_stripped: encrypted.exifStripped,
      },
      signal,
    )

    onSessionCreated?.(session.attachment)
    onEncryptedMetaReady?.({
      id: session.attachment.id,
      filename,
      mimeType: encrypted.plaintextMimeType,
      sizeBytes: encrypted.plaintextSizeBytes,
      durationMs: durationMs ?? undefined,
      cekB64: encrypted.cekB64,
      blobIvB64: encrypted.blobIvB64,
      thumbIvB64: encrypted.thumbIvB64,
      ciphertextSha256: encrypted.ciphertextSha256,
    })

    if (session.deduplicated && session.attachment.status === 'ready') {
      onProgress?.(100)
      return session.attachment
    }

    onWsNotify?.({
      type: 'media.upload.started',
      attachment_id: session.attachment.id,
    })

    if (!session.upload?.url) {
      throw new ApiClientError(
        'service_unavailable',
        'Storage upload target was not issued by the server.',
      )
    }

    try {
      await uploadFileToSignedUrl({
        url: session.upload.url,
        method: session.upload.method,
        headers: session.upload.headers,
        file: encrypted.encryptedFileBlob,
        contentType: 'application/octet-stream',
        signal,
        onProgress,
      })
      if (encrypted.encryptedThumbBlob && session.thumbnail_upload?.url) {
        await uploadFileToSignedUrl({
          url: session.thumbnail_upload.url,
          method: session.thumbnail_upload.method,
          headers: session.thumbnail_upload.headers,
          file: encrypted.encryptedThumbBlob,
          contentType: 'application/octet-stream',
          signal,
        })
      }
    } catch (err) {
      const reason = err instanceof Error ? err.message : 'Upload interrupted.'
      onWsNotify?.({
        type: 'media.upload.failed',
        attachment_id: session.attachment.id,
        reason,
      })
      throw err
    }

    onVerifying?.(session.attachment.id)
    return backendApi.completeMediaUploadSession(session.attachment.id, signal)
  }

  const session = await backendApi.createMediaUploadSession(
    {
      target_type: targetType,
      target_id: targetId,
      media_category: category,
      filename,
      declared_mime_type: mimeType,
      size_bytes: file.size,
      client_upload_id: clientUploadId,
      duration_ms: durationMs ?? undefined,
    },
    signal,
  )

  onSessionCreated?.(session.attachment)

  if (session.deduplicated && session.attachment.status === 'ready') {
    onProgress?.(100)
    return session.attachment
  }

  onWsNotify?.({
    type: 'media.upload.started',
    attachment_id: session.attachment.id,
  })

  if (!session.upload?.url) {
    throw new ApiClientError(
      'service_unavailable',
      'Storage upload target was not issued by the server.',
    )
  }

  try {
    await uploadFileToSignedUrl({
      url: session.upload.url,
      method: session.upload.method,
      headers: session.upload.headers,
      file,
      contentType: mimeType,
      signal,
      onProgress,
    })
  } catch (err) {
    const reason = err instanceof Error ? err.message : 'Upload interrupted.'
    onWsNotify?.({
      type: 'media.upload.failed',
      attachment_id: session.attachment.id,
      reason,
    })
    throw err
  }

  onVerifying?.(session.attachment.id)

  const verified = await backendApi.completeMediaUploadSession(
    session.attachment.id,
    signal,
  )

  return verified
}

export async function triggerSignedAttachmentDownload(
  attachmentId: string,
  filename: string,
  e2eeMeta?: EncryptedAttachmentKeyMeta,
): Promise<void> {
  const res = await backendApi.getMediaDownloadUrl(attachmentId, {
    variant: 'original',
    download: !e2eeMeta,
  })
  if (e2eeMeta && res.encryption_scheme === 'client_e2ee_aes_gcm') {
    const resp = await fetch(res.url)
    if (!resp.ok) {
      throw new Error('Failed to fetch encrypted attachment payload.')
    }
    const cipherBytes = new Uint8Array(await resp.arrayBuffer())
    const plainBytes = await decryptAttachmentClientSide({
      ciphertextBytes: cipherBytes,
      cekB64: e2eeMeta.cekB64,
      ivB64: e2eeMeta.blobIvB64,
      expectedSha256: e2eeMeta.ciphertextSha256,
    })
    const blobUrl = URL.createObjectURL(
      new Blob([plainBytes], { type: e2eeMeta.mimeType || 'application/octet-stream' }),
    )
    const link = document.createElement('a')
    link.href = blobUrl
    link.download = e2eeMeta.filename || filename || 'attachment'
    link.rel = 'noopener noreferrer'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 5000)
    return
  }

  const link = document.createElement('a')
  link.href = res.url
  link.download = filename || res.filename || 'attachment'
  link.rel = 'noopener noreferrer'
  document.body.appendChild(link)
  link.click()
  link.remove()
}
