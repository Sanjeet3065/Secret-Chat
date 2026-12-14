import { useCallback, useEffect, useRef, useState } from 'react'
import { backendApi, type MediaCategory, type MediaTargetType } from '../../lib/apiClient'
import { getApiErrorMessage } from '../chats/utils'
import {
  MAX_ATTACHMENTS_PER_MESSAGE,
  validateMediaFile,
  type MediaDraftItem,
} from './types'
import { performAuthorizedMediaUpload } from './uploadManager'

function newLocalId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `att-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

export interface UseAttachmentQueueOptions {
  targetType: Exclude<MediaTargetType, 'group_photo'>
  targetId: string | null
  encryptClientSide?: boolean
  onWsNotify?: (frame: Record<string, unknown>) => void
  onUploadRejected?: (message: string) => void
}

export function useAttachmentQueue({
  targetType,
  targetId,
  encryptClientSide = false,
  onWsNotify,
  onUploadRejected,
}: UseAttachmentQueueOptions) {
  const [stagedItems, setStagedItems] = useState<MediaDraftItem[]>([])
  const [validationError, setValidationError] = useState<string | null>(null)
  const abortMapRef = useRef<Map<string, AbortController>>(new Map())
  const itemsRef = useRef<MediaDraftItem[]>([])

  useEffect(() => {
    itemsRef.current = stagedItems
  }, [stagedItems])

  useEffect(() => {
    const controllers = abortMapRef.current
    return () => {
      for (const ctrl of controllers.values()) {
        ctrl.abort()
      }
      controllers.clear()
      for (const item of itemsRef.current) {
        if (item.previewUrl) URL.revokeObjectURL(item.previewUrl)
      }
    }
  }, [])

  const updateItem = useCallback(
    (localId: string, updater: (prev: MediaDraftItem) => MediaDraftItem) => {
      setStagedItems((curr) =>
        curr.map((item) => (item.localId === localId ? updater(item) : item)),
      )
    },
    [],
  )

  const runUploadForItem = useCallback(
    async (item: MediaDraftItem, activeTargetId: string) => {
      const existingCtrl = abortMapRef.current.get(item.localId)
      existingCtrl?.abort()
      const controller = new AbortController()
      abortMapRef.current.set(item.localId, controller)

      updateItem(item.localId, (prev) => ({
        ...prev,
        status: 'uploading',
        progress: 0,
        errorMessage: undefined,
      }))

      try {
        const attachment = await performAuthorizedMediaUpload({
          targetType,
          targetId: activeTargetId,
          category: item.category,
          file: item.file,
          filename: item.filename,
          mimeType: item.mimeType,
          durationMs: item.durationMs,
          clientUploadId: item.localId,
          encryptClientSide,
          signal: controller.signal,
          onSessionCreated: (att) => {
            updateItem(item.localId, (prev) => ({ ...prev, attachment: att }))
          },
          onEncryptedMetaReady: (e2eeMeta) => {
            updateItem(item.localId, (prev) => ({ ...prev, e2eeMeta }))
          },
          onProgress: (percent) => {
            updateItem(item.localId, (prev) => ({ ...prev, progress: percent }))
          },
          onVerifying: () => {
            updateItem(item.localId, (prev) => ({
              ...prev,
              status: 'verifying',
              progress: 100,
            }))
          },
          onWsNotify,
        })

        updateItem(item.localId, (prev) => ({
          ...prev,
          attachment,
          status: attachment.status === 'pending_scan' ? 'pending_scan' : 'ready',
          progress: 100,
          errorMessage: undefined,
        }))
      } catch (err) {
        if (controller.signal.aborted) {
          return
        }
        const message = getApiErrorMessage(err, 'Media upload failed. You can retry or remove it.')
        updateItem(item.localId, (prev) => ({
          ...prev,
          status: 'error',
          errorMessage: message,
        }))
        onUploadRejected?.(message)
      } finally {
        abortMapRef.current.delete(item.localId)
      }
    },
    [encryptClientSide, onUploadRejected, onWsNotify, targetType, updateItem],
  )

  const stageFiles = useCallback(
    (
      files: FileList | File[],
      forcedCategory?: MediaCategory,
      overrideDurationMs?: number | null,
    ) => {
      if (!targetId) {
        setValidationError('Select an active chat before attaching media.')
        return
      }
      const list = Array.from(files)
      if (list.length === 0) return

      setValidationError(null)
      const currentCount = itemsRef.current.length
      if (currentCount >= MAX_ATTACHMENTS_PER_MESSAGE) {
        setValidationError(`You can attach up to ${MAX_ATTACHMENTS_PER_MESSAGE} files per message.`)
        return
      }

      const remainingSlots = MAX_ATTACHMENTS_PER_MESSAGE - currentCount
      const selected = list.slice(0, remainingSlots)
      if (list.length > remainingSlots) {
        setValidationError(
          `Only ${remainingSlots} more attachment(s) allowed (limit ${MAX_ATTACHMENTS_PER_MESSAGE} per message).`,
        )
      }

      const validDrafts: MediaDraftItem[] = []
      const errors: string[] = []

      for (const file of selected) {
        const result = validateMediaFile(file, forcedCategory)
        if (!result.ok) {
          errors.push(result.error)
          continue
        }
        const previewUrl =
          result.category === 'image' && typeof URL.createObjectURL === 'function'
            ? URL.createObjectURL(file)
            : null
        validDrafts.push({
          localId: newLocalId(),
          file,
          category: result.category,
          filename: result.filename,
          mimeType: result.mimeType,
          sizeBytes: result.sizeBytes,
          durationMs: overrideDurationMs ?? null,
          previewUrl,
          progress: 0,
          status: 'queued',
        })
      }

      if (errors.length > 0) {
        setValidationError(errors[0] ?? null)
      }
      if (validDrafts.length === 0) return

      setStagedItems((prev) => [...prev, ...validDrafts])
      for (const draft of validDrafts) {
        void runUploadForItem(draft, targetId)
      }
    },
    [runUploadForItem, targetId],
  )

  const retryUpload = useCallback(
    (localId: string) => {
      if (!targetId) return
      const draft = itemsRef.current.find((item) => item.localId === localId)
      if (!draft) return
      void runUploadForItem(draft, targetId)
    },
    [runUploadForItem, targetId],
  )

  const removeDraft = useCallback(
    async (localId: string) => {
      const target = itemsRef.current.find((item) => item.localId === localId)
      const ctrl = abortMapRef.current.get(localId)
      ctrl?.abort()
      abortMapRef.current.delete(localId)

      setStagedItems((prev) => prev.filter((item) => item.localId !== localId))

      if (target?.previewUrl) {
        URL.revokeObjectURL(target.previewUrl)
      }
      if (
        target?.attachment?.id &&
        target.attachment.status !== 'deleted' &&
        target.attachment.status !== 'expired'
      ) {
        onWsNotify?.({
          type: 'media.attachment.remove',
          attachment_id: target.attachment.id,
        })
        try {
          await backendApi.cancelMediaUploadSession(target.attachment.id)
        } catch {
          // Best-effort orphan cleanup; server purge task cleans unattached uploads cleanly.
        }
      }
    },
    [onWsNotify],
  )

  const clearAllDrafts = useCallback(async ({ keepRemote }: { keepRemote: boolean }) => {
    const snapshot = itemsRef.current
    for (const ctrl of abortMapRef.current.values()) {
      ctrl.abort()
    }
    abortMapRef.current.clear()
    setStagedItems([])
    setValidationError(null)

    for (const item of snapshot) {
      if (item.previewUrl) {
        URL.revokeObjectURL(item.previewUrl)
      }
      if (!keepRemote && item.attachment?.id) {
        try {
          await backendApi.cancelMediaUploadSession(item.attachment.id)
        } catch {
          // Best-effort cancellation on thread switch or unmount.
        }
      }
    }
  }, [])

  const applyServerUploadEvent = useCallback(
    (
      event:
        | { type: 'media.upload.ready'; attachment_id?: string; attachment?: { id: string } }
        | { type: 'media.upload.rejected'; attachment_id: string; reason: string }
        | { type: 'media.attachment.deleted'; attachment_id: string },
    ) => {
      if (event.type === 'media.upload.rejected') {
        setStagedItems((prev) =>
          prev.map((item) =>
            item.attachment?.id === event.attachment_id
              ? { ...item, status: 'error', errorMessage: event.reason }
              : item,
          ),
        )
      } else if (event.type === 'media.attachment.deleted') {
        setStagedItems((prev) =>
          prev.filter((item) => item.attachment?.id !== event.attachment_id),
        )
      }
    },
    [],
  )

  const readyAttachmentIds = stagedItems
    .filter((item) => item.status === 'ready' && item.attachment?.id)
    .map((item) => item.attachment!.id)

  const hasPendingUploads = stagedItems.some(
    (item) =>
      item.status === 'queued' || item.status === 'uploading' || item.status === 'verifying',
  )
  const hasErroredUploads = stagedItems.some((item) => item.status === 'error')
  const hasPendingScan = stagedItems.some((item) => item.status === 'pending_scan')

  return {
    stagedItems,
    validationError,
    clearValidationError: () => setValidationError(null),
    stageFiles,
    retryUpload,
    removeDraft,
    clearAllDrafts,
    applyServerUploadEvent,
    readyAttachmentIds,
    hasPendingUploads,
    hasErroredUploads,
    hasPendingScan,
  }
}
