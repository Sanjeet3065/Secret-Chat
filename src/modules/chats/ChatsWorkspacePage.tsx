import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from 'react'
import {
  Archive,
  ArchiveRestore,
  ArrowLeft,
  Bell,
  BellOff,
  Lock,
  MessageSquare,
  Phone,
  Pin,
  PinOff,
  Send,
  SlidersHorizontal,
  X,
} from 'lucide-react'
import { useNavigate, useSearchParams } from 'react-router'
import {
  Avatar,
  Badge,
  Button,
  ConfirmationDialog,
  DropdownMenu,
  EmptyState,
  ErrorState,
  IconButton,
  ListRowSkeleton,
  SearchField,
  Tabs,
} from '../../components/ui'
import { useToast } from '../../hooks/useAppContexts'
import { useOptionalCall } from '../calls/callContextDef'
import {
  ApiClientError,
  backendApi,
  type ConversationE2eeStatusDto,
  type ConversationMessagesResponseDto,
  type DirectConversationDto,
  type DirectMessageDto,
} from '../../lib/apiClient'
import { readApiEnvConfig } from '../../lib/env'
import { EncryptionStatusBadge } from '../e2ee/components/EncryptionStatusBadge'
import { SecurityDetailsDrawer } from '../e2ee/components/SecurityDetailsDrawer'
import {
  hydrateEncryptedMessages,
  resolveReplyExcerptsLocally,
} from '../e2ee/messageHydration'
import type { E2eeAppPayloadV1, EncryptedAttachmentKeyMeta } from '../e2ee/types'
import { useOptionalE2ee } from '../e2ee/useE2ee'
import {
  AttachmentPickerButton,
  StagedAttachmentsTray,
} from '../media/components/AttachmentComposerBar'
import { VoiceRecorderControl } from '../media/components/VoiceRecorderControl'
import { summarizeMessagePreview } from '../media/types'
import { useAttachmentQueue } from '../media/useAttachmentQueue'
import { ForwardMessageDialog } from './components/ForwardMessageDialog'
import { MessageBubble } from './components/MessageBubble'
import {
  type ActiveConversation,
  type ChatMessageItem,
  type ConversationFilter,
  type OutboxMessageEntry,
  type ServerWsEvent,
  type WsConnectionStatus,
} from './types'
import {
  connectionStatusBadge,
  formatConversationDate,
  getApiErrorMessage,
  mergeSortedMessages,
} from './utils'
import { ChatWebSocketClient, type WebSocketLike } from './wsClient'

export interface ChatsWorkspaceProps {
  api?: typeof backendApi
  wsBaseUrl?: string
  createWebSocket?: (url: string) => WebSocketLike
}

export default function ChatsWorkspacePage({
  api = backendApi,
  wsBaseUrl,
  createWebSocket,
}: ChatsWorkspaceProps = {}) {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const requestedConvId = searchParams.get('conv')
  const { showToast } = useToast()
  const callCtx = useOptionalCall()
  const e2ee = useOptionalE2ee()

  const isConfigured = api.isConfigured
  const resolvedApiBase = wsBaseUrl ?? readApiEnvConfig().baseUrl ?? ''

  const [searchQuery, setSearchQuery] = useState('')
  const [activeTab, setActiveTab] = useState<ConversationFilter>('all')
  const [conversations, setConversations] = useState<ActiveConversation[]>([])
  const [convsLoading, setConvsLoading] = useState(() => isConfigured)
  const [convsError, setConvsError] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)
  const [convE2eeStatusByConv, setConvE2eeStatusByConv] = useState<
    Record<string, ConversationE2eeStatusDto>
  >({})

  const [selectedConvId, setSelectedConvId] = useState<string | null>(() => requestedConvId)
  const [messagesByConv, setMessagesByConv] = useState<Record<string, ChatMessageItem[]>>({})
  const [hasMoreByConv, setHasMoreByConv] = useState<Record<string, boolean>>({})
  const [messagesLoading, setMessagesLoading] = useState(false)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [messagesError, setMessagesError] = useState<string | null>(null)

  const [wsStatus, setWsStatus] = useState<WsConnectionStatus>('disconnected')
  const [peerTypingByConv, setPeerTypingByConv] = useState<Record<string, string | null>>({})

  const [draftText, setDraftText] = useState('')
  const [replyTarget, setReplyTarget] = useState<ChatMessageItem | null>(null)
  const [editTarget, setEditTarget] = useState<ChatMessageItem | null>(null)
  const [forwardTarget, setForwardTarget] = useState<ChatMessageItem | null>(null)
  const [deleteDialog, setDeleteDialog] = useState<{
    message: ChatMessageItem
    scope: 'me' | 'everyone'
  } | null>(null)
  const [deleteSubmitting, setDeleteSubmitting] = useState(false)

  const [infoDrawerOpen, setInfoDrawerOpen] = useState(false)

  const wsClientRef = useRef<ChatWebSocketClient | null>(null)
  const outboxRef = useRef<OutboxMessageEntry[]>([])
  const pendingPayloadsRef = useRef<Map<string, E2eeAppPayloadV1>>(new Map())
  const selectedConvIdRef = useRef<string | null>(null)
  const messagesRef = useRef<Record<string, ChatMessageItem[]>>({})
  const lastTypingSentAtRef = useRef<Record<string, number>>({})
  const typingExpireTimersRef = useRef<Record<string, number>>({})
  const composerRef = useRef<HTMLTextAreaElement | null>(null)
  const threadEndRef = useRef<HTMLDivElement | null>(null)

  const selectedConversation = useMemo(
    () => conversations.find((c) => c.id === selectedConvId) ?? null,
    [conversations, selectedConvId],
  )

  const selectedConvE2eeStatus = selectedConvId
    ? (convE2eeStatusByConv[selectedConvId] ?? null)
    : null

  const shouldEncryptSelected = Boolean(
    selectedConversation &&
      e2ee?.isReady &&
      e2ee.deviceIdentity?.trustState === 'active' &&
      (selectedConversation.e2ee_enabled ||
        selectedConvE2eeStatus?.e2ee_enabled ||
        selectedConvE2eeStatus?.devices.some((d) => !d.is_self_device && d.owner_role !== 'self')),
  )

  const handleMediaWsNotify = useCallback((frame: Record<string, unknown>) => {
    wsClientRef.current?.sendJson(frame as never)
  }, [])

  const handleMediaUploadRejected = useCallback(
    (reason: string) => {
      showToast({
        title: 'Attachment error',
        description: reason,
        variant: 'danger',
      })
    },
    [showToast],
  )

  const mediaQueue = useAttachmentQueue({
    targetType: 'direct_conversation',
    targetId: selectedConvId,
    encryptClientSide: shouldEncryptSelected,
    onWsNotify: handleMediaWsNotify,
    onUploadRejected: handleMediaUploadRejected,
  })
  const { applyServerUploadEvent: applyMediaServerEvent } = mediaQueue

  useEffect(() => {
    if (!requestedConvId || !isConfigured) return
    let active = true
    api
      .getConversationDetail(requestedConvId)
      .then((conv) => {
        if (!active) return
        setSelectedConvId(conv.id)
        setConversations((prev) =>
          prev.some((c) => c.id === conv.id) ? prev : [conv, ...prev],
        )
        setSearchParams(
          (prev) => {
            const next = new URLSearchParams(prev)
            next.delete('conv')
            return next
          },
          { replace: true },
        )
      })
      .catch(() => {
        // Conversation detail fallback; thread fetch handles error state cleanly.
      })
    return () => {
      active = false
    }
  }, [api, isConfigured, requestedConvId, setSearchParams])

  useEffect(() => {
    selectedConvIdRef.current = selectedConvId
  }, [selectedConvId])

  useEffect(() => {
    messagesRef.current = messagesByConv
  }, [messagesByConv])

  const activeMessages = useMemo(
    () =>
      resolveReplyExcerptsLocally(
        selectedConvId ? (messagesByConv[selectedConvId] ?? []) : [],
        summarizeMessagePreview,
      ),
    [messagesByConv, selectedConvId],
  )

  useEffect(() => {
    if (!selectedConvId || !isConfigured || !e2ee?.isReady) return
    let active = true
    void e2ee
      .getConversationStatus(selectedConvId, true)
      .then((st) => {
        if (!active || !st) return
        setConvE2eeStatusByConv((prev) => ({ ...prev, [selectedConvId]: st }))
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [selectedConvId, isConfigured, e2ee, e2ee?.isReady, e2ee?.statusVersion])

  const hydrateMessagesList = useCallback(
    (convId: string, items: DirectMessageDto[]): Promise<ChatMessageItem[]> =>
      hydrateEncryptedMessages(
        items,
        messagesRef.current[convId] ?? [],
        pendingPayloadsRef.current,
        e2ee,
        (msg) => e2ee!.decryptDirectMessage(msg),
      ),
    [e2ee],
  )

  useEffect(() => {
    if (!selectedConvId || !e2ee?.isReady) return
    const currentList = messagesRef.current[selectedConvId] ?? []
    const pendingRecoveries = currentList.filter(
      (m) => m.is_encrypted && !m.is_deleted && Boolean(m.decryptError),
    )
    if (pendingRecoveries.length === 0) return
    let active = true
    void hydrateMessagesList(selectedConvId, pendingRecoveries).then((recovered) => {
      if (!active) return
      setMessagesByConv((prev) => ({
        ...prev,
        [selectedConvId]: mergeSortedMessages(prev[selectedConvId] ?? [], recovered),
      }))
    })
    return () => {
      active = false
    }
  }, [selectedConvId, e2ee?.isReady, e2ee?.statusVersion, hydrateMessagesList])

  const loadConversations = useCallback(
    async (signal?: AbortSignal) => {
      if (!isConfigured) return
      try {
        const res = await api.getConversations(
          { filter: activeTab, q: searchQuery || undefined },
          signal,
        )
        if (signal?.aborted) return
        setConversations(res.results)
        setConvsError(null)
        setConvsLoading(false)
      } catch (err: unknown) {
        if (signal?.aborted || (err instanceof ApiClientError && err.kind === 'aborted')) {
          return
        }
        setConvsError(
          getApiErrorMessage(err, 'Unable to load direct conversations right now.'),
        )
        setConvsLoading(false)
      }
    },
    [activeTab, api, isConfigured, searchQuery],
  )

  useEffect(() => {
    if (!isConfigured) return
    const controller = new AbortController()
    let active = true
    api
      .getConversations({ filter: activeTab, q: searchQuery || undefined }, controller.signal)
      .then((res) => {
        if (!active) return
        setConversations(res.results)
        setConvsError(null)
        setConvsLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof ApiClientError && err.kind === 'aborted')) {
          return
        }
        setConvsError(
          getApiErrorMessage(err, 'Unable to load direct conversations right now.'),
        )
        setConvsLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [activeTab, api, isConfigured, reloadNonce, searchQuery])

  const ackReadForConversation = useCallback(
    async (convId: string, upToSeq: number) => {
      if (upToSeq <= 0 || !isConfigured) return
      const sentViaWs = wsClientRef.current?.sendJson({
        type: 'message.read',
        conversation_id: convId,
        up_to_seq: upToSeq,
      })
      if (!sentViaWs) {
        try {
          await api.ackConversationRead(convId, upToSeq)
        } catch {
          // Non-fatal read sync; recovered on reconnect.
        }
      }
      setConversations((prev) =>
        prev.map((c) =>
          c.id === convId
            ? {
                ...c,
                last_read_seq: Math.max(c.last_read_seq, upToSeq),
                unread_count: Math.max(0, c.last_seq - Math.max(c.last_read_seq, upToSeq)),
              }
            : c,
        ),
      )
    },
    [api, isConfigured],
  )

  const ackDeliveredForConversation = useCallback(
    async (convId: string, upToSeq: number) => {
      if (upToSeq <= 0 || !isConfigured) return
      const sentViaWs = wsClientRef.current?.sendJson({
        type: 'message.delivered',
        conversation_id: convId,
        up_to_seq: upToSeq,
      })
      if (!sentViaWs) {
        try {
          await api.ackConversationDelivered(convId, upToSeq)
        } catch {
          // Best-effort delivery sync.
        }
      }
    },
    [api, isConfigured],
  )

  const applyHistoryResponse = useCallback(
    async (
      convId: string,
      res: ConversationMessagesResponseDto,
      isBackfill: boolean,
    ) => {
      setMessagesError(null)
      const hydrated = await hydrateMessagesList(convId, res.messages)
      setMessagesByConv((prev) => ({
        ...prev,
        [convId]: mergeSortedMessages(prev[convId] ?? [], hydrated),
      }))
      if (!isBackfill) {
        setHasMoreByConv((prev) => ({ ...prev, [convId]: res.has_more }))
      }

      const latestSeq = res.last_seq
      const hasUnreadIncoming = res.messages.some((m) => !m.is_from_self && m.seq_num > 0)
      if (hasUnreadIncoming && latestSeq > 0) {
        if (selectedConvIdRef.current === convId) {
          await ackReadForConversation(convId, latestSeq)
        } else {
          await ackDeliveredForConversation(convId, latestSeq)
        }
      }
    },
    [ackDeliveredForConversation, ackReadForConversation, hydrateMessagesList],
  )

  const loadConversationHistory = useCallback(
    async (convId: string, opts?: { afterSeq?: number }) => {
      if (!isConfigured) return
      try {
        const res = await api.getConversationMessages(convId, {
          after_seq: opts?.afterSeq,
          limit: 50,
        })
        await applyHistoryResponse(convId, res, opts?.afterSeq !== undefined)
      } catch (err: unknown) {
        if (err instanceof ApiClientError && err.kind === 'aborted') return
        setMessagesError(
          getApiErrorMessage(err, 'Unable to load message history right now.'),
        )
      } finally {
        setMessagesLoading(false)
      }
    },
    [api, applyHistoryResponse, isConfigured],
  )

  useEffect(() => {
    if (!selectedConvId || !isConfigured) return
    let active = true
    api
      .getConversationMessages(selectedConvId, { limit: 50 })
      .then(async (res) => {
        if (!active) return
        await applyHistoryResponse(selectedConvId, res, false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof ApiClientError && err.kind === 'aborted')) return
        setMessagesError(
          getApiErrorMessage(err, 'Unable to load message history right now.'),
        )
      })
      .finally(() => {
        if (active) setMessagesLoading(false)
      })
    return () => {
      active = false
    }
  }, [api, applyHistoryResponse, isConfigured, selectedConvId])

  const submitOutboxEntry = useCallback(
    async (entry: OutboxMessageEntry) => {
      const wsFrame = {
        type: 'message.send',
        conversation_id: entry.conversation_id,
        client_message_id: entry.client_message_id,
        content: entry.content,
        attachment_ids: entry.attachment_ids,
        reply_to_message_id: entry.reply_to_message_id,
        ...(entry.encryption_version === 1
          ? {
              encryption_version: 1 as const,
              mls_epoch: entry.mls_epoch,
              sender_device_id: entry.sender_device_id,
              ciphertext_b64: entry.ciphertext_b64,
              is_forwarded: entry.is_forwarded,
            }
          : {}),
      }
      const frameBytes = new TextEncoder().encode(JSON.stringify(wsFrame)).length
      const wsSent =
        frameBytes < 12_288 ? wsClientRef.current?.sendJson(wsFrame) : false

      if (wsSent) {
        return
      }

      const sendViaRest = async (currentEntry: OutboxMessageEntry) =>
        api.sendMessageRest(currentEntry.conversation_id, {
          content: currentEntry.content,
          attachment_ids: currentEntry.attachment_ids,
          client_message_id: currentEntry.client_message_id,
          reply_to_message_id: currentEntry.reply_to_message_id,
          ...(currentEntry.encryption_version === 1
            ? {
                encryption_version: 1 as const,
                mls_epoch: currentEntry.mls_epoch,
                sender_device_id: currentEntry.sender_device_id,
                ciphertext_b64: currentEntry.ciphertext_b64,
                is_forwarded: currentEntry.is_forwarded,
              }
            : {}),
        })

      try {
        let persisted: DirectMessageDto
        try {
          persisted = await sendViaRest(entry)
        } catch (err: unknown) {
          const pendingPayload = pendingPayloadsRef.current.get(entry.client_message_id)
          if (
            err instanceof ApiClientError &&
            err.kind === 'conflict' &&
            pendingPayload &&
            e2ee?.isReady
          ) {
            await e2ee.getConversationStatus(entry.conversation_id, true)
            const reenc = await e2ee.encryptConversationPayload(
              entry.conversation_id,
              pendingPayload,
              entry.client_message_id,
            )
            const retriedEntry: OutboxMessageEntry = {
              ...entry,
              encryption_version: 1,
              mls_epoch: reenc.mls_epoch,
              sender_device_id: reenc.sender_device_id,
              ciphertext_b64: reenc.ciphertext_b64,
            }
            persisted = await sendViaRest(retriedEntry)
          } else {
            throw err
          }
        }
        const [hydrated] = await hydrateMessagesList(entry.conversation_id, [persisted])
        outboxRef.current = outboxRef.current.filter(
          (item) => item.client_message_id !== entry.client_message_id,
        )
        pendingPayloadsRef.current.delete(entry.client_message_id)
        const resolved = hydrated ?? persisted
        setMessagesByConv((prev) => ({
          ...prev,
          [entry.conversation_id]: mergeSortedMessages(prev[entry.conversation_id] ?? [], [
            resolved,
          ]),
        }))
        setConversations((prev) =>
          prev.map((c) =>
            c.id === entry.conversation_id
              ? {
                  ...c,
                  e2ee_enabled: resolved.is_encrypted ? true : c.e2ee_enabled,
                  last_seq: Math.max(c.last_seq, resolved.seq_num),
                  last_message: resolved,
                  last_message_at: resolved.created_at,
                }
              : c,
          ),
        )
      } catch (err: unknown) {
        const errorMsg =
          err instanceof ApiClientError && (err.kind === 'network_unavailable' || err.status === 503)
            ? 'Queued offline — tap retry or wait for reconnection.'
            : getApiErrorMessage(err, 'Failed to send message.')
        setMessagesByConv((prev) => ({
          ...prev,
          [entry.conversation_id]: (prev[entry.conversation_id] ?? []).map((m) =>
            m.client_message_id === entry.client_message_id
              ? { ...m, status: 'failed', errorMessage: errorMsg }
              : m,
          ),
        }))
      }
    },
    [api, e2ee, hydrateMessagesList],
  )

  const handleServerWsEvent = useCallback(
    (event: ServerWsEvent) => {
      if (event.type === 'connection.ready') {
        // Flush any queued offline outbox items cleanly on authenticated WS connection.
        const queued = [...outboxRef.current]
        if (queued.length > 0) {
          outboxRef.current = []
          for (const entry of queued) {
            void submitOutboxEntry(entry)
          }
        }

        if (event.conversation_id && event.messages) {
          const cid = event.conversation_id
          const msgs = event.messages
          void hydrateMessagesList(cid, msgs).then((hydrated) => {
            setMessagesByConv((prev) => ({
              ...prev,
              [cid]: mergeSortedMessages(prev[cid] ?? [], hydrated),
            }))
          })
        } else {
          // Catch-up active conversation if we had existing history before reconnect.
          const currentCid = selectedConvIdRef.current
          if (currentCid) {
            const list = messagesRef.current[currentCid] ?? []
            const maxSeq = list.reduce((acc, item) => (item.seq_num > acc ? item.seq_num : acc), 0)
            if (maxSeq > 0) {
              void loadConversationHistory(currentCid, { afterSeq: maxSeq })
            }
          }
          void loadConversations()
        }
        return
      }

      if (event.type === 'message.sent') {
        const cid = event.conversation_id
        const msg = event.message
        outboxRef.current = outboxRef.current.filter(
          (item) => item.client_message_id !== event.client_message_id,
        )
        void hydrateMessagesList(cid, [msg]).then(([hydrated]) => {
          pendingPayloadsRef.current.delete(event.client_message_id)
          const resolved = hydrated ?? msg
          setMessagesByConv((prev) => ({
            ...prev,
            [cid]: mergeSortedMessages(prev[cid] ?? [], [resolved]),
          }))
          setConversations((prev) =>
            prev.map((c) =>
              c.id === cid
                ? {
                    ...c,
                    e2ee_enabled: resolved.is_encrypted ? true : c.e2ee_enabled,
                    last_seq: Math.max(c.last_seq, resolved.seq_num),
                    last_message: resolved,
                    last_message_at: resolved.created_at,
                  }
                : c,
            ),
          )
        })
        return
      }

      if (event.type === 'message.created') {
        const msg = event.message
        const cid = event.conversation_id
        const existingMsgs = messagesRef.current[cid] ?? []
        const highestLocalSeq = existingMsgs.reduce(
          (acc, item) => (item.seq_num > acc ? item.seq_num : acc),
          0,
        )

        void hydrateMessagesList(cid, [msg]).then(([hydrated]) => {
          const resolved = hydrated ?? msg
          setMessagesByConv((prev) => ({
            ...prev,
            [cid]: mergeSortedMessages(prev[cid] ?? [], [resolved]),
          }))
          setPeerTypingByConv((prev) => ({ ...prev, [cid]: null }))

          // Gap detection: if msg.seq_num skipped a sequence number, synchronize missed messages.
          if (highestLocalSeq > 0 && msg.seq_num > highestLocalSeq + 1) {
            void loadConversationHistory(cid, { afterSeq: highestLocalSeq })
          }

          const isViewing = selectedConvIdRef.current === cid
          if (!msg.is_from_self) {
            if (isViewing) {
              void ackReadForConversation(cid, msg.seq_num)
            } else {
              void ackDeliveredForConversation(cid, msg.seq_num)
            }
          }

          setConversations((prev) => {
            const exists = prev.some((c) => c.id === cid)
            if (!exists) {
              void loadConversations()
              return prev
            }
            return prev.map((c) =>
              c.id === cid
                ? {
                    ...c,
                    e2ee_enabled: resolved.is_encrypted ? true : c.e2ee_enabled,
                    last_seq: Math.max(c.last_seq, resolved.seq_num),
                    last_message: resolved,
                    last_message_at: resolved.created_at,
                    unread_count:
                      resolved.is_from_self || isViewing ? 0 : Math.max(1, c.unread_count + 1),
                  }
                : c,
            )
          })
        })
        return
      }

      if (event.type === 'message.delivered') {
        const { conversation_id: cid, up_to_seq: upToSeq, delivered_at: delivAt } = event
        setMessagesByConv((prev) => ({
          ...prev,
          [cid]: (prev[cid] ?? []).map((m) =>
            m.is_from_self && m.seq_num <= upToSeq && m.status === 'sent'
              ? { ...m, status: 'delivered', delivered_at: delivAt }
              : m,
          ),
        }))
        return
      }

      if (event.type === 'message.read') {
        const { conversation_id: cid, up_to_seq: upToSeq, seen_at: seenAt } = event
        setMessagesByConv((prev) => ({
          ...prev,
          [cid]: (prev[cid] ?? []).map((m) =>
            m.is_from_self && m.seq_num <= upToSeq && (m.status === 'sent' || m.status === 'delivered')
              ? { ...m, status: 'read', seen_at: seenAt }
              : m,
          ),
        }))
        return
      }

      if (event.type === 'message.updated') {
        const msg = event.message
        const cid = event.conversation_id
        void hydrateMessagesList(cid, [msg]).then(([hydrated]) => {
          pendingPayloadsRef.current.delete(msg.client_message_id)
          setMessagesByConv((prev) => ({
            ...prev,
            [cid]: mergeSortedMessages(prev[cid] ?? [], [hydrated ?? msg]),
          }))
        })
        return
      }

      if (event.type === 'message.deleted') {
        if (event.scope === 'me') {
          setMessagesByConv((prev) => ({
            ...prev,
            [event.conversation_id]: (prev[event.conversation_id] ?? []).filter(
              (m) => m.id !== event.message_id,
            ),
          }))
        } else {
          setMessagesByConv((prev) => ({
            ...prev,
            [event.conversation_id]: (prev[event.conversation_id] ?? []).map((m) =>
              m.id === event.message_id
                ? {
                    ...m,
                    content: '',
                    attachments: [],
                    is_deleted: true,
                    is_forwarded: false,
                    deleted_at: event.deleted_at,
                    reactions: [],
                    reply_to: null,
                  }
                : m.reply_to?.id === event.message_id
                  ? {
                      ...m,
                      reply_to: { ...m.reply_to, is_deleted: true, excerpt: '' },
                    }
                  : m,
            ),
          }))
        }
        return
      }

      if (event.type === 'message.reaction.updated') {
        setMessagesByConv((prev) => ({
          ...prev,
          [event.conversation_id]: (prev[event.conversation_id] ?? []).map((m) =>
            m.id === event.message_id ? { ...m, reactions: event.reactions } : m,
          ),
        }))
        return
      }

      if (event.type === 'typing.started') {
        const cid = event.conversation_id
        setPeerTypingByConv((prev) => ({ ...prev, [cid]: event.display_name }))
        if (typingExpireTimersRef.current[cid]) {
          globalThis.clearTimeout(typingExpireTimersRef.current[cid])
        }
        typingExpireTimersRef.current[cid] = globalThis.setTimeout(() => {
          setPeerTypingByConv((prev) => ({ ...prev, [cid]: null }))
        }, 5500)
        return
      }

      if (event.type === 'typing.stopped') {
        const cid = event.conversation_id
        if (typingExpireTimersRef.current[cid]) {
          globalThis.clearTimeout(typingExpireTimersRef.current[cid])
        }
        setPeerTypingByConv((prev) => ({ ...prev, [cid]: null }))
        return
      }

      if (event.type === 'conversation.updated') {
        if (event.reason === 'conversation_created') {
          void loadConversations()
        } else if (event.conversation) {
          const updated = event.conversation
          setConversations((prev) => prev.map((c) => (c.id === updated.id ? updated : c)))
        } else if (event.unread_count !== undefined) {
          setConversations((prev) =>
            prev.map((c) =>
              c.id === event.conversation_id
                ? {
                    ...c,
                    unread_count: event.unread_count!,
                    last_read_seq: event.last_read_seq ?? c.last_read_seq,
                  }
                : c,
            ),
          )
        }
        return
      }

      if (event.type === 'media.upload.rejected' || event.type === 'media.attachment.deleted') {
        applyMediaServerEvent(event)
        return
      }

      if (
        event.type === 'e2ee.device.approved' ||
        event.type === 'e2ee.device.pending_approval' ||
        event.type === 'e2ee.device.revoked' ||
        event.type === 'e2ee.welcome.created' ||
        event.type === 'e2ee.commit.created' ||
        event.type === 'e2ee.rekey_required'
      ) {
        void e2ee?.handleWsE2eeEvent(event)
        return
      }

      if (event.type === 'error') {
        const matched =
          (event.client_message_id
            ? outboxRef.current.find((e) => e.client_message_id === event.client_message_id)
            : undefined) ??
          (event.code === 'payload_too_large' ||
          event.code === 'epoch_mismatch' ||
          event.code === 'rekey_required' ||
          event.code === 'e2ee_not_initialized'
            ? outboxRef.current[0]
            : undefined)

        if (matched && (matched.retryCount ?? 0) < 2) {
          const nextRetry = (matched.retryCount ?? 0) + 1
          if (event.code === 'payload_too_large') {
            outboxRef.current = outboxRef.current.map((item) =>
              item.client_message_id === matched.client_message_id
                ? { ...item, retryCount: nextRetry }
                : item,
            )
            // Oversize encrypted WS frame automatically falls back cleanly to REST API
            const restPayload = {
              content: matched.content,
              attachment_ids: matched.attachment_ids,
              client_message_id: matched.client_message_id,
              reply_to_message_id: matched.reply_to_message_id,
              ...(matched.encryption_version === 1
                ? {
                    encryption_version: 1 as const,
                    mls_epoch: matched.mls_epoch,
                    sender_device_id: matched.sender_device_id,
                    ciphertext_b64: matched.ciphertext_b64,
                    is_forwarded: matched.is_forwarded,
                  }
                : {}),
            }
            void api
              .sendMessageRest(matched.conversation_id, restPayload)
              .then(async (persisted) => {
                const [hydrated] = await hydrateMessagesList(matched.conversation_id, [persisted])
                outboxRef.current = outboxRef.current.filter(
                  (i) => i.client_message_id !== matched.client_message_id,
                )
                pendingPayloadsRef.current.delete(matched.client_message_id)
                const resolved = hydrated ?? persisted
                setMessagesByConv((prev) => ({
                  ...prev,
                  [matched.conversation_id]: mergeSortedMessages(
                    prev[matched.conversation_id] ?? [],
                    [resolved],
                  ),
                }))
              })
              .catch((err: unknown) => {
                outboxRef.current = outboxRef.current.filter(
                  (i) => i.client_message_id !== matched.client_message_id,
                )
                const msg = getApiErrorMessage(err, 'Failed to deliver message over fallback.')
                setMessagesByConv((prev) => ({
                  ...prev,
                  [matched.conversation_id]: (prev[matched.conversation_id] ?? []).map((m) =>
                    m.client_message_id === matched.client_message_id
                      ? { ...m, status: 'failed', errorMessage: msg }
                      : m,
                  ),
                }))
              })
            return
          }
          if (
            (event.code === 'epoch_mismatch' ||
              event.code === 'rekey_required' ||
              event.code === 'e2ee_not_initialized') &&
            e2ee?.isReady
          ) {
            const pendingPayload = pendingPayloadsRef.current.get(matched.client_message_id)
            if (pendingPayload) {
              outboxRef.current = outboxRef.current.map((item) =>
                item.client_message_id === matched.client_message_id
                  ? { ...item, retryCount: nextRetry }
                  : item,
              )
              void e2ee
                .getConversationStatus(matched.conversation_id, true)
                .then(() =>
                  e2ee.encryptConversationPayload(
                    matched.conversation_id,
                    pendingPayload,
                    matched.client_message_id,
                  ),
                )
                .then((reenc) =>
                  submitOutboxEntry({
                    ...matched,
                    retryCount: nextRetry,
                    encryption_version: 1,
                    mls_epoch: reenc.mls_epoch,
                    sender_device_id: reenc.sender_device_id,
                    ciphertext_b64: reenc.ciphertext_b64,
                  }),
                )
                .catch((err: unknown) => {
                  const errMsg = getApiErrorMessage(err, event.message)
                  outboxRef.current = outboxRef.current.filter(
                    (i) => i.client_message_id !== matched.client_message_id,
                  )
                  setMessagesByConv((prev) => ({
                    ...prev,
                    [matched.conversation_id]: (prev[matched.conversation_id] ?? []).map((m) =>
                      m.client_message_id === matched.client_message_id
                        ? { ...m, status: 'failed', errorMessage: errMsg }
                        : m,
                    ),
                  }))
                })
              return
            }
          }
        }
        if (matched) {
          outboxRef.current = outboxRef.current.filter(
            (i) => i.client_message_id !== matched.client_message_id,
          )
          setMessagesByConv((prev) => ({
            ...prev,
            [matched.conversation_id]: (prev[matched.conversation_id] ?? []).map((m) =>
              m.client_message_id === matched.client_message_id
                ? { ...m, status: 'failed', errorMessage: event.message }
                : m,
            ),
          }))
        }
        showToast({
          title: 'Messaging update declined',
          description: event.message,
          variant: 'warning',
        })
      }
    },
    [
      ackDeliveredForConversation,
      ackReadForConversation,
      applyMediaServerEvent,
      e2ee,
      hydrateMessagesList,
      loadConversationHistory,
      loadConversations,
      showToast,
      submitOutboxEntry,
    ],
  )

  useEffect(() => {
    if (!isConfigured || !resolvedApiBase) {
      return
    }
    const client = new ChatWebSocketClient({
      apiBaseUrl: resolvedApiBase,
      mintTicket: () => api.getWsTicket(),
      onEvent: handleServerWsEvent,
      onStatusChange: setWsStatus,
      createWebSocket,
    })
    wsClientRef.current = client
    void client.connect()

    const expireTimers = typingExpireTimersRef.current
    return () => {
      client.disconnect(true)
      wsClientRef.current = null
      Object.values(expireTimers).forEach((timerId) => globalThis.clearTimeout(timerId))
    }
  }, [api, createWebSocket, handleServerWsEvent, isConfigured, resolvedApiBase])

  const handleLoadOlder = async () => {
    if (!selectedConvId || loadingOlder || !activeMessages.length) return
    const oldestSeq = activeMessages[0]?.seq_num
    if (!oldestSeq || oldestSeq <= 1) return
    setLoadingOlder(true)
    try {
      const res = await api.getConversationMessages(selectedConvId, {
        before_seq: oldestSeq,
        limit: 50,
      })
      const hydrated = await hydrateMessagesList(selectedConvId, res.messages)
      setMessagesByConv((prev) => ({
        ...prev,
        [selectedConvId]: mergeSortedMessages(hydrated, prev[selectedConvId] ?? []),
      }))
      setHasMoreByConv((prev) => ({ ...prev, [selectedConvId]: res.has_more }))
    } catch (err: unknown) {
      showToast({
        title: 'History unavailable',
        description: getApiErrorMessage(err, 'Unable to load earlier messages.'),
        variant: 'danger',
      })
    } finally {
      setLoadingOlder(false)
    }
  }

  const handleDraftChange = (value: string) => {
    setDraftText(value)
    if (!selectedConvId || editTarget) return
    const now = Date.now()
    if (!value.trim()) {
      wsClientRef.current?.sendJson({
        type: 'message.typing.stop',
        conversation_id: selectedConvId,
      })
      lastTypingSentAtRef.current[selectedConvId] = 0
      return
    }
    const lastSent = lastTypingSentAtRef.current[selectedConvId] ?? 0
    if (now - lastSent >= 2000) {
      if (
        wsClientRef.current?.sendJson({
          type: 'message.typing',
          conversation_id: selectedConvId,
        })
      ) {
        lastTypingSentAtRef.current[selectedConvId] = now
      }
    }
  }

  const handleComposerSubmit = async (event?: FormEvent) => {
    event?.preventDefault()
    if (!selectedConversation || !selectedConvId) return
    const trimmed = draftText.trim()

    if (selectedConversation.e2ee_enabled && (!e2ee?.isReady || e2ee.deviceIdentity?.trustState !== 'active')) {
      showToast({
        title: 'Encryption setup required',
        description:
          'This conversation is end-to-end encrypted. Verify or activate this browser device first.',
        variant: 'danger',
      })
      return
    }

    if (shouldEncryptSelected && selectedConvE2eeStatus?.verification?.identity_changed) {
      showToast({
        title: 'Safety number changed',
        description: `${selectedConversation.peer_display_name}'s security keys changed. Review security details before sending.`,
        variant: 'warning',
      })
      setInfoDrawerOpen(true)
      return
    }

    if (editTarget) {
      if (!trimmed) return
      const editingMsg = editTarget
      setDraftText('')
      setEditTarget(null)
      try {
        let updated: DirectMessageDto
        if ((editingMsg.is_encrypted || shouldEncryptSelected) && e2ee) {
          const payload: E2eeAppPayloadV1 = {
            v: 1,
            text: trimmed,
            attachments: editingMsg.decryptedAttachmentsMeta
              ? Object.values(editingMsg.decryptedAttachmentsMeta)
              : undefined,
            edited: true,
          }
          const enc = await e2ee.encryptConversationPayload(
            selectedConvId,
            payload,
            editingMsg.client_message_id,
          )
          updated = await api.editMessage(editingMsg.id, '', {
            encryption_version: 1,
            mls_epoch: enc.mls_epoch,
            sender_device_id: enc.sender_device_id,
            ciphertext_b64: enc.ciphertext_b64,
          })
          await e2ee.cacheSentPlaintext(updated.id, updated.edited_at, payload)
          const mergedItem: ChatMessageItem = {
            ...updated,
            content: trimmed,
            decryptedAttachmentsMeta: editingMsg.decryptedAttachmentsMeta,
            decryptError: null,
          }
          setMessagesByConv((prev) => ({
            ...prev,
            [selectedConvId]: mergeSortedMessages(prev[selectedConvId] ?? [], [mergedItem]),
          }))
        } else {
          updated = await api.editMessage(editingMsg.id, trimmed)
          setMessagesByConv((prev) => ({
            ...prev,
            [selectedConvId]: mergeSortedMessages(prev[selectedConvId] ?? [], [updated]),
          }))
        }
      } catch (err: unknown) {
        setDraftText(trimmed)
        showToast({
          title: 'Could not edit message',
          description: getApiErrorMessage(err, 'Message edit could not be saved.'),
          variant: 'danger',
        })
      }
      return
    }

    if (mediaQueue.hasPendingUploads) {
      showToast({
        title: 'Uploads in progress',
        description: 'Please wait for attached files to finish uploading before sending.',
        variant: 'info',
      })
      return
    }

    const attachmentIds = mediaQueue.readyAttachmentIds
    const readyStaged = mediaQueue.stagedItems.filter((item) => item.status === 'ready' && item.attachment)
    const readyAttachments = readyStaged.map((item) => item.attachment!)
    if (!trimmed && attachmentIds.length === 0) return

    const firstReady = readyAttachments[0]
    const optimisticMsgType = !firstReady
      ? ('text' as const)
      : readyAttachments.length > 1
        ? ('media' as const)
        : firstReady.media_category === 'group_photo'
          ? ('image' as const)
          : firstReady.media_category

    const clientMessageId =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `msg-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    const replySnapshot = replyTarget
    const optimisticIso = new Date().toISOString()

    const stagedMetaList: EncryptedAttachmentKeyMeta[] = readyStaged
      .map((item) => item.e2eeMeta)
      .filter((m): m is EncryptedAttachmentKeyMeta => Boolean(m))
    const stagedMetaById: Record<string, EncryptedAttachmentKeyMeta> = {}
    for (const meta of stagedMetaList) {
      stagedMetaById[meta.id] = meta
    }

    let encryptedFields:
      | {
          encryption_version: 1
          mls_epoch: number
          sender_device_id: string
          ciphertext_b64: string
        }
      | undefined
    if (shouldEncryptSelected && e2ee) {
      try {
        const appPayload: E2eeAppPayloadV1 = {
          v: 1,
          text: trimmed,
          attachments: stagedMetaList.length > 0 ? stagedMetaList : undefined,
        }
        const enc = await e2ee.encryptConversationPayload(
          selectedConvId,
          appPayload,
          clientMessageId,
        )
        pendingPayloadsRef.current.set(clientMessageId, appPayload)
        encryptedFields = {
          encryption_version: 1,
          mls_epoch: enc.mls_epoch,
          sender_device_id: enc.sender_device_id,
          ciphertext_b64: enc.ciphertext_b64,
        }
      } catch (err: unknown) {
        showToast({
          title: 'Encryption failed',
          description:
            err instanceof Error
              ? err.message
              : 'Unable to encrypt message with current MLS epoch.',
          variant: 'danger',
        })
        return
      }
    }

    const optimisticMsg: ChatMessageItem = {
      id: `optimistic:${clientMessageId}`,
      conversation_id: selectedConvId,
      seq_num: 0,
      client_message_id: clientMessageId,
      sender_participant_id: selectedConversation.self_participant_id,
      sender_display_name: 'You',
      is_from_self: true,
      message_type: optimisticMsgType,
      content: trimmed,
      attachments: readyAttachments,
      decryptedAttachmentsMeta: stagedMetaList.length > 0 ? stagedMetaById : undefined,
      is_encrypted: Boolean(encryptedFields),
      encryption_version: encryptedFields ? 1 : 0,
      mls_epoch: encryptedFields?.mls_epoch ?? null,
      sender_device_id: encryptedFields?.sender_device_id ?? null,
      is_forwarded: false,
      is_edited: false,
      edited_at: null,
      is_deleted: false,
      deleted_at: null,
      reply_to: replySnapshot
        ? {
            id: replySnapshot.id,
            seq_num: replySnapshot.seq_num,
            sender_participant_id: replySnapshot.sender_participant_id,
            sender_display_name: replySnapshot.is_from_self
              ? 'You'
              : replySnapshot.sender_display_name,
            is_deleted: replySnapshot.is_deleted,
            excerpt: replySnapshot.is_deleted ? '' : replySnapshot.content.slice(0, 120),
          }
        : null,
      reactions: [],
      status: 'sending',
      delivered_at: null,
      seen_at: null,
      created_at: optimisticIso,
      updated_at: optimisticIso,
    }

    setMessagesByConv((prev) => ({
      ...prev,
      [selectedConvId]: mergeSortedMessages(prev[selectedConvId] ?? [], [optimisticMsg]),
    }))
    setDraftText('')
    setReplyTarget(null)
    void mediaQueue.clearAllDrafts({ keepRemote: true })
    lastTypingSentAtRef.current[selectedConvId] = 0

    const entry: OutboxMessageEntry = {
      client_message_id: clientMessageId,
      conversation_id: selectedConvId,
      content: encryptedFields ? '' : trimmed,
      attachment_ids: attachmentIds,
      reply_to_message_id: replySnapshot?.id ?? null,
      ...(encryptedFields ?? {}),
    }
    if (!outboxRef.current.some((e) => e.client_message_id === entry.client_message_id)) {
      outboxRef.current = [...outboxRef.current, entry]
    }
    await submitOutboxEntry(entry)
    threadEndRef.current?.scrollIntoView?.({ behavior: 'auto' })
  }

  const handleComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void handleComposerSubmit()
    } else if (event.key === 'Escape') {
      setReplyTarget(null)
      setEditTarget(null)
    }
  }

  const handleRetryFailed = async (msg: ChatMessageItem) => {
    if (!selectedConvId) return
    setMessagesByConv((prev) => ({
      ...prev,
      [selectedConvId]: (prev[selectedConvId] ?? []).map((m) =>
        m.client_message_id === msg.client_message_id
          ? { ...m, status: 'sending', errorMessage: undefined }
          : m,
      ),
    }))
    let retryEnc:
      | {
          encryption_version: 1
          mls_epoch: number
          sender_device_id: string
          ciphertext_b64: string
        }
      | undefined
    if ((msg.is_encrypted || shouldEncryptSelected) && e2ee) {
      const payload: E2eeAppPayloadV1 = pendingPayloadsRef.current.get(msg.client_message_id) ?? {
        v: 1,
        text: msg.content,
        attachments: msg.decryptedAttachmentsMeta
          ? Object.values(msg.decryptedAttachmentsMeta)
          : undefined,
      }
      pendingPayloadsRef.current.set(msg.client_message_id, payload)
      const enc = await e2ee.encryptConversationPayload(
        msg.conversation_id,
        payload,
        msg.client_message_id,
      )
      retryEnc = {
        encryption_version: 1,
        mls_epoch: enc.mls_epoch,
        sender_device_id: enc.sender_device_id,
        ciphertext_b64: enc.ciphertext_b64,
      }
    }
    await submitOutboxEntry({
      client_message_id: msg.client_message_id,
      conversation_id: msg.conversation_id,
      content: retryEnc ? '' : msg.content,
      attachment_ids: msg.attachments?.map((a) => a.id),
      reply_to_message_id: msg.reply_to?.id ?? null,
      ...(retryEnc ?? {}),
    })
  }

  const handleDiscardFailed = (clientMessageId: string) => {
    outboxRef.current = outboxRef.current.filter(
      (item) => item.client_message_id !== clientMessageId,
    )
    if (!selectedConvId) return
    setMessagesByConv((prev) => ({
      ...prev,
      [selectedConvId]: (prev[selectedConvId] ?? []).filter(
        (m) => m.client_message_id !== clientMessageId,
      ),
    }))
  }

  const handleConfirmDelete = async () => {
    if (!deleteDialog || deleteSubmitting) return
    setDeleteSubmitting(true)
    const { message, scope } = deleteDialog
    try {
      await api.deleteMessage(message.id, scope)
      if (scope === 'me') {
        setMessagesByConv((prev) => ({
          ...prev,
          [message.conversation_id]: (prev[message.conversation_id] ?? []).filter(
            (m) => m.id !== message.id,
          ),
        }))
      } else {
        setMessagesByConv((prev) => ({
          ...prev,
          [message.conversation_id]: (prev[message.conversation_id] ?? []).map((m) =>
            m.id === message.id
              ? {
                  ...m,
                  content: '',
                  attachments: [],
                  is_deleted: true,
                  is_forwarded: false,
                  deleted_at: new Date().toISOString(),
                  reactions: [],
                  reply_to: null,
                }
              : m,
          ),
        }))
      }
      setDeleteDialog(null)
    } catch (err: unknown) {
      showToast({
        title: 'Delete failed',
        description: getApiErrorMessage(err, 'Unable to delete this message right now.'),
        variant: 'danger',
      })
    } finally {
      setDeleteSubmitting(false)
    }
  }

  const handleReact = async (message: ChatMessageItem, emoji: string | null) => {
    try {
      const res = await api.toggleMessageReaction(message.id, emoji)
      setMessagesByConv((prev) => ({
        ...prev,
        [message.conversation_id]: (prev[message.conversation_id] ?? []).map((m) =>
          m.id === message.id ? { ...m, reactions: res.reactions } : m,
        ),
      }))
    } catch (err: unknown) {
      showToast({
        title: 'Reaction failed',
        description: getApiErrorMessage(err, 'Unable to update reaction right now.'),
        variant: 'danger',
      })
    }
  }

  const handleUpdateConvPref = async (
    conv: DirectConversationDto,
    patch: { is_pinned?: boolean; is_archived?: boolean; muted_until?: string | null; clear_mute?: boolean },
  ) => {
    try {
      const updated = await api.updateConversationPreferences(conv.id, patch)
      setConversations((prev) => {
        if (patch.is_archived === true && activeTab !== 'archived') {
          if (selectedConvId === conv.id) setSelectedConvId(null)
          return prev.filter((c) => c.id !== conv.id)
        }
        return prev.map((c) => (c.id === updated.id ? updated : c))
      })
    } catch (err: unknown) {
      showToast({
        title: 'Preference update failed',
        description: getApiErrorMessage(err, 'Unable to update conversation preference.'),
        variant: 'danger',
      })
    }
  }

  const triggerConvsReload = () => {
    setConvsLoading(true)
    setConvsError(null)
    setReloadNonce((n) => n + 1)
  }

  const handleSelectConversation = (convId: string) => {
    if (convId !== selectedConvId) {
      void mediaQueue.clearAllDrafts({ keepRemote: false })
    }
    setSelectedConvId(convId)
    setReplyTarget(null)
    setEditTarget(null)
    setMessagesError(null)
    setMessagesLoading(!(messagesByConv[convId]?.length))
  }

  const connBadge = connectionStatusBadge(wsStatus)
  const ConnIcon = connBadge.icon
  const pinnedCount = conversations.filter((c) => c.is_pinned).length
  const peerTypingName = selectedConvId ? peerTypingByConv[selectedConvId] : null

  return (
    <section aria-labelledby="chats-heading" className="flex h-full flex-col lg:flex-row bg-surface">
      {/* Left Conversation Pane: hidden on <1024px when a conversation is actively open */}
      <div
        className={`${
          selectedConversation ? 'hidden lg:flex' : 'flex'
        } w-full flex-1 lg:flex-none flex-col border-b border-hairline lg:w-[320px] xl:w-[340px] lg:border-b-0 lg:border-r lg:shrink-0 min-h-0`}
      >
        <header className="flex items-center justify-between gap-2 px-4 py-3.5 border-b border-hairline">
          <div className="flex items-center gap-2 min-w-0">
            <h1 id="chats-heading" className="text-lg font-semibold text-ink-primary truncate">
              Chats
            </h1>
            {isConfigured ? (
              <Badge variant={connBadge.variant} className="inline-flex items-center gap-1">
                <ConnIcon className="h-3 w-3" aria-hidden="true" />
                <span>{connBadge.label}</span>
              </Badge>
            ) : (
              <Badge variant="accent">Private</Badge>
            )}
          </div>

          <div className="flex items-center gap-1">
            <DropdownMenu
              label="Conversation list options"
              trigger={(triggerProps) => (
                <IconButton
                  label="Conversation view options"
                  size="sm"
                  icon={<SlidersHorizontal className="h-4 w-4" aria-hidden="true" />}
                  {...triggerProps}
                />
              )}
              items={[
                {
                  id: 'refresh-list',
                  label: 'Refresh conversations',
                  onSelect: triggerConvsReload,
                },
                {
                  id: 'open-info',
                  label: 'Workspace privacy details',
                  onSelect: () => setInfoDrawerOpen(true),
                },
                {
                  id: 'reset-filters',
                  label: 'Reset filters',
                  dividerBefore: true,
                  onSelect: () => {
                    setConvsLoading(true)
                    setConvsError(null)
                    setSearchQuery('')
                    setActiveTab('all')
                  },
                },
              ]}
            />
          </div>
        </header>

        <div className="p-3 space-y-2.5 border-b border-hairline">
          <SearchField
            label="Search conversations"
            placeholder="Search by display name"
            value={searchQuery}
            onChange={(value) => {
              setConvsLoading(true)
              setConvsError(null)
              setSearchQuery(value)
            }}
          />
          <Tabs
            label="Conversation categories"
            activeId={activeTab}
            onChange={(id) => {
              setConvsLoading(true)
              setConvsError(null)
              setActiveTab(id as ConversationFilter)
            }}
            items={[
              { id: 'all', label: 'All', badge: activeTab === 'all' ? conversations.length : undefined },
              {
                id: 'pinned',
                label: 'Pinned',
                badge: activeTab === 'pinned' ? conversations.length : pinnedCount || undefined,
              },
              {
                id: 'archived',
                label: 'Archived',
                badge: activeTab === 'archived' ? conversations.length : undefined,
              },
            ]}
          />
        </div>

        <div className="flex-1 overflow-y-auto">
          {!isConfigured ? (
            <EmptyState
              icon={<MessageSquare className="h-5 w-5" />}
              title="Backend API URL pending"
              description="Configure VITE_API_BASE_URL to load verified 1:1 conversations and real-time messaging."
              action={
                <Button variant="secondary" size="sm" onClick={() => setInfoDrawerOpen(true)}>
                  Inspect privacy guarantees
                </Button>
              }
            />
          ) : convsLoading ? (
            <div role="status" aria-busy="true" aria-label="Loading conversations">
              <ListRowSkeleton />
              <ListRowSkeleton />
              <ListRowSkeleton />
              <ListRowSkeleton />
            </div>
          ) : convsError ? (
            <ErrorState
              title="Conversations unavailable"
              message={convsError}
              onRetry={triggerConvsReload}
            />
          ) : conversations.length === 0 ? (
            <EmptyState
              icon={<MessageSquare className="h-5 w-5" />}
              title={
                searchQuery
                  ? 'No matching conversations'
                  : `No ${activeTab === 'all' ? '' : `${activeTab} `}conversations yet`
              }
              description={
                searchQuery
                  ? `No conversation display names match "${searchQuery}".`
                  : 'Authorized one-to-one threads appear here automatically without exposing phone numbers.'
              }
              action={
                searchQuery ? (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => {
                      setConvsLoading(true)
                      setSearchQuery('')
                    }}
                  >
                    Clear search
                  </Button>
                ) : (
                  <Button variant="secondary" size="sm" onClick={() => navigate('/contacts')}>
                    Contacts status
                  </Button>
                )
              }
            />
          ) : (
            <ul aria-label="Direct conversations" className="divide-y divide-hairline">
              {conversations.map((conv) => {
                const isSelected = conv.id === selectedConvId
                const cachedLast = conv.last_message
                  ? (messagesByConv[conv.id]?.find((m) => m.id === conv.last_message?.id) ??
                    conv.last_message)
                  : null
                const previewText = cachedLast
                  ? cachedLast.is_deleted
                    ? 'Message removed'
                    : cachedLast.is_encrypted &&
                        !(cachedLast.content || '').trim() &&
                        !(cachedLast.attachments?.length ?? 0)
                      ? 'Encrypted message'
                      : `${cachedLast.is_from_self ? 'You: ' : ''}${summarizeMessagePreview(cachedLast)}`
                  : 'No messages yet'
                const isMuted = Boolean(conv.muted_until && new Date(conv.muted_until) > new Date())
                const convTyping = peerTypingByConv[conv.id]

                return (
                  <li key={conv.id}>
                    <button
                      type="button"
                      onClick={() => handleSelectConversation(conv.id)}
                      aria-current={isSelected ? 'true' : undefined}
                      className={`flex w-full items-center gap-3 px-4 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-inset focus-visible:outline-focus-ring ${
                        isSelected
                          ? 'bg-active text-ink-primary'
                          : 'bg-surface hover:bg-subtle text-ink-primary'
                      }`}
                    >
                      <Avatar displayName={conv.peer_display_name} size="md" />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="flex items-center gap-1.5 truncate text-sm font-semibold text-ink-primary">
                            <span className="truncate">{conv.peer_display_name}</span>
                            {conv.is_pinned && (
                              <Pin className="h-3 w-3 shrink-0 text-ink-muted" aria-label="Pinned" />
                            )}
                            {isMuted && (
                              <BellOff className="h-3 w-3 shrink-0 text-ink-muted" aria-label="Muted" />
                            )}
                          </span>
                          <span className="shrink-0 text-[11px] text-ink-muted tabular-nums">
                            {formatConversationDate(conv.last_message_at ?? conv.created_at)}
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center justify-between gap-2">
                          <span
                            className={`truncate text-xs ${
                              convTyping ? 'font-medium text-accent' : 'text-ink-secondary'
                            }`}
                          >
                            {convTyping ? `${convTyping} is typing...` : previewText}
                          </span>
                          {conv.unread_count > 0 && (
                            <Badge variant="accent" className="shrink-0 tabular-nums">
                              {conv.unread_count}
                            </Badge>
                          )}
                        </div>
                      </div>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </div>

      {/* Right Active Thread Pane */}
      <div
        className={`${
          selectedConversation ? 'flex' : 'hidden lg:flex'
        } flex-1 flex-col bg-canvas min-w-0 min-h-0`}
      >
        {!selectedConversation ? (
          <>
            <div className="flex items-center justify-between border-b border-hairline bg-surface px-6 py-3.5">
              <div className="flex items-center gap-2 text-sm text-ink-secondary">
                <Lock className="h-4 w-4 text-accent" aria-hidden="true" />
                <span>Private messaging workspace</span>
              </div>
              <Button variant="ghost" size="sm" onClick={() => setInfoDrawerOpen(true)}>
                Architecture overview
              </Button>
            </div>

            <div className="flex flex-1 items-center justify-center p-8">
              <EmptyState
                icon={<Lock className="h-6 w-6" />}
                title="Select a conversation to begin"
                description="Personal threads identify contacts by display name only without exposing phone numbers or @handles."
                action={
                  <Button variant="primary" size="md" onClick={() => setInfoDrawerOpen(true)}>
                    Inspect privacy guarantees
                  </Button>
                }
                secondaryAction={
                  <Button variant="secondary" size="md" onClick={() => navigate('/privacy')}>
                    Privacy controls
                  </Button>
                }
              />
            </div>
          </>
        ) : (
          <>
            {/* Active Conversation Header */}
            <header className="flex items-center justify-between gap-3 border-b border-hairline bg-surface px-4 py-3 shrink-0">
              <div className="flex items-center gap-3 min-w-0">
                <div className="lg:hidden">
                  <IconButton
                    label="Back to conversations"
                    size="sm"
                    onClick={() => setSelectedConvId(null)}
                    icon={<ArrowLeft className="h-4 w-4" aria-hidden="true" />}
                  />
                </div>
                <Avatar displayName={selectedConversation.peer_display_name} size="sm" />
                <div className="min-w-0">
                  <h2 className="truncate text-sm font-semibold text-ink-primary">
                    {selectedConversation.peer_display_name}
                  </h2>
                  <p className="truncate text-xs text-ink-secondary" aria-live="polite">
                    {peerTypingName
                      ? `${peerTypingName} is typing...`
                      : selectedConversation.status === 'closed'
                        ? 'Conversation closed'
                        : shouldEncryptSelected || selectedConversation.e2ee_enabled
                          ? 'End-to-end encrypted'
                          : 'Direct thread'}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-1">
                <EncryptionStatusBadge
                  status={
                    selectedConvE2eeStatus?.encryption_status ??
                    (selectedConversation.e2ee_enabled ? 'encrypted_unverified' : 'setup_incomplete')
                  }
                  onClick={() => setInfoDrawerOpen(true)}
                  compact
                />
                {callCtx && (
                  <IconButton
                    label={`Audio call ${selectedConversation.peer_display_name}`}
                    size="sm"
                    disabled={
                      selectedConversation.status === 'closed' ||
                      !isConfigured ||
                      callCtx.hasActiveOrRingingCall
                    }
                    onClick={() => void callCtx.startAudioCall(selectedConversation.id)}
                    icon={<Phone className="h-4 w-4" aria-hidden="true" />}
                  />
                )}
                <IconButton
                  label={selectedConversation.is_pinned ? 'Unpin conversation' : 'Pin conversation'}
                  size="sm"
                  onClick={() =>
                    void handleUpdateConvPref(selectedConversation, {
                      is_pinned: !selectedConversation.is_pinned,
                    })
                  }
                  icon={
                    selectedConversation.is_pinned ? (
                      <PinOff className="h-4 w-4" aria-hidden="true" />
                    ) : (
                      <Pin className="h-4 w-4" aria-hidden="true" />
                    )
                  }
                />
                <IconButton
                  label={
                    selectedConversation.muted_until &&
                    new Date(selectedConversation.muted_until) > new Date()
                      ? 'Unmute notifications'
                      : 'Mute conversation for 8 hours'
                  }
                  size="sm"
                  onClick={() => {
                    const isMuted = Boolean(
                      selectedConversation.muted_until &&
                        new Date(selectedConversation.muted_until) > new Date(),
                    )
                    void handleUpdateConvPref(
                      selectedConversation,
                      isMuted
                        ? { clear_mute: true }
                        : {
                            muted_until: new Date(Date.now() + 8 * 3600 * 1000).toISOString(),
                          },
                    )
                  }}
                  icon={
                    selectedConversation.muted_until &&
                    new Date(selectedConversation.muted_until) > new Date() ? (
                      <Bell className="h-4 w-4" aria-hidden="true" />
                    ) : (
                      <BellOff className="h-4 w-4" aria-hidden="true" />
                    )
                  }
                />
                <IconButton
                  label={
                    selectedConversation.is_archived
                      ? 'Unarchive conversation'
                      : 'Archive conversation'
                  }
                  size="sm"
                  onClick={() =>
                    void handleUpdateConvPref(selectedConversation, {
                      is_archived: !selectedConversation.is_archived,
                    })
                  }
                  icon={
                    selectedConversation.is_archived ? (
                      <ArchiveRestore className="h-4 w-4" aria-hidden="true" />
                    ) : (
                      <Archive className="h-4 w-4" aria-hidden="true" />
                    )
                  }
                />
              </div>
            </header>

            {/* Message History Log */}
            <div
              role="log"
              aria-label={`Messages with ${selectedConversation.peer_display_name}`}
              aria-live="off"
              className="flex-1 overflow-y-auto px-4 py-4 space-y-3"
            >
              {selectedConvE2eeStatus?.verification?.identity_changed && (
                <div
                  role="alert"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-3.5 py-2.5 text-xs text-danger"
                >
                  <span>
                    {selectedConversation.peer_display_name}&apos;s encryption key changed. Verify
                    their safety number before sending new messages.
                  </span>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => setInfoDrawerOpen(true)}
                  >
                    Review key change
                  </Button>
                </div>
              )}
              {hasMoreByConv[selectedConversation.id] && (
                <div className="flex justify-center">
                  <Button
                    variant="secondary"
                    size="sm"
                    loading={loadingOlder}
                    onClick={() => void handleLoadOlder()}
                  >
                    Load earlier messages
                  </Button>
                </div>
              )}

              {messagesLoading && activeMessages.length === 0 ? (
                <div role="status" className="space-y-3" aria-busy="true" aria-label="Loading messages">
                  <ListRowSkeleton />
                  <ListRowSkeleton />
                </div>
              ) : messagesError && activeMessages.length === 0 ? (
                <ErrorState
                  title="Message history unavailable"
                  message={messagesError}
                  onRetry={() => {
                    setMessagesLoading(true)
                    setMessagesError(null)
                    void loadConversationHistory(selectedConversation.id)
                  }}
                />
              ) : activeMessages.length === 0 ? (
                <EmptyState
                  icon={<MessageSquare className="h-5 w-5" />}
                  title="No messages yet"
                  description={`Send the first message to ${selectedConversation.peer_display_name}.`}
                />
              ) : (
                activeMessages.map((msg) => (
                  <MessageBubble
                    key={msg.client_message_id || msg.id}
                    message={msg}
                    onReply={(target) => {
                      setEditTarget(null)
                      setReplyTarget(target)
                      composerRef.current?.focus()
                    }}
                    onEdit={(target) => {
                      setReplyTarget(null)
                      setEditTarget(target)
                      setDraftText(target.content)
                      composerRef.current?.focus()
                    }}
                    onDelete={(target, scope) => setDeleteDialog({ message: target, scope })}
                    onForward={(target) => setForwardTarget(target)}
                    onReact={(target, emoji) => void handleReact(target, emoji)}
                    onRetryFailed={(target) => void handleRetryFailed(target)}
                    onDiscardFailed={handleDiscardFailed}
                  />
                ))
              )}
              <div ref={threadEndRef} />
            </div>

            {/* Reply / Edit Banner + Composer */}
            <form
              onSubmit={(ev) => void handleComposerSubmit(ev)}
              onDragOver={(ev) => {
                if (selectedConversation.status !== 'closed' && !editTarget) {
                  ev.preventDefault()
                }
              }}
              onDrop={(ev) => {
                if (selectedConversation.status === 'closed' || editTarget) return
                if (ev.dataTransfer?.files?.length) {
                  ev.preventDefault()
                  mediaQueue.stageFiles(ev.dataTransfer.files)
                }
              }}
              className="border-t border-hairline bg-surface p-3 shrink-0"
            >
              {wsStatus === 'reconnecting' && (
                <div
                  role="status"
                  className="mb-2 rounded-[var(--radius-sm)] bg-warning-bg px-3 py-1.5 text-xs text-warning"
                >
                  Connection interrupted — reconnecting automatically. Messages sent now queue and sync cleanly.
                </div>
              )}

              <StagedAttachmentsTray
                items={mediaQueue.stagedItems}
                validationError={mediaQueue.validationError}
                onClearError={mediaQueue.clearValidationError}
                onRetry={mediaQueue.retryUpload}
                onRemove={(localId) => {
                  void mediaQueue.removeDraft(localId)
                }}
              />

              {replyTarget && (
                <div className="mb-2 flex items-center justify-between gap-2 rounded-[var(--radius-md)] border-l-2 border-accent bg-canvas px-3 py-2 text-xs">
                  <div className="min-w-0">
                    <p className="font-medium text-ink-primary">
                      Replying to{' '}
                      {replyTarget.is_from_self ? 'your message' : replyTarget.sender_display_name}
                    </p>
                    <p className="truncate text-ink-secondary">{replyTarget.content}</p>
                  </div>
                  <IconButton
                    label="Cancel reply"
                    size="sm"
                    onClick={() => setReplyTarget(null)}
                    icon={<X className="h-3.5 w-3.5" aria-hidden="true" />}
                  />
                </div>
              )}

              {editTarget && (
                <div className="mb-2 flex items-center justify-between gap-2 rounded-[var(--radius-md)] border-l-2 border-accent bg-canvas px-3 py-2 text-xs">
                  <div className="min-w-0">
                    <p className="font-medium text-ink-primary">Editing message</p>
                    <p className="truncate text-ink-secondary">{editTarget.content}</p>
                  </div>
                  <IconButton
                    label="Cancel editing"
                    size="sm"
                    onClick={() => {
                      setEditTarget(null)
                      setDraftText('')
                    }}
                    icon={<X className="h-3.5 w-3.5" aria-hidden="true" />}
                  />
                </div>
              )}

              <div className="flex flex-wrap items-end gap-1.5 sm:gap-2">
                {!editTarget && (
                  <div className="flex items-center gap-1 shrink-0">
                    <AttachmentPickerButton
                      disabled={selectedConversation.status === 'closed'}
                      onSelectFiles={(files, cat) => mediaQueue.stageFiles(files, cat)}
                    />
                    <VoiceRecorderControl
                      disabled={selectedConversation.status === 'closed'}
                      onAttachVoice={(file, durationMs) =>
                        mediaQueue.stageFiles([file], 'voice', durationMs)
                      }
                      onError={handleMediaUploadRejected}
                    />
                  </div>
                )}
                <label htmlFor="chat-message-composer" className="sr-only">
                  Message text
                </label>
                <textarea
                  id="chat-message-composer"
                  ref={composerRef}
                  rows={1}
                  maxLength={4000}
                  value={draftText}
                  onChange={(ev) => handleDraftChange(ev.target.value)}
                  onKeyDown={handleComposerKeyDown}
                  disabled={selectedConversation.status === 'closed'}
                  placeholder={
                    selectedConversation.status === 'closed'
                      ? 'This conversation is closed'
                      : `Message ${selectedConversation.peer_display_name}`
                  }
                  className="min-h-[42px] min-w-[140px] max-h-32 flex-1 resize-y rounded-[var(--radius-md)] border border-hairline bg-canvas px-3 py-2 text-sm text-ink-primary placeholder:text-ink-muted focus:border-accent focus:outline-none disabled:opacity-60"
                />
                <Button
                  type="submit"
                  variant="primary"
                  size="md"
                  disabled={
                    selectedConversation.status === 'closed' ||
                    (editTarget
                      ? !draftText.trim()
                      : (!draftText.trim() && mediaQueue.readyAttachmentIds.length === 0) ||
                        mediaQueue.hasPendingUploads)
                  }
                  aria-label={editTarget ? 'Save edited message' : 'Send message'}
                >
                  <Send className="h-4 w-4 sm:mr-1.5" aria-hidden="true" />
                  <span className="hidden sm:inline">{editTarget ? 'Save' : 'Send'}</span>
                </Button>
              </div>
              {draftText.length >= 3600 && (
                <p className="mt-1 text-right text-[11px] text-ink-muted tabular-nums">
                  {draftText.length} / 4000
                </p>
              )}
            </form>
          </>
        )}
      </div>

      <ConfirmationDialog
        isOpen={Boolean(deleteDialog)}
        onClose={() => {
          if (!deleteSubmitting) setDeleteDialog(null)
        }}
        onConfirm={() => void handleConfirmDelete()}
        title={
          deleteDialog?.scope === 'everyone'
            ? 'Delete message for everyone?'
            : 'Delete message for you?'
        }
        description={
          deleteDialog?.scope === 'everyone'
            ? 'This removes the message content permanently for both participants.'
            : 'This hides the message only from your account across your devices.'
        }
        confirmLabel={deleteDialog?.scope === 'everyone' ? 'Delete for everyone' : 'Delete for me'}
        variant="danger"
        loading={deleteSubmitting}
      />

      <ForwardMessageDialog
        isOpen={Boolean(forwardTarget)}
        onClose={() => setForwardTarget(null)}
        availableConversations={conversations}
        currentConversationId={selectedConvId}
        infoNote={
          forwardTarget?.is_encrypted
            ? 'Encrypted messages are re-encrypted client-side for the destination session.'
            : undefined
        }
        onForwardToConversation={async (targetConvId) => {
          if (!forwardTarget) return
          try {
            const targetConv = conversations.find((c) => c.id === targetConvId)
            const targetStatus =
              targetConvId === selectedConvId
                ? selectedConvE2eeStatus
                : e2ee?.isReady
                  ? await e2ee.getConversationStatus(targetConvId).catch(() => null)
                  : null
            const targetUsesE2ee = Boolean(
              e2ee?.isReady &&
                e2ee.deviceIdentity?.trustState === 'active' &&
                (targetConv?.e2ee_enabled ||
                  targetStatus?.e2ee_enabled ||
                  targetStatus?.devices.some((d) => !d.is_self_device && d.owner_role !== 'self')),
            )

            if ((targetConv?.e2ee_enabled || forwardTarget.is_encrypted) && !targetUsesE2ee) {
              throw new Error('Verify your active E2EE device before forwarding encrypted messages.')
            }

            let forwarded: ChatMessageItem
            if (targetUsesE2ee && e2ee) {
              if (forwardTarget.attachments && forwardTarget.attachments.length > 0) {
                throw new Error(
                  'Encrypted attachments cannot be server-forwarded directly. Download and attach them inside the destination thread instead.',
                )
              }
              const clientMsgId =
                typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
                  ? crypto.randomUUID()
                  : `fwd-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
              const fwdPayload: E2eeAppPayloadV1 = {
                v: 1,
                text: forwardTarget.content,
              }
              const enc = await e2ee.encryptConversationPayload(targetConvId, fwdPayload, clientMsgId)
              const persisted = await api.sendMessageRest(targetConvId, {
                content: '',
                client_message_id: clientMsgId,
                encryption_version: 1,
                mls_epoch: enc.mls_epoch,
                sender_device_id: enc.sender_device_id,
                ciphertext_b64: enc.ciphertext_b64,
                is_forwarded: true,
              })
              await e2ee.cacheSentPlaintext(persisted.id, persisted.edited_at, fwdPayload)
              forwarded = {
                ...persisted,
                content: fwdPayload.text,
              }
            } else {
              forwarded = await api.forwardMessage(forwardTarget.id, {
                target_conversation_id: targetConvId,
              })
            }

            setMessagesByConv((prev) => ({
              ...prev,
              [targetConvId]: mergeSortedMessages(prev[targetConvId] ?? [], [forwarded]),
            }))
            setConversations((prev) =>
              prev.map((c) =>
                c.id === targetConvId
                  ? {
                      ...c,
                      e2ee_enabled: forwarded.is_encrypted ? true : c.e2ee_enabled,
                      last_seq: Math.max(c.last_seq, forwarded.seq_num),
                      last_message: forwarded,
                      last_message_at: forwarded.created_at,
                    }
                  : c,
              ),
            )
            showToast({
              title: 'Message forwarded',
              description: 'Delivered to selected conversation.',
              variant: 'success',
            })
          } catch (err: unknown) {
            showToast({
              title: 'Forward failed',
              description:
                err instanceof Error ? err.message : 'Unable to forward message right now.',
              variant: 'danger',
            })
            throw err
          }
        }}
      />

      <SecurityDetailsDrawer
        isOpen={infoDrawerOpen}
        onClose={() => setInfoDrawerOpen(false)}
        targetType="direct_conversation"
        targetId={selectedConvId ?? undefined}
        targetName={selectedConversation?.peer_display_name ?? 'Conversation'}
        conversationStatus={selectedConvE2eeStatus}
        onVerifySafetyNumber={
          selectedConvId && e2ee
            ? async (safetyNumber60) => {
                await e2ee.verifyConversationPeer(selectedConvId, safetyNumber60)
                const refreshed = await e2ee.getConversationStatus(selectedConvId, true)
                if (refreshed) {
                  setConvE2eeStatusByConv((prev) => ({ ...prev, [selectedConvId]: refreshed }))
                }
              }
            : undefined
        }
        onInitializeOrRekey={
          selectedConvId && e2ee
            ? async () => {
                const refreshed = await e2ee.initializeOrRekeyConversation(selectedConvId)
                if (refreshed) {
                  setConvE2eeStatusByConv((prev) => ({ ...prev, [selectedConvId]: refreshed }))
                }
              }
            : undefined
        }
        onRebootstrapSession={
          selectedConvId && e2ee
            ? async () => {
                await e2ee.rebootstrapSession('direct_conversation', selectedConvId)
                const refreshed = await e2ee.getConversationStatus(selectedConvId, true)
                if (refreshed) {
                  setConvE2eeStatusByConv((prev) => ({ ...prev, [selectedConvId]: refreshed }))
                }
              }
            : undefined
        }
      />
    </section>
  )
}
