import { createContext } from 'react'
import type {
  ConversationE2eeStatusDto,
  DirectMessageDto,
  GroupE2eeStatusDto,
  GroupMessageDto,
} from '../../lib/apiClient'
import type { ServerWsEvent } from '../chats/types'
import type {
  DecryptedMessageContent,
  E2eeAppPayloadV1,
  E2eeLocalDeviceIdentity,
} from './types'

export interface E2eeContextValue {
  isReady: boolean
  isSupported: boolean
  deviceIdentity: E2eeLocalDeviceIdentity | null
  deviceError: string | null
  statusVersion: number
  refreshDeviceStatus: () => Promise<void>
  getConversationStatus: (
    conversationId: string,
    forceRefresh?: boolean,
  ) => Promise<ConversationE2eeStatusDto | null>
  getGroupStatus: (
    groupId: string,
    forceRefresh?: boolean,
  ) => Promise<GroupE2eeStatusDto | null>
  initializeOrRekeyConversation: (
    conversationId: string,
  ) => Promise<ConversationE2eeStatusDto | null>
  initializeOrRekeyGroup: (groupId: string) => Promise<GroupE2eeStatusDto | null>
  encryptConversationPayload: (
    conversationId: string,
    payload: E2eeAppPayloadV1,
    clientMessageId?: string,
  ) => Promise<{
    ciphertext_b64: string
    mls_epoch: number
    sender_device_id: string
  }>
  encryptGroupPayload: (
    groupId: string,
    payload: E2eeAppPayloadV1,
    clientMessageId?: string,
  ) => Promise<{
    ciphertext_b64: string
    mls_epoch: number
    sender_device_id: string
  }>
  cacheSentPlaintext: (
    messageId: string,
    editedAt: string | null | undefined,
    payload: E2eeAppPayloadV1,
  ) => Promise<void>
  decryptDirectMessage: (msg: DirectMessageDto) => Promise<DecryptedMessageContent>
  decryptGroupMessage: (msg: GroupMessageDto) => Promise<DecryptedMessageContent>
  verifyConversationPeer: (conversationId: string, safetyNumber60: string) => Promise<void>
  verifyGroupMemberLocally: (
    groupId: string,
    memberKey: string,
    expectedSafetyNumber60: string,
    memberFingerprintSha256: string,
  ) => Promise<void>
  rebootstrapSession: (
    targetType: 'direct_conversation' | 'group',
    targetId: string,
  ) => Promise<void>
  approvePendingDevice: (targetDeviceId: string) => Promise<void>
  revokeDevice: (targetDeviceId: string) => Promise<void>
  uploadEncryptedBackup: (
    passphrase: string,
    options?: { includeMlsSessions?: boolean },
  ) => Promise<void>
  restoreEncryptedBackup: (passphrase: string) => Promise<boolean>
  deleteEncryptedBackup: () => Promise<void>
  distributeCallSframeKey: (params: {
    callId: string
    callScope: 'individual' | 'group'
    conversationOrGroupId: string
    rawMediaKey: Uint8Array
    keyEpoch: number
    expectedSframeKeyEpoch?: number
  }) => Promise<number>
  fetchAndUnwrapCallSframeKey: (callId: string) => Promise<{
    rawKey: Uint8Array
    keyEpoch: number
  } | null>
  unwrapIncomingCallKeyEvent: (
    ev: Extract<ServerWsEvent, { type: 'call.e2ee_key' }>,
  ) => Promise<{ rawKey: Uint8Array; keyEpoch: number } | null>
  handleWsE2eeEvent: (event: ServerWsEvent) => Promise<void>
}

export const E2eeContext = createContext<E2eeContextValue | undefined>(undefined)
