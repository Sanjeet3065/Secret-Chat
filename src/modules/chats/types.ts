import type {
  AudioCallDto,
  DirectConversationDto,
  DirectMessageDto,
  GroupConversationDto,
  GroupMessageDto,
  GroupOrdinaryRosterMemberDto,
  LiveKitCredentialsDto,
  MediaAttachmentDto,
  MediaAttachmentStatus,
  MediaScanStatus,
  MessageReactionAggregateDto,
} from '../../lib/apiClient'

import type { EncryptedAttachmentKeyMeta } from '../e2ee/types'

export type ConversationFilter = 'all' | 'pinned' | 'archived'

export type ChatMessageItem = DirectMessageDto & {
  errorMessage?: string
  decryptedAttachmentsMeta?: Record<string, EncryptedAttachmentKeyMeta>
  decryptError?: string | null
}

export type ActiveConversation = DirectConversationDto

export type WsConnectionStatus =
  | 'disconnected'
  | 'connecting'
  | 'authenticating'
  | 'connected'
  | 'reconnecting'
  | 'auth_failed'

export interface OutboxMessageEntry {
  client_message_id: string
  conversation_id: string
  content: string
  attachment_ids?: string[]
  reply_to_message_id: string | null
  encryption_version?: number
  mls_epoch?: number
  sender_device_id?: string
  ciphertext_b64?: string
  is_forwarded?: boolean
  retryCount?: number
}

export type ServerWsEvent =
  | {
      type: 'auth.ready'
      status: string
      protocol_version: number
    }
  | {
      type: 'connection.ready'
      protocol_version: number
      subscribed_conversations?: string[]
      conversation_id?: string
      last_seq?: number
      self_last_read_seq?: number
      has_more?: boolean
      messages?: DirectMessageDto[]
    }
  | {
      type: 'pong'
      ts: string
    }
  | {
      type: 'message.sent'
      conversation_id: string
      client_message_id: string
      persisted: boolean
      duplicate: boolean
      message: DirectMessageDto
    }
  | {
      type: 'message.created'
      conversation_id: string
      sender_participant_id: string
      message: DirectMessageDto
    }
  | {
      type: 'message.delivered'
      conversation_id: string
      recipient_participant_id: string
      up_to_seq: number
      delivered_at: string
    }
  | {
      type: 'message.read'
      conversation_id: string
      reader_participant_id: string
      up_to_seq: number
      seen_at: string
    }
  | {
      type: 'message.updated'
      conversation_id: string
      sender_participant_id: string
      message: DirectMessageDto
    }
  | {
      type: 'message.deleted'
      conversation_id: string
      message_id: string
      seq_num: number
      scope: 'me' | 'everyone'
      deleted_at: string | null
    }
  | {
      type: 'message.reaction.updated'
      conversation_id: string
      message_id: string
      actor_participant_id: string
      action: 'added' | 'updated' | 'removed'
      emoji: string | null
      reactions: MessageReactionAggregateDto[]
    }
  | {
      type: 'typing.started'
      conversation_id: string
      participant_id: string
      display_name: string
    }
  | {
      type: 'typing.stopped'
      conversation_id: string
      participant_id: string
    }
  | {
      type: 'conversation.updated'
      conversation_id: string
      reason: string
      unread_count?: number
      last_read_seq?: number
      conversation?: DirectConversationDto
    }
  | {
      type: 'error'
      code: string
      message: string
      conversation_id?: string
      client_message_id?: string
      retry_after?: number
    }
  // Phase 06: Real-Time Group Events
  | {
      type: 'group.ready'
      protocol_version: number
      group_id: string
      last_seq: number
      self_last_read_seq: number
      has_more: boolean
      messages: GroupMessageDto[]
      roster: GroupOrdinaryRosterMemberDto[]
    }
  | {
      type: 'group.message.sent'
      group_id: string
      conversation_id: string
      client_message_id: string
      persisted: boolean
      duplicate: boolean
      message: GroupMessageDto
    }
  | {
      type: 'group.message.created'
      group_id: string
      conversation_id: string
      sender_participant_id: string
      message: GroupMessageDto
    }
  | {
      type: 'group.message.delivered'
      group_id: string
      conversation_id: string
      up_to_seq: number
      delivered_at: string
    }
  | {
      type: 'group.message.read'
      group_id: string
      conversation_id: string
      up_to_seq: number
      seen_at: string
    }
  | {
      type: 'group.message.updated'
      group_id: string
      conversation_id: string
      sender_participant_id: string
      message: GroupMessageDto
    }
  | {
      type: 'group.message.deleted'
      group_id: string
      conversation_id: string
      message_id: string
      seq_num: number
      scope: 'me' | 'everyone'
      deleted_at: string | null
    }
  | {
      type: 'group.message.reaction.updated'
      group_id: string
      conversation_id: string
      message_id: string
      action: 'added' | 'updated' | 'removed'
      emoji: string | null
      reactions: MessageReactionAggregateDto[]
    }
  | {
      type: 'group.roster.sync'
      group_id: string
      members: GroupOrdinaryRosterMemberDto[]
    }
  | {
      type: 'group.member.added'
      group_id: string
      added_count?: number
    }
  | {
      type: 'group.member.removed'
      group_id: string
      self_removed?: boolean
    }
  | {
      type: 'group.member.left'
      group_id: string
    }
  | {
      type: 'group.admin.changed'
      group_id: string
    }
  | {
      type: 'group.updated'
      group_id: string
      reason: string
      group?: GroupConversationDto
    }
  | {
      type: 'group.typing.started'
      group_id: string
      display_name: string
    }
  | {
      type: 'group.typing.stopped'
      group_id: string
    }
  | {
      type: 'group.error'
      code: string
      message: string
      group_id?: string
      client_message_id?: string
      retry_after?: number
    }
  // Phase 07: Private Media Events
  | {
      type: 'media.attachment.created'
      attachment: MediaAttachmentDto
    }
  | {
      type: 'media.upload.ready'
      attachment: MediaAttachmentDto
    }
  | {
      type: 'media.upload.rejected'
      attachment_id: string
      reason: string
    }
  | {
      type: 'media.attachment.deleted'
      attachment_id: string
    }
  | {
      type: 'media.scan.updated'
      attachment_id: string
      status: MediaAttachmentStatus
      scan_status: MediaScanStatus
    }
  // Phase 08: Real-Time Audio Call Signaling Events
  | {
      type: 'call.incoming'
      call: AudioCallDto
    }
  | {
      type: 'call.ringing'
      call: AudioCallDto
      livekit?: LiveKitCredentialsDto | null
    }
  | {
      type: 'call.accepted'
      call: AudioCallDto
      livekit?: LiveKitCredentialsDto | null
    }
  | {
      type: 'call.rejected'
      call: AudioCallDto
    }
  | {
      type: 'call.cancelled'
      call: AudioCallDto
    }
  | {
      type: 'call.ended'
      call: AudioCallDto
      reason?: string
    }
  | {
      type: 'call.missed'
      call: AudioCallDto
    }
  | {
      type: 'call.failed'
      call: AudioCallDto
      reason?: string
    }
  | {
      type: 'call.reconnecting'
      call: AudioCallDto
    }
  | {
      type: 'call.state.sync'
      call: AudioCallDto | null
      active_group_calls?: AudioCallDto[]
    }
  // Phase 09: Group Audio Call Signaling Events
  | {
      type: 'group_call.incoming'
      group_id: string
      call: AudioCallDto
    }
  | {
      type: 'group_call.ringing'
      group_id: string
      call: AudioCallDto
      livekit?: LiveKitCredentialsDto | null
    }
  | {
      type: 'group_call.joined'
      group_id: string
      call: AudioCallDto
      livekit?: LiveKitCredentialsDto | null
    }
  | {
      type: 'group_call.participant_joined'
      group_id: string
      call: AudioCallDto
      became_active?: boolean
      call_e2ee_rotate_required?: boolean
    }
  | {
      type: 'group_call.participant_left'
      group_id: string
      call: AudioCallDto
      call_e2ee_rotate_required?: boolean
    }
  | {
      type: 'group_call.participant_updated'
      group_id: string
      call: AudioCallDto
    }
  | {
      type: 'group_call.participant_removed'
      group_id: string
      call: AudioCallDto
      self_removed?: boolean
      reason?: string
      call_e2ee_rotate_required?: boolean
    }
  | {
      type: 'group_call.declined'
      group_id: string
      call: AudioCallDto
    }
  | {
      type: 'group_call.ended'
      group_id: string
      call: AudioCallDto
      reason?: string
    }
  | {
      type: 'group_call.missed'
      group_id: string
      call: AudioCallDto
    }
  | {
      type: 'group_call.failed'
      group_id: string
      call: AudioCallDto
      reason?: string
    }
  | {
      type: 'group_call.reconnecting'
      group_id: string
      call: AudioCallDto
    }
  | {
      type: 'group_call.state.sync'
      group_id: string
      call: AudioCallDto | null
    }
  // Phase 10: Real-Time E2EE Device, Commit, Welcome & Call Key Events
  | {
      type: 'e2ee.device.pending_approval'
      device_id: string
      device_label: string
      platform: string
      fingerprint: string
    }
  | {
      type: 'e2ee.device.approved'
      device_id: string
      approved_by_device_id: string
    }
  | {
      type: 'e2ee.device.revoked'
      device_id: string
      revoked_at: string
    }
  | {
      type: 'e2ee.rekey_required'
      target_type?: 'direct_conversation' | 'group'
      target_id?: string
      conversation_id?: string
      group_id?: string
      reason: string
    }
  | {
      type: 'e2ee.commit.created'
      commit: {
        id: string
        target_type: 'direct_conversation' | 'group'
        target_id: string
        epoch: number
        membership_epoch: number
        commit_kind: string
        sender_device_id: string
        commit_b64: string
        ratchet_tree_b64: string
        created_at: string
      }
    }
  | {
      type: 'e2ee.welcome.created'
      welcome: {
        id: string
        target_type: 'direct_conversation' | 'group'
        target_id: string
        recipient_device_id: string
        epoch: number
        welcome_b64: string
        ratchet_tree_b64: string
        created_at: string
      }
    }
  | {
      type: 'call.e2ee_key'
      call_id: string
      call_scope: 'individual' | 'group'
      key_epoch: number
      mls_epoch: number
      sender_device_id: string
      recipient_device_id: string
      ciphertext_b64: string
    }
  | {
      type: 'call.e2ee_rotate_required'
      call_id: string
      reason: string
    }

export const SUPPORTED_REACTION_EMOJIS = [
  '👍',
  '❤️',
  '😂',
  '😮',
  '😢',
  '🙏',
  '🔥',
  '🎉',
  '✅',
  '👀',
] as const

export function formatMessageTimestamp(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return new Intl.DateTimeFormat(undefined, {
    hour: '2-digit',
    minute: '2-digit',
  }).format(d)
}
