import type { GroupConversationDto, GroupMessageDto } from '../../lib/apiClient'

import type { EncryptedAttachmentKeyMeta } from '../e2ee/types'

export type GroupFilter = 'all' | 'pinned' | 'archived'

export type GroupConversationItem = GroupConversationDto

export type GroupMessageItem = GroupMessageDto & {
  errorMessage?: string
  decryptedAttachmentsMeta?: Record<string, EncryptedAttachmentKeyMeta>
  decryptError?: string | null
}

export interface GroupOutboxEntry {
  client_message_id: string
  group_id: string
  content: string
  attachment_ids?: string[]
  reply_to_message_id: string | null
  encryption_version?: number
  mls_epoch?: number
  sender_device_id?: string
  ciphertext_b64?: string
  retryCount?: number
}
