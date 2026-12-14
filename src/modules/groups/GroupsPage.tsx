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
  ArrowLeft,
  KeyRound,
  Phone,
  Plus,
  Send,
  SlidersHorizontal,
  Users,
  X,
} from 'lucide-react'
import {
  Badge,
  Button,
  ConfirmationDialog,
  EmptyState,
  ErrorState,
  IconButton,
  ListRowSkeleton,
  SearchField,
  Tabs,
} from '../../components/ui'
import { useToast } from '../../hooks/useAppContexts'
import {
  ApiClientError,
  backendApi,
  type GroupE2eeStatusDto,
  type GroupInvitationDto,
  type GroupMessageDto,
  type GroupMessagesResponseDto,
  type GroupOrdinaryRosterMemberDto,
  type RedeemGroupInvitationResultDto,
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
import { GroupPhotoAvatar } from '../media/components/GroupPhotoControl'
import { VoiceRecorderControl } from '../media/components/VoiceRecorderControl'
import { summarizeMessagePreview } from '../media/types'
import { useAttachmentQueue } from '../media/useAttachmentQueue'
import { MessageBubble } from '../chats/components/MessageBubble'
import { type ServerWsEvent, type WsConnectionStatus } from '../chats/types'
import {
  connectionStatusBadge,
  formatConversationDate,
  getApiErrorMessage,
  mergeSortedMessages,
} from '../chats/utils'
import { ChatWebSocketClient, type WebSocketLike } from '../chats/wsClient'
import { useOptionalCall } from '../calls/callContextDef'
import { GroupRosterDrawer } from './GroupRosterDrawer'
import { CreateGroupDialog } from './components/CreateGroupDialog'
import { GroupInvitesModal } from './components/GroupInvitesModal'
import { GroupSettingsDrawer } from './components/GroupSettingsDrawer'
import {
  type GroupConversationItem,
  type GroupFilter,
  type GroupMessageItem,
  type GroupOutboxEntry,
} from './types'

export interface GroupsPageProps {
  api?: typeof backendApi
  wsBaseUrl?: string
  createWebSocket?: (url: string) => WebSocketLike
}

async function fetchGroupsSnapshot(
  api: typeof backendApi,
  filter: GroupFilter,
  searchQuery: string,
  signal?: AbortSignal,
) {
  const [gRes, pRes] = await Promise.all([
    api.listGroups({ filter, q: searchQuery || undefined }, signal),
    api.listPendingGroupInvitations(signal).catch(() => ({ results: [] })),
  ])
  return { groups: gRes.results, pendingInvites: pRes.results }
}

async function fetchGroupRosterSnapshot(api: typeof backendApi, groupId: string) {
  const res = await api.getOrdinaryGroupMembers(groupId)
  const refreshed = await api.getGroupDetail(groupId).catch(() => null)
  return { members: res.members, refreshed }
}

export default function GroupsPage({
  api = backendApi,
  wsBaseUrl,
  createWebSocket,
}: GroupsPageProps = {}) {
  const { showToast } = useToast()
  const callCtx = useOptionalCall()
  const e2ee = useOptionalE2ee()
  const isConfigured = api.isConfigured
  const resolvedApiBase = wsBaseUrl ?? readApiEnvConfig().baseUrl ?? ''

  const [searchQuery, setSearchQuery] = useState('')
  const [activeTab, setActiveTab] = useState<GroupFilter>('all')
  const [groups, setGroups] = useState<GroupConversationItem[]>([])
  const [groupsLoading, setGroupsLoading] = useState(() => isConfigured)
  const [groupsError, setGroupsError] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)
  const [grpE2eeStatusByGroup, setGrpE2eeStatusByGroup] = useState<
    Record<string, GroupE2eeStatusDto>
  >({})

  const [selectedGroupId, setSelectedGroupId] = useState<string | null>(null)
  const [messagesByGroup, setMessagesByGroup] = useState<Record<string, GroupMessageItem[]>>({})
  const [hasMoreByGroup, setHasMoreByGroup] = useState<Record<string, boolean>>({})
  const [messagesLoading, setMessagesLoading] = useState(false)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [messagesError, setMessagesError] = useState<string | null>(null)

  const [ordinaryRosterByGroup, setOrdinaryRosterByGroup] = useState<
    Record<string, GroupOrdinaryRosterMemberDto[]>
  >({})
  const [pendingInvites, setPendingInvites] = useState<GroupInvitationDto[]>([])

  const [wsStatus, setWsStatus] = useState<WsConnectionStatus>('disconnected')
  const [typingByGroup, setTypingByGroup] = useState<Record<string, string | null>>({})

  const [draftText, setDraftText] = useState('')
  const [replyTarget, setReplyTarget] = useState<GroupMessageItem | null>(null)
  const [editTarget, setEditTarget] = useState<GroupMessageItem | null>(null)
  const [deleteDialog, setDeleteDialog] = useState<{
    message: GroupMessageItem
    scope: 'me' | 'everyone'
  } | null>(null)
  const [deleteSubmitting, setDeleteSubmitting] = useState(false)

  const [rosterOpen, setRosterOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [securityDrawerOpen, setSecurityDrawerOpen] = useState(false)
  const [createGroupOpen, setCreateGroupOpen] = useState(false)
  const [invitesModalOpen, setInvitesModalOpen] = useState(false)

  const wsClientRef = useRef<ChatWebSocketClient | null>(null)
  const outboxRef = useRef<GroupOutboxEntry[]>([])
  const pendingPayloadsRef = useRef<Map<string, E2eeAppPayloadV1>>(new Map())
  const selectedGroupIdRef = useRef<string | null>(null)
  const messagesRef = useRef<Record<string, GroupMessageItem[]>>({})
  const lastTypingSentAtRef = useRef<Record<string, number>>({})
  const typingExpireTimersRef = useRef<Record<string, number>>({})
  const composerRef = useRef<HTMLTextAreaElement | null>(null)
  const threadEndRef = useRef<HTMLDivElement | null>(null)

  const selectedGroup = useMemo(
    () => groups.find((g) => g.id === selectedGroupId) ?? null,
    [groups, selectedGroupId],
  )

  const selectedGrpE2eeStatus = selectedGroupId
    ? (grpE2eeStatusByGroup[selectedGroupId] ?? null)
    : null

  const shouldEncryptSelected = Boolean(
    selectedGroup &&
      e2ee?.isReady &&
      e2ee.deviceIdentity?.trustState === 'active' &&
      (selectedGroup.e2ee_enabled ||
        selectedGrpE2eeStatus?.e2ee_enabled ||
        selectedGrpE2eeStatus?.devices.some((d) => !d.is_self_device && d.owner_role !== 'self')),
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
    targetType: 'group',
    targetId: selectedGroupId,
    encryptClientSide: shouldEncryptSelected,
    onWsNotify: handleMediaWsNotify,
    onUploadRejected: handleMediaUploadRejected,
  })
  const { applyServerUploadEvent: applyMediaServerEvent } = mediaQueue

  useEffect(() => {
    selectedGroupIdRef.current = selectedGroupId
  }, [selectedGroupId])

  useEffect(() => {
    messagesRef.current = messagesByGroup
  }, [messagesByGroup])

  const activeMessages = useMemo(
    () =>
      resolveReplyExcerptsLocally(
        selectedGroupId ? (messagesByGroup[selectedGroupId] ?? []) : [],
        summarizeMessagePreview,
      ),
    [messagesByGroup, selectedGroupId],
  )

  useEffect(() => {
    if (!selectedGroupId || !isConfigured || !e2ee?.isReady) return
    let active = true
    void e2ee
      .getGroupStatus(selectedGroupId, true)
      .then((st) => {
        if (!active || !st) return
        setGrpE2eeStatusByGroup((prev) => ({ ...prev, [selectedGroupId]: st }))
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [selectedGroupId, isConfigured, e2ee, e2ee?.isReady, e2ee?.statusVersion])

  const hydrateGroupMessagesList = useCallback(
    (groupId: string, items: GroupMessageDto[]): Promise<GroupMessageItem[]> =>
      hydrateEncryptedMessages(
        items,
        messagesRef.current[groupId] ?? [],
        pendingPayloadsRef.current,
        e2ee,
        (msg) => e2ee!.decryptGroupMessage(msg),
      ),
    [e2ee],
  )

  useEffect(() => {
    if (!selectedGroupId || !e2ee?.isReady) return
    const currentList = messagesRef.current[selectedGroupId] ?? []
    const pendingRecoveries = currentList.filter(
      (m) => m.is_encrypted && !m.is_deleted && Boolean(m.decryptError),
    )
    if (pendingRecoveries.length === 0) return
    let active = true
    void hydrateGroupMessagesList(selectedGroupId, pendingRecoveries).then((recovered) => {
      if (!active) return
      setMessagesByGroup((prev) => ({
        ...prev,
        [selectedGroupId]: mergeSortedMessages(prev[selectedGroupId] ?? [], recovered),
      }))
    })
    return () => {
      active = false
    }
  }, [selectedGroupId, e2ee?.isReady, e2ee?.statusVersion, hydrateGroupMessagesList])

  const loadGroups = useCallback(
    async (signal?: AbortSignal) => {
      if (!isConfigured) return
      try {
        const snapshot = await fetchGroupsSnapshot(api, activeTab, searchQuery, signal)
        if (signal?.aborted) return
        setGroups(snapshot.groups)
        setPendingInvites(snapshot.pendingInvites)
        setGroupsError(null)
        setGroupsLoading(false)
      } catch (err: unknown) {
        if (signal?.aborted || (err instanceof ApiClientError && err.kind === 'aborted')) return
        setGroupsError(getApiErrorMessage(err, 'Unable to load groups right now.'))
        setGroupsLoading(false)
      }
    },
    [activeTab, api, isConfigured, searchQuery],
  )

  useEffect(() => {
    if (!isConfigured) return
    const controller = new AbortController()
    let active = true
    fetchGroupsSnapshot(api, activeTab, searchQuery, controller.signal)
      .then((snapshot) => {
        if (!active || controller.signal.aborted) return
        setGroups(snapshot.groups)
        setPendingInvites(snapshot.pendingInvites)
        setGroupsError(null)
        setGroupsLoading(false)
      })
      .catch((err: unknown) => {
        if (
          !active ||
          controller.signal.aborted ||
          (err instanceof ApiClientError && err.kind === 'aborted')
        ) {
          return
        }
        setGroupsError(getApiErrorMessage(err, 'Unable to load groups right now.'))
        setGroupsLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [activeTab, api, isConfigured, reloadNonce, searchQuery])

  const ackGroupRead = useCallback(
    async (groupId: string, upToSeq: number) => {
      if (upToSeq <= 0 || !isConfigured) return
      const sentViaWs = wsClientRef.current?.sendJson({
        type: 'group.message.read',
        group_id: groupId,
        up_to_seq: upToSeq,
      })
      if (!sentViaWs) {
        try {
          await api.ackGroupRead(groupId, upToSeq)
        } catch {
          // Recovered cleanly on reconnect.
        }
      }
      setGroups((prev) =>
        prev.map((g) =>
          g.id === groupId
            ? {
                ...g,
                last_read_seq: Math.max(g.last_read_seq, upToSeq),
                unread_count: Math.max(0, g.last_seq - Math.max(g.last_read_seq, upToSeq)),
              }
            : g,
        ),
      )
    },
    [api, isConfigured],
  )

  const ackGroupDelivered = useCallback(
    async (groupId: string, upToSeq: number) => {
      if (upToSeq <= 0 || !isConfigured) return
      const sentViaWs = wsClientRef.current?.sendJson({
        type: 'group.message.delivered',
        group_id: groupId,
        up_to_seq: upToSeq,
      })
      if (!sentViaWs) {
        try {
          await api.ackGroupDelivered(groupId, upToSeq)
        } catch {
          // Best-effort delivery sync.
        }
      }
    },
    [api, isConfigured],
  )

  const applyGroupHistoryResponse = useCallback(
    async (groupId: string, res: GroupMessagesResponseDto, isBackfill: boolean) => {
      setMessagesError(null)
      const hydrated = await hydrateGroupMessagesList(groupId, res.messages)
      setMessagesByGroup((prev) => ({
        ...prev,
        [groupId]: mergeSortedMessages(prev[groupId] ?? [], hydrated),
      }))
      if (!isBackfill) {
        setHasMoreByGroup((prev) => ({ ...prev, [groupId]: res.has_more }))
      }
      const hasIncoming = res.messages.some((m) => !m.is_from_self && m.seq_num > 0)
      if (hasIncoming && res.last_seq > 0) {
        if (selectedGroupIdRef.current === groupId) {
          await ackGroupRead(groupId, res.last_seq)
        } else {
          await ackGroupDelivered(groupId, res.last_seq)
        }
      }
    },
    [ackGroupDelivered, ackGroupRead, hydrateGroupMessagesList],
  )

  const loadOrdinaryRoster = useCallback(
    async (groupId: string) => {
      if (!isConfigured) return
      try {
        const snapshot = await fetchGroupRosterSnapshot(api, groupId)
        setOrdinaryRosterByGroup((prev) => ({ ...prev, [groupId]: snapshot.members }))
        if (snapshot.refreshed) {
          const refreshedGroup = snapshot.refreshed
          setGroups((prev) => prev.map((g) => (g.id === refreshedGroup.id ? refreshedGroup : g)))
        }
        if (e2ee?.isReady) {
          const st = await e2ee.getGroupStatus(groupId, true).catch(() => null)
          if (st) {
            setGrpE2eeStatusByGroup((prev) => ({ ...prev, [groupId]: st }))
          }
        }
      } catch {
        // Ignore if user no longer belongs to group.
      }
    },
    [api, e2ee, isConfigured],
  )

  useEffect(() => {
    if (!selectedGroupId || !isConfigured) return
    let active = true
    api
      .getGroupMessages(selectedGroupId, { limit: 50 })
      .then(async (res) => {
        if (!active) return
        await applyGroupHistoryResponse(selectedGroupId, res, false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof ApiClientError && err.kind === 'aborted')) return
        setMessagesError(getApiErrorMessage(err, 'Unable to load group message history.'))
      })
      .finally(() => {
        if (active) setMessagesLoading(false)
      })

    fetchGroupRosterSnapshot(api, selectedGroupId)
      .then((snapshot) => {
        if (!active) return
        setOrdinaryRosterByGroup((prev) => ({ ...prev, [selectedGroupId]: snapshot.members }))
        if (snapshot.refreshed) {
          const refreshedGroup = snapshot.refreshed
          setGroups((prev) => prev.map((g) => (g.id === refreshedGroup.id ? refreshedGroup : g)))
        }
      })
      .catch(() => {
        // Ignore if user no longer belongs to group.
      })

    wsClientRef.current?.sendJson({ type: 'group.subscribe', group_id: selectedGroupId })
    return () => {
      active = false
    }
  }, [api, applyGroupHistoryResponse, isConfigured, selectedGroupId])

  const submitOutboxEntry = useCallback(
    async (entry: GroupOutboxEntry) => {
      const wsFrame = {
        type: 'group.message.send',
        group_id: entry.group_id,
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
            }
          : {}),
      }
      const frameBytes = new TextEncoder().encode(JSON.stringify(wsFrame)).length
      const sentViaWs =
        frameBytes < 12_288 ? wsClientRef.current?.sendJson(wsFrame) : false
      if (sentViaWs) return

      const sendViaRest = async (currentEntry: GroupOutboxEntry) =>
        api.sendGroupMessageRest(currentEntry.group_id, {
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
              }
            : {}),
        })

      try {
        let persisted: GroupMessageDto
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
            await e2ee.getGroupStatus(entry.group_id, true)
            const reenc = await e2ee.encryptGroupPayload(
              entry.group_id,
              pendingPayload,
              entry.client_message_id,
            )
            persisted = await sendViaRest({
              ...entry,
              encryption_version: 1,
              mls_epoch: reenc.mls_epoch,
              sender_device_id: reenc.sender_device_id,
              ciphertext_b64: reenc.ciphertext_b64,
            })
          } else {
            throw err
          }
        }
        const [hydrated] = await hydrateGroupMessagesList(entry.group_id, [persisted])
        outboxRef.current = outboxRef.current.filter(
          (item) => item.client_message_id !== entry.client_message_id,
        )
        pendingPayloadsRef.current.delete(entry.client_message_id)
        const resolved = hydrated ?? persisted
        setMessagesByGroup((prev) => ({
          ...prev,
          [entry.group_id]: mergeSortedMessages(prev[entry.group_id] ?? [], [resolved]),
        }))
        setGroups((prev) =>
          prev.map((g) =>
            g.id === entry.group_id
              ? {
                  ...g,
                  e2ee_enabled: resolved.is_encrypted ? true : g.e2ee_enabled,
                  last_seq: Math.max(g.last_seq, resolved.seq_num),
                  last_message: resolved,
                  last_message_at: resolved.created_at,
                }
              : g,
          ),
        )
      } catch (err: unknown) {
        const errMsg = getApiErrorMessage(err, 'Message delivery failed.')
        setMessagesByGroup((prev) => ({
          ...prev,
          [entry.group_id]: (prev[entry.group_id] ?? []).map((m) =>
            m.client_message_id === entry.client_message_id
              ? { ...m, status: 'failed', errorMessage: errMsg }
              : m,
          ),
        }))
      }
    },
    [api, e2ee, hydrateGroupMessagesList],
  )

  const handleWsEvent = useCallback(
    (event: ServerWsEvent) => {
      switch (event.type) {
        case 'auth.ready': {
          const activeGid = selectedGroupIdRef.current
          if (activeGid) {
            const loaded = messagesRef.current[activeGid] ?? []
            const maxSeq = loaded.reduce((acc, m) => Math.max(acc, m.seq_num), 0)
            wsClientRef.current?.sendJson({ type: 'group.subscribe', group_id: activeGid })
            wsClientRef.current?.sendJson({
              type: 'group.sync',
              group_id: activeGid,
              after_seq: maxSeq,
            })
          }
          const queued = [...outboxRef.current]
          for (const entry of queued) {
            void submitOutboxEntry(entry)
          }
          return
        }

        case 'group.ready': {
          const gid = event.group_id
          void hydrateGroupMessagesList(gid, event.messages).then((hydrated) => {
            setMessagesByGroup((prev) => ({
              ...prev,
              [gid]: mergeSortedMessages(prev[gid] ?? [], hydrated),
            }))
          })
          setHasMoreByGroup((prev) => ({ ...prev, [gid]: event.has_more }))
          setOrdinaryRosterByGroup((prev) => ({ ...prev, [gid]: event.roster }))
          return
        }

        case 'group.message.sent': {
          const gid = event.group_id
          const msg = event.message
          outboxRef.current = outboxRef.current.filter(
            (e) => e.client_message_id !== event.client_message_id,
          )
          void hydrateGroupMessagesList(gid, [msg]).then(([hydrated]) => {
            pendingPayloadsRef.current.delete(event.client_message_id)
            const resolved = hydrated ?? msg
            setMessagesByGroup((prev) => ({
              ...prev,
              [gid]: mergeSortedMessages(prev[gid] ?? [], [resolved]),
            }))
            setGroups((prev) =>
              prev.map((g) =>
                g.id === gid
                  ? {
                      ...g,
                      e2ee_enabled: resolved.is_encrypted ? true : g.e2ee_enabled,
                      last_seq: Math.max(g.last_seq, resolved.seq_num),
                      last_message: resolved,
                      last_message_at: resolved.created_at,
                    }
                  : g,
              ),
            )
          })
          return
        }

        case 'group.message.created': {
          const gid = event.group_id
          const msg = event.message
          const isActive = selectedGroupIdRef.current === gid
          void hydrateGroupMessagesList(gid, [msg]).then(([hydrated]) => {
            const resolved = hydrated ?? msg
            setMessagesByGroup((prev) => ({
              ...prev,
              [gid]: mergeSortedMessages(prev[gid] ?? [], [resolved]),
            }))
            if (!resolved.is_from_self) {
              if (isActive) {
                void ackGroupRead(gid, resolved.seq_num)
              } else {
                void ackGroupDelivered(gid, resolved.seq_num)
              }
            }
            setGroups((prev) => {
              const exists = prev.some((g) => g.id === gid)
              if (!exists) {
                void loadGroups()
                return prev
              }
              return prev.map((g) =>
                g.id === gid
                  ? {
                      ...g,
                      e2ee_enabled: resolved.is_encrypted ? true : g.e2ee_enabled,
                      last_seq: Math.max(g.last_seq, resolved.seq_num),
                      last_message: resolved,
                      last_message_at: resolved.created_at,
                      unread_count:
                        !resolved.is_from_self && !isActive
                          ? g.unread_count + 1
                          : isActive
                            ? 0
                            : g.unread_count,
                    }
                  : g,
              )
            })
          })
          return
        }

        case 'group.message.delivered': {
          setMessagesByGroup((prev) => ({
            ...prev,
            [event.group_id]: (prev[event.group_id] ?? []).map((m) =>
              m.is_from_self && m.seq_num > 0 && m.seq_num <= event.up_to_seq && m.status === 'sent'
                ? { ...m, status: 'delivered', delivered_at: event.delivered_at }
                : m,
            ),
          }))
          return
        }

        case 'group.message.read': {
          setMessagesByGroup((prev) => ({
            ...prev,
            [event.group_id]: (prev[event.group_id] ?? []).map((m) =>
              m.is_from_self &&
              m.seq_num > 0 &&
              m.seq_num <= event.up_to_seq &&
              (m.status === 'sent' || m.status === 'delivered')
                ? { ...m, status: 'read', seen_at: event.seen_at }
                : m,
            ),
          }))
          return
        }

        case 'group.message.updated': {
          const gid = event.group_id
          const msg = event.message
          void hydrateGroupMessagesList(gid, [msg]).then(([hydrated]) => {
            pendingPayloadsRef.current.delete(msg.client_message_id)
            setMessagesByGroup((prev) => ({
              ...prev,
              [gid]: mergeSortedMessages(prev[gid] ?? [], [hydrated ?? msg]),
            }))
          })
          return
        }

        case 'group.message.deleted': {
          setMessagesByGroup((prev) => {
            const cur = prev[event.group_id] ?? []
            const updated =
              event.scope === 'me'
                ? cur.filter((m) => m.id !== event.message_id)
                : cur.map((m) =>
                    m.id === event.message_id
                      ? {
                          ...m,
                          content: '',
                          attachments: [],
                          is_deleted: true,
                          deleted_at: event.deleted_at,
                          reply_to: null,
                          reactions: [],
                        }
                      : m,
                  )
            return { ...prev, [event.group_id]: updated }
          })
          return
        }

        case 'group.message.reaction.updated': {
          setMessagesByGroup((prev) => ({
            ...prev,
            [event.group_id]: (prev[event.group_id] ?? []).map((m) =>
              m.id === event.message_id ? { ...m, reactions: event.reactions } : m,
            ),
          }))
          return
        }

        case 'group.roster.sync': {
          setOrdinaryRosterByGroup((prev) => ({ ...prev, [event.group_id]: event.members }))
          setGroups((prev) =>
            prev.map((g) =>
              g.id === event.group_id ? { ...g, member_count: event.members.length } : g,
            ),
          )
          return
        }

        case 'group.member.removed': {
          if (event.self_removed) {
            setGroups((prev) => prev.filter((g) => g.id !== event.group_id))
            if (selectedGroupIdRef.current === event.group_id) {
              setSelectedGroupId(null)
              setRosterOpen(false)
              setSettingsOpen(false)
            }
            showToast({ title: 'Removed from group', variant: 'info' })
          }
          return
        }

        case 'group.member.added':
        case 'group.member.left':
        case 'group.admin.changed': {
          void loadOrdinaryRoster(event.group_id)
          return
        }

        case 'group.updated': {
          if (event.reason === 'group_deleted') {
            setGroups((prev) => prev.filter((g) => g.id !== event.group_id))
            if (selectedGroupIdRef.current === event.group_id) {
              setSelectedGroupId(null)
              setRosterOpen(false)
              setSettingsOpen(false)
            }
          } else if (event.group) {
            const updatedGroup = event.group
            setGroups((prev) => {
              const exists = prev.some((g) => g.id === updatedGroup.id)
              return exists
                ? prev.map((g) => (g.id === updatedGroup.id ? updatedGroup : g))
                : [updatedGroup, ...prev]
            })
          } else {
            void loadGroups()
          }
          return
        }

        case 'group.typing.started': {
          setTypingByGroup((prev) => ({ ...prev, [event.group_id]: event.display_name }))
          const existingTimer = typingExpireTimersRef.current[event.group_id]
          if (existingTimer) globalThis.clearTimeout(existingTimer)
          typingExpireTimersRef.current[event.group_id] = globalThis.setTimeout(() => {
            setTypingByGroup((prev) => ({ ...prev, [event.group_id]: null }))
          }, 5500)
          return
        }

        case 'group.typing.stopped': {
          setTypingByGroup((prev) => ({ ...prev, [event.group_id]: null }))
          return
        }

        case 'media.upload.rejected':
        case 'media.attachment.deleted': {
          applyMediaServerEvent(event)
          return
        }

        case 'e2ee.device.approved':
        case 'e2ee.device.pending_approval':
        case 'e2ee.device.revoked':
        case 'e2ee.welcome.created':
        case 'e2ee.commit.created':
        case 'e2ee.rekey_required': {
          void e2ee?.handleWsE2eeEvent(event)
          return
        }

        case 'group.error': {
          if (event.code === 'forbidden_group' && event.group_id) {
            setGroups((prev) => prev.filter((g) => g.id !== event.group_id))
            if (selectedGroupIdRef.current === event.group_id) {
              setSelectedGroupId(null)
            }
          }
          const matched =
            (event.client_message_id
              ? outboxRef.current.find((e) => e.client_message_id === event.client_message_id)
              : undefined) ??
            (event.code === 'payload_too_large' ||
            event.code === 'epoch_mismatch' ||
            event.code === 'rekey_required' ||
            event.code === 'e2ee_not_initialized'
              ? outboxRef.current.find((e) => !event.group_id || e.group_id === event.group_id)
              : undefined)
          if (matched && (matched.retryCount ?? 0) < 2) {
            const nextRetry = (matched.retryCount ?? 0) + 1
            if (event.code === 'payload_too_large') {
              outboxRef.current = outboxRef.current.map((i) =>
                i.client_message_id === matched.client_message_id
                  ? { ...i, retryCount: nextRetry }
                  : i,
              )
              void api
                .sendGroupMessageRest(matched.group_id, {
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
                      }
                    : {}),
                })
                .then(async (persisted) => {
                  const [hydrated] = await hydrateGroupMessagesList(matched.group_id, [persisted])
                  outboxRef.current = outboxRef.current.filter(
                    (i) => i.client_message_id !== matched.client_message_id,
                  )
                  pendingPayloadsRef.current.delete(matched.client_message_id)
                  const resolved = hydrated ?? persisted
                  setMessagesByGroup((prev) => ({
                    ...prev,
                    [matched.group_id]: mergeSortedMessages(prev[matched.group_id] ?? [], [
                      resolved,
                    ]),
                  }))
                })
                .catch((err: unknown) => {
                  outboxRef.current = outboxRef.current.filter(
                    (i) => i.client_message_id !== matched.client_message_id,
                  )
                  const msg = getApiErrorMessage(err, 'Failed to deliver group message.')
                  setMessagesByGroup((prev) => ({
                    ...prev,
                    [matched.group_id]: (prev[matched.group_id] ?? []).map((m) =>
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
                outboxRef.current = outboxRef.current.map((i) =>
                  i.client_message_id === matched.client_message_id
                    ? { ...i, retryCount: nextRetry }
                    : i,
                )
                void e2ee
                  .getGroupStatus(matched.group_id, true)
                  .then(() =>
                    e2ee.encryptGroupPayload(
                      matched.group_id,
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
                    setMessagesByGroup((prev) => ({
                      ...prev,
                      [matched.group_id]: (prev[matched.group_id] ?? []).map((m) =>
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
            setMessagesByGroup((prev) => ({
              ...prev,
              [matched.group_id]: (prev[matched.group_id] ?? []).map((m) =>
                m.client_message_id === matched.client_message_id
                  ? { ...m, status: 'failed', errorMessage: event.message }
                  : m,
              ),
            }))
          }
          showToast({ title: 'Group notice', description: event.message, variant: 'warning' })
          return
        }
      }
    },
    [
      ackGroupDelivered,
      ackGroupRead,
      applyMediaServerEvent,
      e2ee,
      hydrateGroupMessagesList,
      loadGroups,
      loadOrdinaryRoster,
      showToast,
      submitOutboxEntry,
    ],
  )

  useEffect(() => {
    if (!isConfigured || !resolvedApiBase) return
    const client = new ChatWebSocketClient({
      apiBaseUrl: resolvedApiBase,
      mintTicket: () => api.getWsTicket(),
      onEvent: handleWsEvent,
      onStatusChange: setWsStatus,
      createWebSocket,
      initialSyncEvent: null,
    })
    wsClientRef.current = client
    void client.connect()
    const typingTimers = typingExpireTimersRef.current
    return () => {
      client.disconnect(true)
      wsClientRef.current = null
      Object.values(typingTimers).forEach((t) => globalThis.clearTimeout(t))
    }
  }, [api, createWebSocket, handleWsEvent, isConfigured, resolvedApiBase])

  const handleLoadOlder = async () => {
    if (!selectedGroupId || loadingOlder || activeMessages.length === 0) return
    const oldestSeq = activeMessages.find((m) => m.seq_num > 0)?.seq_num
    if (!oldestSeq) return
    setLoadingOlder(true)
    try {
      const res = await api.getGroupMessages(selectedGroupId, { before_seq: oldestSeq, limit: 50 })
      const hydrated = await hydrateGroupMessagesList(selectedGroupId, res.messages)
      setMessagesByGroup((prev) => ({
        ...prev,
        [selectedGroupId]: mergeSortedMessages(hydrated, prev[selectedGroupId] ?? []),
      }))
      setHasMoreByGroup((prev) => ({ ...prev, [selectedGroupId]: res.has_more }))
    } catch (err: unknown) {
      showToast({
        title: 'Failed to load history',
        description: getApiErrorMessage(err, 'Could not load older messages.'),
        variant: 'danger',
      })
    } finally {
      setLoadingOlder(false)
    }
  }

  const handleDraftChange = (value: string) => {
    setDraftText(value)
    if (!selectedGroupId || editTarget) return
    const now = Date.now()
    if (!value.trim()) {
      wsClientRef.current?.sendJson({ type: 'group.typing.stop', group_id: selectedGroupId })
      lastTypingSentAtRef.current[selectedGroupId] = 0
      return
    }
    const lastSent = lastTypingSentAtRef.current[selectedGroupId] ?? 0
    if (now - lastSent >= 2000) {
      if (wsClientRef.current?.sendJson({ type: 'group.typing', group_id: selectedGroupId })) {
        lastTypingSentAtRef.current[selectedGroupId] = now
      }
    }
  }

  const handleComposerSubmit = async (e?: FormEvent) => {
    e?.preventDefault()
    if (!selectedGroup || !selectedGroupId) return
    const trimmed = draftText.trim()

    if (
      selectedGroup.e2ee_enabled &&
      (!e2ee?.isReady || e2ee.deviceIdentity?.trustState !== 'active')
    ) {
      showToast({
        title: 'Encryption setup required',
        description:
          'This group uses end-to-end encryption. Activate this browser device before sending.',
        variant: 'danger',
      })
      return
    }

    if (editTarget) {
      if (!trimmed) return
      const editingMsg = editTarget
      setDraftText('')
      setEditTarget(null)
      try {
        if ((editingMsg.is_encrypted || shouldEncryptSelected) && e2ee) {
          const payload: E2eeAppPayloadV1 = {
            v: 1,
            text: trimmed,
            attachments: editingMsg.decryptedAttachmentsMeta
              ? Object.values(editingMsg.decryptedAttachmentsMeta)
              : undefined,
            edited: true,
          }
          const enc = await e2ee.encryptGroupPayload(
            selectedGroupId,
            payload,
            editingMsg.client_message_id,
          )
          const updated = await api.editGroupMessage(editingMsg.id, '', {
            encryption_version: 1,
            mls_epoch: enc.mls_epoch,
            sender_device_id: enc.sender_device_id,
            ciphertext_b64: enc.ciphertext_b64,
          })
          await e2ee.cacheSentPlaintext(updated.id, updated.edited_at, payload)
          const mergedItem: GroupMessageItem = {
            ...updated,
            content: trimmed,
            decryptedAttachmentsMeta: editingMsg.decryptedAttachmentsMeta,
            decryptError: null,
          }
          setMessagesByGroup((prev) => ({
            ...prev,
            [selectedGroupId]: mergeSortedMessages(prev[selectedGroupId] ?? [], [mergedItem]),
          }))
        } else {
          const updated = await api.editGroupMessage(editingMsg.id, trimmed)
          setMessagesByGroup((prev) => ({
            ...prev,
            [selectedGroupId]: mergeSortedMessages(prev[selectedGroupId] ?? [], [updated]),
          }))
        }
      } catch (err: unknown) {
        setDraftText(trimmed)
        showToast({
          title: 'Could not edit message',
          description: getApiErrorMessage(err, 'Edit window expired or unavailable.'),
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
        : `gmsg-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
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
        const enc = await e2ee.encryptGroupPayload(
          selectedGroupId,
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
              : 'Unable to encrypt message for current group epoch.',
          variant: 'danger',
        })
        return
      }
    }

    const optimisticMsg: GroupMessageItem = {
      id: `optimistic:${clientMessageId}`,
      conversation_id: selectedGroupId,
      group_id: selectedGroupId,
      seq_num: 0,
      client_message_id: clientMessageId,
      sender_participant_id: selectedGroup.self_participant_id,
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
            excerpt: replySnapshot.content.slice(0, 120),
            is_deleted: replySnapshot.is_deleted,
          }
        : null,
      reactions: [],
      status: 'sending',
      delivered_at: null,
      seen_at: null,
      created_at: optimisticIso,
      updated_at: optimisticIso,
    }

    setMessagesByGroup((prev) => ({
      ...prev,
      [selectedGroupId]: mergeSortedMessages(prev[selectedGroupId] ?? [], [optimisticMsg]),
    }))
    setDraftText('')
    setReplyTarget(null)
    void mediaQueue.clearAllDrafts({ keepRemote: true })
    lastTypingSentAtRef.current[selectedGroupId] = 0
    wsClientRef.current?.sendJson({ type: 'group.typing.stop', group_id: selectedGroupId })

    const outboxEntry: GroupOutboxEntry = {
      client_message_id: clientMessageId,
      group_id: selectedGroupId,
      content: encryptedFields ? '' : trimmed,
      attachment_ids: attachmentIds,
      reply_to_message_id: replySnapshot?.id ?? null,
      ...(encryptedFields ?? {}),
    }
    outboxRef.current.push(outboxEntry)
    await submitOutboxEntry(outboxEntry)
    if (typeof threadEndRef.current?.scrollIntoView === 'function') {
      threadEndRef.current.scrollIntoView({ behavior: 'smooth', block: 'end' })
    }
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

  const handleRetryFailed = async (message: GroupMessageItem) => {
    setMessagesByGroup((prev) => ({
      ...prev,
      [message.conversation_id]: (prev[message.conversation_id] ?? []).map((m) =>
        m.client_message_id === message.client_message_id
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
    if ((message.is_encrypted || shouldEncryptSelected) && e2ee) {
      const payload: E2eeAppPayloadV1 = pendingPayloadsRef.current.get(
        message.client_message_id,
      ) ?? {
        v: 1,
        text: message.content,
        attachments: message.decryptedAttachmentsMeta
          ? Object.values(message.decryptedAttachmentsMeta)
          : undefined,
      }
      pendingPayloadsRef.current.set(message.client_message_id, payload)
      const enc = await e2ee.encryptGroupPayload(
        message.conversation_id,
        payload,
        message.client_message_id,
      )
      retryEnc = {
        encryption_version: 1,
        mls_epoch: enc.mls_epoch,
        sender_device_id: enc.sender_device_id,
        ciphertext_b64: enc.ciphertext_b64,
      }
    }
    const entry: GroupOutboxEntry = {
      client_message_id: message.client_message_id,
      group_id: message.conversation_id,
      content: retryEnc ? '' : message.content,
      attachment_ids: message.attachments?.map((a) => a.id),
      reply_to_message_id: message.reply_to?.id ?? null,
      ...(retryEnc ?? {}),
    }
    outboxRef.current.push(entry)
    await submitOutboxEntry(entry)
  }

  const handleReactMessage = async (message: GroupMessageItem, emoji: string | null) => {
    try {
      const res = await api.toggleGroupMessageReaction(message.id, emoji)
      setMessagesByGroup((prev) => ({
        ...prev,
        [message.conversation_id]: (prev[message.conversation_id] ?? []).map((m) =>
          m.id === message.id ? { ...m, reactions: res.reactions } : m,
        ),
      }))
    } catch (err: unknown) {
      showToast({
        title: 'Reaction failed',
        description: getApiErrorMessage(err, 'Could not save reaction.'),
        variant: 'danger',
      })
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteDialog) return
    setDeleteSubmitting(true)
    try {
      const res = await api.deleteGroupMessage(deleteDialog.message.id, deleteDialog.scope)
      setMessagesByGroup((prev) => {
        const cur = prev[res.group_id] ?? []
        const updated =
          deleteDialog.scope === 'me'
            ? cur.filter((m) => m.id !== deleteDialog.message.id)
            : cur.map((m) =>
                m.id === deleteDialog.message.id
                  ? {
                      ...m,
                      content: '',
                      attachments: [],
                      is_deleted: true,
                      deleted_at: res.deleted_at,
                      reply_to: null,
                      reactions: [],
                    }
                  : m,
              )
        return { ...prev, [res.group_id]: updated }
      })
      setDeleteDialog(null)
    } catch (err: unknown) {
      showToast({
        title: 'Delete failed',
        description: getApiErrorMessage(err, 'Could not delete group message.'),
        variant: 'danger',
      })
    } finally {
      setDeleteSubmitting(false)
    }
  }

  const handleCreateGroup = async (payload: Parameters<typeof api.createGroup>[0]) => {
    const res = await api.createGroup(payload)
    setGroups((prev) => [res.group, ...prev])
    setSelectedGroupId(res.group.id)
    showToast({
      title: `Created "${res.group.name}"`,
      description:
        res.invited_count > 0
          ? `${res.added_count} added immediately, ${res.invited_count} received direct invites per privacy preferences.`
          : undefined,
      variant: 'success',
    })
    return res
  }

  const handleRedeemGroupInvite = async (payload: {
    token?: string
    invitation_id?: string
    note?: string
  }): Promise<RedeemGroupInvitationResultDto> => {
    const res = await api.redeemGroupInvitation(payload)
    if (res.status === 'joined') {
      setGroups((prev) => [res.group, ...prev.filter((g) => g.id !== res.group.id)])
      setPendingInvites((prev) => prev.filter((i) => i.id !== payload.invitation_id))
      setSelectedGroupId(res.group.id)
      showToast({ title: `Joined "${res.group.name}"`, variant: 'success' })
    } else {
      showToast({
        title: 'Join request submitted',
        description: `Waiting for admin approval to join "${res.group_name}".`,
        variant: 'info',
      })
    }
    return res
  }

  const handleDeclineDirectInvite = async (invitationId: string) => {
    await api.declineGroupInvitation(invitationId)
    setPendingInvites((prev) => prev.filter((i) => i.id !== invitationId))
    showToast({ title: 'Group invitation declined', variant: 'info' })
  }

  if (!isConfigured) {
    return (
      <div className="flex flex-1 flex-col bg-canvas p-4 sm:p-6 overflow-y-auto">
        <div className="mx-auto w-full max-w-4xl space-y-6">
          <div>
            <h1 className="text-xl font-semibold text-ink-primary tracking-tight">Groups</h1>
            <p className="mt-1 text-sm text-ink-secondary">
              Privacy-preserving group conversations where ordinary rosters show display names only.
            </p>
          </div>
          <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-6">
            <EmptyState
              icon={<Users className="h-5 w-5" aria-hidden="true" />}
              title="Backend connection required"
              description="Configure VITE_API_BASE_URL to create groups, manage strict privacy rosters, and send real-time group messages."
            />
          </div>
        </div>
      </div>
    )
  }

  const connBadge = connectionStatusBadge(wsStatus)
  const ConnIcon = connBadge.icon
  const activeRoster = selectedGroup ? (ordinaryRosterByGroup[selectedGroup.id] ?? []) : []
  const activeGroupCall = selectedGroup
    ? callCtx?.activeGroupCallsByGroupId[selectedGroup.id]
    : undefined
  const isJoinedInSelectedGroupCall = Boolean(
    activeGroupCall &&
      callCtx?.activeCall?.id === activeGroupCall.id &&
      callCtx.hasActiveOrRingingCall,
  )

  return (
    <div className="flex flex-1 min-h-0 overflow-hidden bg-canvas">
      {/* Left rail: Groups list */}
      <aside
        aria-label="Groups list"
        className={`w-full lg:w-80 xl:w-96 shrink-0 border-r border-hairline bg-surface flex flex-col min-h-0 ${
          selectedGroupId ? 'hidden lg:flex' : 'flex'
        }`}
      >
        <div className="border-b border-hairline px-4 py-3.5 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h1 className="text-lg font-semibold text-ink-primary tracking-tight">Groups</h1>
            <div className="flex items-center gap-1.5">
              <Button
                size="sm"
                variant="secondary"
                onClick={() => setInvitesModalOpen(true)}
                leftIcon={<KeyRound className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                Invites
                {pendingInvites.length > 0 ? ` (${pendingInvites.length})` : ''}
              </Button>
              <Button
                size="sm"
                variant="primary"
                onClick={() => setCreateGroupOpen(true)}
                leftIcon={<Plus className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                New
              </Button>
            </div>
          </div>

          <SearchField
            label="Search groups"
            placeholder="Search groups"
            value={searchQuery}
            onChange={(value) => setSearchQuery(value)}
            onClear={() => setSearchQuery('')}
          />

          <Tabs
            label="Filter groups"
            activeId={activeTab}
            onChange={(id) => setActiveTab(id as GroupFilter)}
            items={[
              { id: 'all', label: 'All' },
              { id: 'pinned', label: 'Pinned' },
              { id: 'archived', label: 'Archived' },
            ]}
          />
        </div>

        <div className="flex-1 overflow-y-auto">
          {groupsError && (
            <div className="p-4">
              <ErrorState
                title="Could not load groups"
                message={groupsError}
                onRetry={() => {
                  setGroupsLoading(true)
                  setReloadNonce((n) => n + 1)
                }}
              />
            </div>
          )}

          {groupsLoading ? (
            <div className="divide-y divide-hairline">
              <ListRowSkeleton />
              <ListRowSkeleton />
              <ListRowSkeleton />
            </div>
          ) : groups.length === 0 ? (
            <div className="p-6">
              <EmptyState
                icon={<Users className="h-5 w-5" aria-hidden="true" />}
                title="No groups yet"
                description="Create a group from your accepted contacts or redeem a group invitation."
                action={
                  <Button
                    size="sm"
                    variant="primary"
                    onClick={() => setCreateGroupOpen(true)}
                  >
                    Create group
                  </Button>
                }
              />
            </div>
          ) : (
            <ul className="divide-y divide-hairline">
              {groups.map((grp) => {
                const selected = grp.id === selectedGroupId
                const typingName = typingByGroup[grp.id]
                return (
                  <li key={grp.id}>
                    <button
                      type="button"
                      onClick={() => {
                        if (grp.id !== selectedGroupId) {
                          void mediaQueue.clearAllDrafts({ keepRemote: false })
                        }
                        setSelectedGroupId(grp.id)
                        setMessagesLoading(true)
                        setMessagesError(null)
                        setReplyTarget(null)
                        setEditTarget(null)
                      }}
                      className={`w-full text-left px-4 py-3 transition-colors hover:bg-subtle flex items-center gap-3 ${
                        selected ? 'bg-accent-subtle/60 border-l-2 border-accent' : ''
                      }`}
                    >
                      <GroupPhotoAvatar
                        groupId={grp.id}
                        groupName={grp.name}
                        hasPhoto={grp.has_photo}
                        photoUpdatedAt={grp.photo_updated_at}
                        size="sm"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-start justify-between gap-2">
                          <p className="text-sm font-semibold text-ink-primary truncate">{grp.name}</p>
                          <span className="text-[11px] text-ink-muted shrink-0 tabular-nums-strict">
                            {formatConversationDate(grp.last_message_at ?? grp.created_at)}
                          </span>
                        </div>

                        <div className="mt-1 flex items-center justify-between gap-2">
                          <p className="text-xs text-ink-secondary truncate">
                            {typingName
                              ? `${typingName} is typing...`
                              : grp.last_message
                                ? grp.last_message.is_deleted
                                  ? 'Message removed'
                                  : (() => {
                                      const cachedLast =
                                        messagesByGroup[grp.id]?.find(
                                          (m) => m.id === grp.last_message?.id,
                                        ) ?? grp.last_message!
                                      if (
                                        cachedLast.is_encrypted &&
                                        !(cachedLast.content || '').trim() &&
                                        !(cachedLast.attachments?.length ?? 0)
                                      ) {
                                        return `${cachedLast.sender_display_name}: Encrypted message`
                                      }
                                      return `${cachedLast.sender_display_name}: ${summarizeMessagePreview(cachedLast)}`
                                    })()
                                : `${grp.member_count} members`}
                          </p>
                          {grp.unread_count > 0 && (
                            <span className="inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-accent px-1.5 text-[11px] font-semibold text-accent-ink tabular-nums-strict shrink-0">
                              {grp.unread_count}
                            </span>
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
      </aside>

      {/* Main group thread pane */}
      <section
        aria-label="Group conversation thread"
        className={`flex-1 flex flex-col min-w-0 min-h-0 ${
          selectedGroupId ? 'flex' : 'hidden lg:flex'
        }`}
      >
        {!selectedGroup ? (
          <div className="flex flex-1 items-center justify-center p-6">
            <EmptyState
              icon={<Users className="h-5 w-5" aria-hidden="true" />}
              title="Select a group conversation"
              description="Choose a group from the left rail or create a new group. Ordinary rosters show display names only."
            />
          </div>
        ) : (
          <>
            <header className="border-b border-hairline bg-surface px-4 py-3 flex items-center justify-between gap-3">
              <div className="flex items-center gap-2.5 min-w-0">
                <IconButton
                  label="Back to groups list"
                  size="sm"
                  className="lg:hidden"
                  onClick={() => setSelectedGroupId(null)}
                  icon={<ArrowLeft className="h-4 w-4" aria-hidden="true" />}
                />
                <GroupPhotoAvatar
                  groupId={selectedGroup.id}
                  groupName={selectedGroup.name}
                  hasPhoto={selectedGroup.has_photo}
                  photoUpdatedAt={selectedGroup.photo_updated_at}
                  size="md"
                />
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h2 className="text-base font-semibold text-ink-primary truncate">
                      {selectedGroup.name}
                    </h2>
                    <Badge variant="neutral">
                      Your role: {selectedGroup.my_role === 'admin' ? 'Admin' : 'Member'}
                    </Badge>
                    <EncryptionStatusBadge
                      status={
                        selectedGrpE2eeStatus?.encryption_status ??
                        (selectedGroup.e2ee_enabled ? 'encrypted_unverified' : 'setup_incomplete')
                      }
                      onClick={() => setSecurityDrawerOpen(true)}
                    />
                  </div>
                  <p className="text-xs text-ink-secondary">
                    {typingByGroup[selectedGroup.id]
                      ? `${typingByGroup[selectedGroup.id]} is typing...`
                      : `${selectedGroup.member_count} members`}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <Badge variant={connBadge.variant} className="hidden sm:inline-flex">
                  <ConnIcon className="h-3 w-3 mr-1" aria-hidden="true" />
                  {connBadge.label}
                </Badge>
                {callCtx &&
                  (isJoinedInSelectedGroupCall ? (
                    <Badge variant="success" size="sm">
                      <Phone className="h-3 w-3" aria-hidden="true" />
                      <span>In audio call</span>
                    </Badge>
                  ) : activeGroupCall ? (
                    <Button
                      size="sm"
                      variant="primary"
                      onClick={() =>
                        void callCtx.joinGroupAudioCall(selectedGroup.id, activeGroupCall.id)
                      }
                      leftIcon={<Phone className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      Join audio call
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={Boolean(callCtx.hasActiveOrRingingCall)}
                      onClick={() => void callCtx.startGroupAudioCall(selectedGroup.id)}
                      leftIcon={<Phone className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      Audio call
                    </Button>
                  ))}
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => setRosterOpen(true)}
                  leftIcon={<Users className="h-3.5 w-3.5" aria-hidden="true" />}
                >
                  Members
                </Button>
                <IconButton
                  label="Group settings"
                  size="sm"
                  onClick={() => setSettingsOpen(true)}
                  icon={<SlidersHorizontal className="h-4 w-4" aria-hidden="true" />}
                />
              </div>
            </header>

            {callCtx && activeGroupCall && !isJoinedInSelectedGroupCall && (
              <div
                role="region"
                aria-label="Active group audio call banner"
                className="border-b border-accent/25 bg-accent-subtle px-4 py-2.5 flex flex-wrap items-center justify-between gap-2"
              >
                <div className="text-xs text-ink-primary flex items-center gap-2 min-w-0">
                  <Phone className="h-3.5 w-3.5 text-accent shrink-0" aria-hidden="true" />
                  <span className="font-medium truncate">
                    {activeGroupCall.initiator_display_name
                      ? `${activeGroupCall.initiator_display_name} started a group audio call`
                      : 'Group audio call in progress'}{' '}
                    · {activeGroupCall.active_participant_count ?? 1} in call
                  </span>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() =>
                      void callCtx.declineGroupAudioCall(selectedGroup.id, activeGroupCall.id)
                    }
                  >
                    Decline
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    onClick={() =>
                      void callCtx.joinGroupAudioCall(selectedGroup.id, activeGroupCall.id)
                    }
                  >
                    {callCtx.hasActiveOrRingingCall ? 'Switch & Join' : 'Join call'}
                  </Button>
                </div>
              </div>
            )}

            <div className="flex-1 overflow-y-auto px-4 py-4 space-y-3">
              {selectedGrpE2eeStatus?.mls_rekey_required && (
                <div
                  role="status"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-md)] border border-warning/30 bg-warning-bg px-3.5 py-2 text-xs text-warning"
                >
                  <span>
                    Group membership or devices changed. Sync MLS encryption epoch before continuing.
                  </span>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      if (!selectedGroupId || !e2ee) return
                      void e2ee.initializeOrRekeyGroup(selectedGroupId).then((st) => {
                        if (st) {
                          setGrpE2eeStatusByGroup((prev) => ({ ...prev, [selectedGroupId]: st }))
                        }
                      })
                    }}
                  >
                    Sync group keys
                  </Button>
                </div>
              )}
              {hasMoreByGroup[selectedGroup.id] && (
                <div className="flex justify-center">
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={loadingOlder}
                    onClick={() => void handleLoadOlder()}
                  >
                    Load older messages
                  </Button>
                </div>
              )}

              {messagesError && (
                <ErrorState
                  title="Could not load group messages"
                  message={messagesError}
                  onRetry={() => setSelectedGroupId(selectedGroup.id)}
                />
              )}

              {messagesLoading && activeMessages.length === 0 ? (
                <p className="text-xs text-ink-muted text-center py-6">Loading group messages...</p>
              ) : activeMessages.length === 0 ? (
                <div className="py-10">
                  <EmptyState
                    icon={<Users className="h-5 w-5" aria-hidden="true" />}
                    title="Start the group conversation"
                    description="Messages here are delivered in real time to active group members."
                  />
                </div>
              ) : (
                activeMessages.map((msg) => (
                  <MessageBubble
                    key={msg.id}
                    message={msg}
                    showSenderName={true}
                    canDeleteEveryone={selectedGroup.my_role === 'admin'}
                    onReply={(m) => {
                      setEditTarget(null)
                      setReplyTarget(m)
                      composerRef.current?.focus()
                    }}
                    onEdit={(m) => {
                      setReplyTarget(null)
                      setEditTarget(m)
                      setDraftText(m.content)
                      composerRef.current?.focus()
                    }}
                    onDelete={(m, scope) => setDeleteDialog({ message: m, scope })}
                    onReact={(m, emoji) => void handleReactMessage(m, emoji)}
                    onRetryFailed={(m) => void handleRetryFailed(m)}
                    onDiscardFailed={(cid) => {
                      outboxRef.current = outboxRef.current.filter(
                        (item) => item.client_message_id !== cid,
                      )
                      setMessagesByGroup((prev) => ({
                        ...prev,
                        [selectedGroup.id]: (prev[selectedGroup.id] ?? []).filter(
                          (m) => m.client_message_id !== cid,
                        ),
                      }))
                    }}
                  />
                ))
              )}
              <div ref={threadEndRef} />
            </div>

            <footer className="border-t border-hairline bg-surface px-4 py-3 space-y-2">
              {(replyTarget || editTarget) && (
                <div className="flex items-center justify-between gap-2 rounded-[var(--radius-sm)] border border-hairline bg-canvas px-3 py-1.5 text-xs">
                  <div className="min-w-0">
                    <span className="font-semibold text-accent">
                      {editTarget
                        ? 'Editing message'
                        : `Replying to ${replyTarget?.is_from_self ? 'yourself' : replyTarget?.sender_display_name}`}
                    </span>
                    <p className="truncate text-ink-secondary">
                      {(editTarget ?? replyTarget)?.content}
                    </p>
                  </div>
                  <IconButton
                    label="Cancel compose mode"
                    size="sm"
                    onClick={() => {
                      setReplyTarget(null)
                      setEditTarget(null)
                      if (editTarget) setDraftText('')
                    }}
                    icon={<X className="h-3.5 w-3.5" aria-hidden="true" />}
                  />
                </div>
              )}

              <div
                onDragOver={(ev) => {
                  if (!editTarget) ev.preventDefault()
                }}
                onDrop={(ev) => {
                  if (editTarget) return
                  if (ev.dataTransfer?.files?.length) {
                    ev.preventDefault()
                    mediaQueue.stageFiles(ev.dataTransfer.files)
                  }
                }}
              >
                <StagedAttachmentsTray
                  items={mediaQueue.stagedItems}
                  validationError={mediaQueue.validationError}
                  onClearError={mediaQueue.clearValidationError}
                  onRetry={mediaQueue.retryUpload}
                  onRemove={(localId) => {
                    void mediaQueue.removeDraft(localId)
                  }}
                />
                <form
                  onSubmit={(e) => void handleComposerSubmit(e)}
                  className="flex flex-wrap items-end gap-1.5 sm:gap-2"
                >
                  {!editTarget && (
                    <div className="flex items-center gap-1 shrink-0">
                      <AttachmentPickerButton
                        onSelectFiles={(files, cat) => mediaQueue.stageFiles(files, cat)}
                      />
                      <VoiceRecorderControl
                        onAttachVoice={(file, durationMs) =>
                          mediaQueue.stageFiles([file], 'voice', durationMs)
                        }
                        onError={handleMediaUploadRejected}
                      />
                    </div>
                  )}
                  <label htmlFor="group-message-input" className="sr-only">
                    Group message input
                  </label>
                  <textarea
                    id="group-message-input"
                    ref={composerRef}
                    rows={1}
                    maxLength={4000}
                    value={draftText}
                    onChange={(e) => handleDraftChange(e.target.value)}
                    onKeyDown={handleComposerKeyDown}
                    placeholder={`Message ${selectedGroup.name}...`}
                    className="flex-1 min-w-[140px] resize-none rounded-[var(--radius-md)] border border-strong bg-canvas px-3.5 py-2 text-sm text-ink-primary placeholder:text-ink-muted focus:outline-none focus:border-accent focus:ring-2 focus:ring-accent/20"
                  />
                  <Button
                    type="submit"
                    variant="primary"
                    size="sm"
                    disabled={
                      editTarget
                        ? !draftText.trim()
                        : (!draftText.trim() && mediaQueue.readyAttachmentIds.length === 0) ||
                          mediaQueue.hasPendingUploads
                    }
                    leftIcon={<Send className="h-3.5 w-3.5" aria-hidden="true" />}
                  >
                    {editTarget ? 'Save' : 'Send'}
                  </Button>
                </form>
              </div>
            </footer>
          </>
        )}
      </section>

      <GroupRosterDrawer
        isOpen={rosterOpen}
        onClose={() => setRosterOpen(false)}
        groupName={selectedGroup?.name ?? ''}
        members={activeRoster}
      />

      <GroupSettingsDrawer
        isOpen={settingsOpen}
        group={selectedGroup}
        api={api}
        onClose={() => setSettingsOpen(false)}
        onGroupUpdated={(updated) =>
          setGroups((prev) => prev.map((g) => (g.id === updated.id ? updated : g)))
        }
        onGroupLeftOrDeleted={(gid) => {
          setGroups((prev) => prev.filter((g) => g.id !== gid))
          if (selectedGroupId === gid) {
            setSelectedGroupId(null)
          }
        }}
        onRosterChanged={loadOrdinaryRoster}
      />

      <CreateGroupDialog
        isOpen={createGroupOpen}
        onClose={() => setCreateGroupOpen(false)}
        loadContacts={async () => (await api.listContacts()).results}
        onCreateGroup={handleCreateGroup}
      />

      <GroupInvitesModal
        isOpen={invitesModalOpen}
        onClose={() => setInvitesModalOpen(false)}
        pendingInvites={pendingInvites}
        onRedeem={handleRedeemGroupInvite}
        onDeclineDirect={handleDeclineDirectInvite}
      />

      <SecurityDetailsDrawer
        isOpen={securityDrawerOpen}
        onClose={() => setSecurityDrawerOpen(false)}
        targetType="group"
        targetId={selectedGroupId ?? undefined}
        targetName={selectedGroup?.name ?? 'Group'}
        groupStatus={selectedGrpE2eeStatus}
        onVerifyGroupMember={
          selectedGroupId && e2ee
            ? async (memberKey, safetyNumber60, fingerprintSha256) => {
                await e2ee.verifyGroupMemberLocally(
                  selectedGroupId,
                  memberKey,
                  safetyNumber60,
                  fingerprintSha256,
                )
                const st = await e2ee.getGroupStatus(selectedGroupId, true)
                if (st) {
                  setGrpE2eeStatusByGroup((prev) => ({ ...prev, [selectedGroupId]: st }))
                }
              }
            : undefined
        }
        onInitializeOrRekey={
          selectedGroupId && e2ee
            ? async () => {
                const st = await e2ee.initializeOrRekeyGroup(selectedGroupId)
                if (st) {
                  setGrpE2eeStatusByGroup((prev) => ({ ...prev, [selectedGroupId]: st }))
                }
              }
            : undefined
        }
        onRebootstrapSession={
          selectedGroupId && e2ee
            ? async () => {
                await e2ee.rebootstrapSession('group', selectedGroupId)
                const st = await e2ee.getGroupStatus(selectedGroupId, true)
                if (st) {
                  setGrpE2eeStatusByGroup((prev) => ({ ...prev, [selectedGroupId]: st }))
                }
              }
            : undefined
        }
      />

      <ConfirmationDialog
        isOpen={Boolean(deleteDialog)}
        onClose={() => setDeleteDialog(null)}
        onConfirm={() => void handleConfirmDelete()}
        title={
          deleteDialog?.scope === 'everyone'
            ? 'Delete group message for everyone?'
            : 'Delete group message for you?'
        }
        description={
          deleteDialog?.scope === 'everyone'
            ? 'This permanently removes the message content for all group members.'
            : 'This message stays hidden only on your account.'
        }
        confirmLabel="Delete"
        variant="danger"
        loading={deleteSubmitting}
      />
    </div>
  )
}
