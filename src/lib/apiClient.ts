import { readApiEnvConfig, type ApiEnvConfig } from './env'
import { supabase } from './supabase'

export type ApiErrorKind =
  | 'unconfigured'
  | 'unauthorized'
  | 'forbidden'
  | 'validation'
  | 'conflict'
  | 'rate_limited'
  | 'service_unavailable'
  | 'network_unavailable'
  | 'aborted'
  | 'unknown'

export class ApiClientError extends Error {
  readonly kind: ApiErrorKind
  readonly status?: number
  readonly payload?: Record<string, unknown>

  constructor(
    kind: ApiErrorKind,
    message: string,
    status?: number,
    payload?: Record<string, unknown>,
  ) {
    super(message)
    this.name = 'ApiClientError'
    this.kind = kind
    this.status = status
    this.payload = payload
  }
}

export interface BackendHealthDto {
  status: 'ok' | 'degraded'
  service: string
  version: string
  checks: {
    database: string
    redis: string
  }
}

export interface BackendProfileDto {
  display_name: string
  account_status: 'active' | 'suspended' | 'pending_delete'
  created_at: string
  updated_at: string
}

export interface BackendAccountStatusDto {
  account_status: 'active' | 'suspended' | 'pending_delete'
  profile_initialized: boolean
  privacy_configured: boolean
  updated_at: string
}

export type BackendGroupAddPermission = 'contacts' | 'invite_approval_only' | 'nobody'
export type BackendLastSeenVisibility = 'everyone' | 'contacts' | 'nobody'
export type BackendNotificationVisibility = 'hidden' | 'sender_only'

export interface BackendPrivacySettingsDto {
  group_add_permission: BackendGroupAddPermission
  last_seen_visibility: BackendLastSeenVisibility
  read_receipts_enabled: boolean
  contact_discovery_enabled: boolean
  notification_content_visibility: BackendNotificationVisibility
  updated_at: string
}

export interface BackendDeviceDto {
  id: string
  device_label: string
  platform: 'web' | 'ios' | 'android'
  created_at: string
  last_active_at: string
  revoked_at: string | null
  is_current?: boolean
  e2ee_ciphersuite?: string | null
  e2ee_trust_state?: 'active' | 'pending_approval' | 'revoked' | 'unregistered'
  e2ee_key_version?: number | null
  e2ee_fingerprint?: string | null
  identity_fingerprint_sha256?: string | null
  e2ee_identity_public_key_b64?: string | null
  e2ee_signing_public_key_b64?: string | null
  e2ee_proof_signature_b64?: string | null
  e2ee_endorsed_by_device_id?: string | null
  e2ee_endorsement_signature_b64?: string | null
  available_key_packages?: number
  e2ee_approved_at?: string | null
}

export interface BackendSessionDto {
  id: string
  created_at: string
  last_active_at: string
  revoked_at: string | null
  is_current: boolean
}

export interface PaginatedResponse<T> {
  count: number
  next: string | null
  previous: string | null
  results: T[]
}

export type MessageDeliveryStatus = 'sending' | 'sent' | 'delivered' | 'read' | 'failed'

export type MediaCategory =
  | 'image'
  | 'video_attachment'
  | 'pdf'
  | 'document'
  | 'audio'
  | 'voice'
  | 'group_photo'

export type MediaTargetType = 'direct_conversation' | 'group' | 'group_photo'

export type MediaAttachmentStatus =
  | 'pending_upload'
  | 'uploaded'
  | 'pending_scan'
  | 'ready'
  | 'rejected'
  | 'failed'
  | 'deleted'
  | 'expired'

export type MediaScanStatus = 'pending' | 'clean' | 'infected' | 'failed' | 'skipped_no_scanner'

export type MessageType =
  | 'text'
  | 'image'
  | 'video_attachment'
  | 'pdf'
  | 'document'
  | 'audio'
  | 'voice'
  | 'media'

export interface MediaAttachmentDto {
  id: string
  target_type: MediaTargetType
  media_category: MediaCategory
  original_filename: string
  file_extension: string
  mime_type: string
  size_bytes: number
  width: number | null
  height: number | null
  duration_ms: number | null
  status: MediaAttachmentStatus
  scan_status: MediaScanStatus
  exif_stripped: boolean
  has_thumbnail: boolean
  encryption_scheme: string
  key_epoch: number
  client_crypto_header?: {
    alg?: string
    ciphertext_sha256?: string
    has_encrypted_thumbnail?: boolean
    thumbnail_size_bytes?: number
  }
  failure_reason: string
  created_at: string
  ready_at: string | null
}

export interface SignedUploadInstructionDto {
  method: 'PUT'
  url: string
  token: string
  headers: Record<string, string>
  expires_at: string
}

export interface MediaUploadSessionResponseDto {
  attachment: MediaAttachmentDto
  upload: SignedUploadInstructionDto | null
  thumbnail_upload?: SignedUploadInstructionDto | null
  deduplicated?: boolean
}

export interface MediaDownloadResponseDto {
  attachment_id: string
  url: string
  expires_in: number
  expires_at: string
  variant: 'original' | 'thumbnail'
  content_disposition: 'attachment' | 'inline'
  filename: string
  mime_type: string
  size_bytes: number
  encryption_scheme?: string
  client_crypto_header?: Record<string, unknown>
}

export interface DirectMessageReplyDto {
  id: string
  seq_num: number
  sender_participant_id: string
  sender_display_name: string
  is_deleted: boolean
  encryption_version?: number
  excerpt: string
}

export interface MessageReactionAggregateDto {
  emoji: string
  count: number
  reacted_by_me: boolean
}

export interface DirectMessageDto {
  id: string
  conversation_id: string
  seq_num: number
  client_message_id: string
  sender_participant_id: string
  sender_display_name: string
  is_from_self: boolean
  message_type: MessageType
  encryption_version?: number
  is_encrypted?: boolean
  mls_epoch?: number | null
  sender_device_id?: string | null
  ciphertext_b64?: string
  content: string
  attachments?: MediaAttachmentDto[]
  is_forwarded: boolean
  is_edited: boolean
  edited_at: string | null
  is_deleted: boolean
  deleted_at: string | null
  reply_to: DirectMessageReplyDto | null
  reactions: MessageReactionAggregateDto[]
  status: MessageDeliveryStatus
  delivered_at: string | null
  seen_at: string | null
  created_at: string
  updated_at: string
}

export interface DirectConversationDto {
  id: string
  status: 'active' | 'closed'
  e2ee_enabled?: boolean
  current_mls_epoch?: number
  mls_rekey_required?: boolean
  peer_display_name: string
  self_participant_id: string
  peer_participant_id: string
  last_seq: number
  last_read_seq: number
  last_delivered_seq: number
  unread_count: number
  is_pinned: boolean
  pinned_at: string | null
  is_archived: boolean
  archived_at: string | null
  muted_until: string | null
  last_message_at: string | null
  last_message: DirectMessageDto | null
  created_at: string
  updated_at: string
}

export interface ConversationMessagesResponseDto {
  conversation_id: string
  last_seq: number
  self_last_read_seq: number
  has_more: boolean
  messages: DirectMessageDto[]
}

export interface WsTicketDto {
  ticket: string
  expires_in: number
  purpose: string
}

export type SafetyTargetType =
  | 'contact'
  | 'contact_request'
  | 'direct_conversation'
  | 'group_participant'

export type ReportCategory =
  | 'spam'
  | 'harassment'
  | 'impersonation'
  | 'abusive_behavior'
  | 'suspicious_activity'
  | 'other'

export interface ContactDto {
  id: string
  display_name: string
  local_nickname: string
  effective_name: string
  source: string
  recipient_token: string
  created_at: string
  updated_at: string
}

export interface DiscoverableUserDto {
  discovery_token: string
  display_name: string
  disambiguation_hint: string
}

export interface ContactRequestDto {
  id: string
  direction: 'incoming' | 'outgoing'
  peer_display_name: string
  status: 'pending' | 'accepted' | 'rejected' | 'cancelled'
  source: string
  intro_note: string
  created_at: string
  responded_at: string | null
}

export interface ContactInvitationDto {
  id: string
  label: string
  max_uses: number | null
  use_count: number
  remaining_uses: number | null
  expires_at: string
  revoked_at: string | null
  is_active: boolean
  created_at: string
  invite_token?: string
  qr_payload?: string
}

export interface BlockedUserDto {
  id: string
  display_name: string
  created_at: string
}

export interface UserReportResponseDto {
  id: string
  category: ReportCategory
  status: string
  created_at: string
}

export type GroupWhoPolicy = 'admins' | 'all_members'

export interface GroupMessageDto extends DirectMessageDto {
  group_id?: string
}

export interface GroupConversationDto {
  id: string
  name: string
  description: string
  who_can_add_members: GroupWhoPolicy
  who_can_edit_info: GroupWhoPolicy
  join_approval_required: boolean
  invite_links_enabled: boolean
  e2ee_enabled?: boolean
  current_key_epoch?: number
  current_mls_epoch?: number
  mls_rekey_required?: boolean
  max_members: number
  member_count: number
  my_role: 'admin' | 'member'
  self_participant_id: string
  last_seq: number
  last_read_seq: number
  last_delivered_seq: number
  unread_count: number
  is_pinned: boolean
  pinned_at: string | null
  is_archived: boolean
  archived_at: string | null
  muted_until: string | null
  last_message_at: string | null
  last_message: GroupMessageDto | null
  photo_upload_supported: boolean
  has_photo?: boolean
  photo_attachment_id?: string | null
  photo_updated_at?: string | null
  created_at: string
  updated_at: string
}

export interface GroupOrdinaryRosterMemberDto {
  display_name: string
}

export interface GroupAdminMemberDto {
  participant_id: string
  display_name: string
  role: 'admin' | 'member'
  joined_at: string
  is_self: boolean
}

export interface GroupInvitationDto {
  id: string
  group_id: string
  group_name: string
  invite_type: 'link' | 'qr' | 'direct'
  target_display_name: string | null
  max_uses: number | null
  use_count: number
  remaining_uses: number | null
  expires_at: string | null
  revoked_at: string | null
  accepted_at: string | null
  is_active: boolean
  created_at: string
  invite_token?: string
  qr_payload?: string
}

export interface GroupJoinRequestDto {
  id: string
  group_id: string
  requester_display_name: string
  status: 'pending' | 'approved' | 'rejected'
  note: string
  created_at: string
}

export interface GroupMessagesResponseDto {
  group_id: string
  conversation_id: string
  last_seq: number
  self_last_read_seq: number
  has_more: boolean
  messages: GroupMessageDto[]
}

export type RedeemGroupInvitationResultDto =
  | {
      status: 'joined'
      group: GroupConversationDto
    }
  | {
      status: 'pending_approval'
      group_id: string
      group_name: string
      join_request_id: string
    }

// Phase 08 & 09: Individual & Group Audio Calling DTOs (audio-only, zero phone/PII/room exposure)
export type AudioCallStatus =
  | 'initiated'
  | 'ringing'
  | 'accepted'
  | 'active'
  | 'reconnecting'
  | 'ended'
  | 'rejected'
  | 'missed'
  | 'failed'
  | 'cancelled'

export interface GroupCallParticipantDto {
  display_name: string
  state: string
  is_self: boolean
}

export interface AudioCallDto {
  id: string
  conversation_id: string
  group_id?: string | null
  group_name?: string | null
  call_scope: 'individual' | 'group'
  media_mode: 'audio_only'
  encryption_mode: 'dtls_srtp_transport' | 'sframe_e2ee_v1' | string
  e2ee_enabled?: boolean
  sframe_required?: boolean
  sframe_key_epoch?: number
  direction: 'incoming' | 'outgoing'
  my_role: 'caller' | 'callee' | 'initiator' | 'member' | string
  is_initiator?: boolean
  can_end_call?: boolean
  peer_display_name: string
  initiator_display_name?: string
  status: AudioCallStatus
  my_participant_state: string
  peer_participant_state: string
  max_participants?: number
  active_participant_count?: number
  participants?: GroupCallParticipantDto[]
  initiated_at: string
  ringing_at: string | null
  ring_expires_at: string
  accepted_at: string | null
  connected_at: string | null
  ended_at: string | null
  duration_seconds: number | null
  ended_by_me: boolean
  end_reason: string
  created_at: string
  updated_at: string
}

export interface LiveKitCredentialsDto {
  url: string
  token: string
  expires_in: number
  media_mode: 'audio_only'
  audio_only: true
  encryption_mode: string
  e2ee_enabled: boolean
  sframe_required?: boolean
  sframe_key_epoch?: number
}

// Phase 10: E2EE Key Registry, MLS DS & Verification DTOs
export interface E2eeDeviceBundleDto {
  device_id: string
  owner_role?: 'self' | 'peer'
  display_name?: string
  device_label?: string
  is_self_device?: boolean
  platform: 'web' | 'ios' | 'android'
  ciphersuite: string
  signing_public_key_b64: string
  identity_public_key_b64: string
  identity_fingerprint_sha256: string
  key_version: number
  key_package_b64?: string
  key_package_hash?: string
  member_tag?: string
  proof_signature_b64?: string
  endorsed_by_device_id?: string | null
  endorsement_signature_b64?: string
}

export interface E2eeVerificationDto {
  peer_verified: boolean
  verification_state: 'unverified' | 'verified' | 'identity_changed'
  identity_changed: boolean
  safety_number_60: string
  qr_payload: string
  account_fingerprint_sha256: string
  self_account_fingerprint_sha256: string
  verified_at: string | null
}

export interface ConversationE2eeStatusDto {
  conversation_id: string
  e2ee_enabled: boolean
  current_mls_epoch: number
  mls_rekey_required: boolean
  encryption_status:
    | 'encrypted'
    | 'encrypted_unverified'
    | 'identity_changed'
    | 'rekey_required'
    | 'setup_incomplete'
  verification: E2eeVerificationDto
  devices: E2eeDeviceBundleDto[]
}

export interface GroupE2eeStatusDto {
  group_id: string
  e2ee_enabled: boolean
  current_key_epoch: number
  current_mls_epoch: number
  mls_rekey_required: boolean
  encryption_status:
    | 'encrypted'
    | 'encrypted_unverified'
    | 'identity_changed'
    | 'rekey_required'
    | 'setup_incomplete'
  identity_changed_members: string[]
  devices: E2eeDeviceBundleDto[]
}

export interface E2eeMlsCommitDto {
  id: string
  target_type: 'direct_conversation' | 'group'
  target_id: string
  epoch: number
  membership_epoch: number
  commit_kind: 'init' | 'add' | 'remove' | 'update' | 'commit' | 'rebootstrap' | string
  sender_device_id: string
  commit_b64: string
  ratchet_tree_b64: string
  epoch_credentials?: Array<{
    device_id: string
    ciphersuite?: string
    signing_public_key_b64: string
    identity_public_key_b64?: string
    identity_fingerprint_sha256?: string
    key_version?: number
    proof_signature_b64?: string
    endorsed_by_device_id?: string | null
    endorsement_signature_b64?: string
  }>
  created_at: string
}

export interface E2eeMlsWelcomeDto {
  id: string
  target_type: 'direct_conversation' | 'group'
  target_id: string
  recipient_device_id: string
  epoch: number
  welcome_b64: string
  ratchet_tree_b64: string
  created_at: string
}

export interface E2eeBackupDto {
  wrapping_alg: string
  kdf_salt_b64: string
  kdf_iterations: number
  nonce_b64: string
  ciphertext_b64: string
  backup_version: number
  updated_at: string
}

export interface CallE2eeKeyEnvelopeDto {
  key_epoch: number
  mls_epoch: number
  sender_device_id: string
  recipient_device_id: string
  ciphertext_b64: string
  created_at: string
}

export interface AudioCallWithTokenDto {
  call: AudioCallDto
  livekit: LiveKitCredentialsDto | null
}

export interface CallHistoryResponseDto {
  results: AudioCallDto[]
  has_more: boolean
  next_cursor: string | null
}

export interface ApiClientDependencies {
  config?: ApiEnvConfig
  getAccessToken?: () => Promise<string | null>
  refreshAccessToken?: () => Promise<string | null>
  onUnauthorized?: () => Promise<void> | void
  fetchImpl?: typeof fetch
  timeoutMs?: number
  retryDelayMs?: number
}

const DEFAULT_TIMEOUT_MS = 8000
const DEFAULT_RETRY_DELAY_MS = 250

async function defaultGetAccessToken(): Promise<string | null> {
  if (!supabase) return null
  const { data } = await supabase.auth.getSession()
  return data.session?.access_token ?? null
}

async function defaultRefreshAccessToken(): Promise<string | null> {
  if (!supabase) return null
  const { data, error } = await supabase.auth.refreshSession()
  if (error) return null
  return data.session?.access_token ?? null
}

async function defaultOnUnauthorized(): Promise<void> {
  if (!supabase) return
  try {
    await supabase.auth.signOut({ scope: 'local' })
  } catch {
    // Best-effort local SDK cleanup when backend rejects an expired token.
  }
}

function combineSignals(callerSignal: AbortSignal | undefined, timeoutMs: number): {
  signal: AbortSignal
  cleanup: () => void
} {
  const controller = new AbortController()
  const onCallerAbort = () => controller.abort()

  if (callerSignal) {
    if (callerSignal.aborted) {
      controller.abort()
    } else {
      callerSignal.addEventListener('abort', onCallerAbort, { once: true })
    }
  }

  const timer = globalThis.setTimeout(() => controller.abort(), timeoutMs)

  return {
    signal: controller.signal,
    cleanup: () => {
      globalThis.clearTimeout(timer)
      callerSignal?.removeEventListener('abort', onCallerAbort)
    },
  }
}

async function waitMs(ms: number): Promise<void> {
  if (ms <= 0) return
  await new Promise((resolve) => globalThis.setTimeout(resolve, ms))
}

function mapStatusToErrorKind(status: number): ApiErrorKind {
  if (status === 401) return 'unauthorized'
  if (status === 403) return 'forbidden'
  if (status === 400) return 'validation'
  if (status === 409) return 'conflict'
  if (status === 429) return 'rate_limited'
  if (status >= 500) return 'service_unavailable'
  return 'unknown'
}

let activeClientDeviceId: string | null = null

export function setActiveClientDeviceId(deviceId: string | null): void {
  activeClientDeviceId = deviceId
}

export function getActiveClientDeviceId(): string | null {
  return activeClientDeviceId
}

export function createBackendApiClient(deps: ApiClientDependencies = {}) {
  const getConfig = (): ApiEnvConfig => deps.config ?? readApiEnvConfig()
  const getToken = deps.getAccessToken ?? defaultGetAccessToken
  const refreshToken = deps.refreshAccessToken ?? defaultRefreshAccessToken
  const handleUnauthorized = deps.onUnauthorized ?? defaultOnUnauthorized
  const fetchFn = deps.fetchImpl ?? globalThis.fetch
  const timeoutMs = deps.timeoutMs ?? DEFAULT_TIMEOUT_MS
  const retryDelayMs = deps.retryDelayMs ?? DEFAULT_RETRY_DELAY_MS

  async function executeRequest<T>(
    path: string,
    options: {
      method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
      body?: unknown
      signal?: AbortSignal
      requireAuth?: boolean
      deviceId?: string | null
    } = {},
  ): Promise<T> {
    const config = getConfig()
    if (!config.isConfigured || !config.baseUrl) {
      throw new ApiClientError(
        'unconfigured',
        config.errorMessage ?? 'Backend API URL is not configured.',
      )
    }

    const method = options.method ?? 'GET'
    const requireAuth = options.requireAuth ?? true
    const isIdempotent = method === 'GET'
    const maxAttempts = isIdempotent ? 2 : 1

    let token: string | null = null
    if (requireAuth) {
      token = await getToken()
      if (!token) {
        throw new ApiClientError(
          'unauthorized',
          'Authentication session expired or missing. Please sign in again.',
          401,
        )
      }
    }

    let attemptedRefresh = false

    for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
      if (options.signal?.aborted) {
        throw new ApiClientError('aborted', 'Request was cancelled.')
      }

      const headers: Record<string, string> = {
        Accept: 'application/json',
        'X-Client-Device': 'Web Browser',
        'X-Client-Platform': 'web',
      }
      const effectiveDeviceId = options.deviceId ?? activeClientDeviceId
      if (effectiveDeviceId) {
        headers['X-Client-Device-Id'] = effectiveDeviceId
      }
      if (options.body !== undefined) {
        headers['Content-Type'] = 'application/json'
      }
      if (requireAuth && token) {
        headers.Authorization = `Bearer ${token}`
      }

      const { signal, cleanup } = combineSignals(options.signal, timeoutMs)
      try {
        const response = await fetchFn(`${config.baseUrl}${path}`, {
          method,
          headers,
          body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
          signal,
        })

        if (response.status === 401 && requireAuth && !attemptedRefresh) {
          attemptedRefresh = true
          const nextToken = await refreshToken()
          if (nextToken) {
            token = nextToken
            const retrySignal = combineSignals(options.signal, timeoutMs)
            try {
              const retryResp = await fetchFn(`${config.baseUrl}${path}`, {
                method,
                headers: { ...headers, Authorization: `Bearer ${nextToken}` },
                body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
                signal: retrySignal.signal,
              })
              if (retryResp.ok) {
                return retryResp.status === 204
                  ? (undefined as T)
                  : ((await retryResp.json()) as T)
              }
              if (retryResp.status === 401) {
                await handleUnauthorized()
                throw new ApiClientError(
                  'unauthorized',
                  'Your session expired. Please sign in again.',
                  401,
                )
              }
              const parsedErr = await safeReadErrorPayload(retryResp)
              throw new ApiClientError(
                mapStatusToErrorKind(retryResp.status),
                parsedErr.message,
                retryResp.status,
                parsedErr.payload,
              )
            } finally {
              retrySignal.cleanup()
            }
          }

          await handleUnauthorized()
          throw new ApiClientError(
            'unauthorized',
            'Your session expired. Please sign in again.',
            401,
          )
        }

        if (response.ok) {
          return response.status === 204
            ? (undefined as T)
            : ((await response.json()) as T)
        }

        const kind = mapStatusToErrorKind(response.status)
        if (isIdempotent && kind === 'service_unavailable' && attempt < maxAttempts) {
          await waitMs(retryDelayMs)
          continue
        }

        const parsedErr = await safeReadErrorPayload(response)
        throw new ApiClientError(kind, parsedErr.message, response.status, parsedErr.payload)
      } catch (err) {
        if (err instanceof ApiClientError) {
          throw err
        }
        if (err instanceof DOMException && err.name === 'AbortError') {
          if (options.signal?.aborted) {
            throw new ApiClientError('aborted', 'Request was cancelled.')
          }
          if (isIdempotent && attempt < maxAttempts) {
            await waitMs(retryDelayMs)
            continue
          }
          throw new ApiClientError(
            'network_unavailable',
            'Backend request timed out. Check your connection and retry.',
          )
        }
        if (isIdempotent && attempt < maxAttempts) {
          await waitMs(retryDelayMs)
          continue
        }
        throw new ApiClientError(
          'network_unavailable',
          'Backend service is currently unreachable.',
        )
      } finally {
        cleanup()
      }
    }

    throw new ApiClientError('service_unavailable', 'Backend service unavailable.')
  }

  return {
    get isConfigured(): boolean {
      return getConfig().isConfigured
    },
    get configError(): string | null {
      return getConfig().errorMessage
    },
    getHealth: (signal?: AbortSignal) =>
      executeRequest<BackendHealthDto>('/api/v1/health/', {
        method: 'GET',
        requireAuth: false,
        signal,
      }),
    getProfile: (signal?: AbortSignal) =>
      executeRequest<BackendProfileDto>('/api/v1/me/', { method: 'GET', signal }),
    updateDisplayName: (displayName: string, signal?: AbortSignal) =>
      executeRequest<BackendProfileDto>('/api/v1/me/', {
        method: 'PATCH',
        body: { display_name: displayName },
        signal,
      }),
    getAccountStatus: (signal?: AbortSignal) =>
      executeRequest<BackendAccountStatusDto>('/api/v1/me/status/', { method: 'GET', signal }),
    getPrivacySettings: (signal?: AbortSignal) =>
      executeRequest<BackendPrivacySettingsDto>('/api/v1/me/privacy/', { method: 'GET', signal }),
    updatePrivacySettings: (
      patch: Partial<
        Pick<
          BackendPrivacySettingsDto,
          | 'group_add_permission'
          | 'last_seen_visibility'
          | 'read_receipts_enabled'
          | 'contact_discovery_enabled'
          | 'notification_content_visibility'
        >
      >,
      signal?: AbortSignal,
    ) =>
      executeRequest<BackendPrivacySettingsDto>('/api/v1/me/privacy/', {
        method: 'PATCH',
        body: patch,
        signal,
      }),
    getDevices: (signal?: AbortSignal) =>
      executeRequest<PaginatedResponse<BackendDeviceDto>>('/api/v1/me/devices/', {
        method: 'GET',
        signal,
      }),
    getSessions: (signal?: AbortSignal) =>
      executeRequest<PaginatedResponse<BackendSessionDto>>('/api/v1/me/sessions/', {
        method: 'GET',
        signal,
      }),
    getWsTicket: (signal?: AbortSignal) =>
      executeRequest<WsTicketDto>('/api/v1/ws/ticket/', {
        method: 'POST',
        signal,
      }),
    getConversations: (
      params?: { filter?: 'all' | 'pinned' | 'archived'; q?: string },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (params?.filter) search.set('filter', params.filter)
      if (params?.q?.trim()) search.set('q', params.q.trim())
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<PaginatedResponse<DirectConversationDto>>(
        `/api/v1/conversations/${suffix}`,
        { method: 'GET', signal },
      )
    },
    createOrGetConversation: (recipientToken: string, signal?: AbortSignal) =>
      executeRequest<DirectConversationDto>('/api/v1/conversations/', {
        method: 'POST',
        body: { recipient_token: recipientToken },
        signal,
      }),
    getConversationDetail: (conversationId: string, signal?: AbortSignal) =>
      executeRequest<DirectConversationDto>(`/api/v1/conversations/${conversationId}/`, {
        method: 'GET',
        signal,
      }),
    updateConversationPreferences: (
      conversationId: string,
      patch: {
        is_pinned?: boolean
        is_archived?: boolean
        muted_until?: string | null
        clear_mute?: boolean
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<DirectConversationDto>(
        `/api/v1/conversations/${conversationId}/preferences/`,
        {
          method: 'PATCH',
          body: patch,
          signal,
        },
      ),
    getConversationMessages: (
      conversationId: string,
      params?: { before_seq?: number; after_seq?: number; limit?: number },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (params?.before_seq !== undefined) search.set('before_seq', String(params.before_seq))
      if (params?.after_seq !== undefined) search.set('after_seq', String(params.after_seq))
      if (params?.limit !== undefined) search.set('limit', String(params.limit))
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<ConversationMessagesResponseDto>(
        `/api/v1/conversations/${conversationId}/messages/${suffix}`,
        { method: 'GET', signal },
      )
    },
    sendMessageRest: (
      conversationId: string,
      payload: {
        content: string
        attachment_ids?: string[]
        client_message_id?: string
        reply_to_message_id?: string | null
        encryption_version?: number
        mls_epoch?: number
        sender_device_id?: string
        ciphertext_b64?: string
        is_forwarded?: boolean
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<DirectMessageDto>(`/api/v1/conversations/${conversationId}/messages/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    ackConversationDelivered: (
      conversationId: string,
      upToSeq?: number,
      signal?: AbortSignal,
    ) =>
      executeRequest<{ changed: boolean; up_to_seq: number }>(
        `/api/v1/conversations/${conversationId}/delivered/`,
        {
          method: 'POST',
          body: upToSeq !== undefined ? { up_to_seq: upToSeq } : {},
          signal,
        },
      ),
    ackConversationRead: (conversationId: string, upToSeq?: number, signal?: AbortSignal) =>
      executeRequest<{ changed: boolean; up_to_seq: number; unread_count: number }>(
        `/api/v1/conversations/${conversationId}/read/`,
        {
          method: 'POST',
          body: upToSeq !== undefined ? { up_to_seq: upToSeq } : {},
          signal,
        },
      ),
    editMessage: (
      messageId: string,
      content: string,
      signalOrE2ee?:
        | AbortSignal
        | {
            encryption_version?: number
            mls_epoch?: number
            sender_device_id?: string
            ciphertext_b64?: string
            signal?: AbortSignal
          },
    ) => {
      const isSignal =
        signalOrE2ee instanceof AbortSignal ||
        (typeof signalOrE2ee === 'object' && signalOrE2ee !== null && 'aborted' in signalOrE2ee)
      const signal = isSignal
        ? (signalOrE2ee as AbortSignal)
        : (signalOrE2ee as { signal?: AbortSignal } | undefined)?.signal
      const e2eeOpts =
        !isSignal && signalOrE2ee && typeof signalOrE2ee === 'object'
          ? (signalOrE2ee as {
              encryption_version?: number
              mls_epoch?: number
              sender_device_id?: string
              ciphertext_b64?: string
            })
          : undefined
      const body = e2eeOpts
        ? {
            content,
            encryption_version: e2eeOpts.encryption_version,
            mls_epoch: e2eeOpts.mls_epoch,
            sender_device_id: e2eeOpts.sender_device_id,
            ciphertext_b64: e2eeOpts.ciphertext_b64,
          }
        : { content }
      return executeRequest<DirectMessageDto>(`/api/v1/messages/${messageId}/`, {
        method: 'PATCH',
        body,
        signal,
      })
    },
    deleteMessage: (
      messageId: string,
      scope: 'me' | 'everyone',
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        id: string
        conversation_id: string
        scope: 'me' | 'everyone'
        is_deleted: boolean
        deleted_at: string | null
      }>(`/api/v1/messages/${messageId}/delete/`, {
        method: 'POST',
        body: { scope },
        signal,
      }),
    forwardMessage: (
      messageId: string,
      payload: { target_conversation_id: string; client_message_id?: string },
      signal?: AbortSignal,
    ) =>
      executeRequest<DirectMessageDto>(`/api/v1/messages/${messageId}/forward/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    toggleMessageReaction: (
      messageId: string,
      emoji: string | null,
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        message_id: string
        action: 'added' | 'updated' | 'removed'
        emoji: string | null
        reactions: MessageReactionAggregateDto[]
      }>(`/api/v1/messages/${messageId}/reactions/`, {
        method: emoji === null ? 'DELETE' : 'POST',
        body: emoji === null ? undefined : { emoji },
        signal,
      }),

    // Phase 06: Contacts, Invitations, Discovery, Blocking & Reporting
    listContacts: (q?: string, signal?: AbortSignal) => {
      const search = new URLSearchParams()
      if (q?.trim()) search.set('q', q.trim())
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<PaginatedResponse<ContactDto>>(`/api/v1/contacts/${suffix}`, {
        method: 'GET',
        signal,
      })
    },
    updateContactNickname: (
      contactId: string,
      localNickname: string,
      signal?: AbortSignal,
    ) =>
      executeRequest<ContactDto>(`/api/v1/contacts/${contactId}/`, {
        method: 'PATCH',
        body: { local_nickname: localNickname },
        signal,
      }),
    removeContact: (contactId: string, signal?: AbortSignal) =>
      executeRequest<{ removed: boolean; id: string }>(`/api/v1/contacts/${contactId}/`, {
        method: 'DELETE',
        signal,
      }),
    discoverContacts: (q: string, signal?: AbortSignal) => {
      const search = new URLSearchParams({ q: q.trim() })
      return executeRequest<{ results: DiscoverableUserDto[] }>(
        `/api/v1/contacts/discover/?${search.toString()}`,
        { method: 'GET', signal },
      )
    },
    listContactRequests: (
      params?: {
        direction?: 'all' | 'incoming' | 'outgoing'
        status?: 'pending' | 'accepted' | 'rejected' | 'cancelled' | 'all'
      },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (params?.direction) search.set('direction', params.direction)
      if (params?.status) search.set('status', params.status)
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<PaginatedResponse<ContactRequestDto>>(
        `/api/v1/contact-requests/${suffix}`,
        { method: 'GET', signal },
      )
    },
    createContactRequest: (
      payload: { invite_token?: string; discovery_token?: string; intro_note?: string },
      signal?: AbortSignal,
    ) =>
      executeRequest<ContactRequestDto>('/api/v1/contact-requests/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    acceptContactRequest: (requestId: string, signal?: AbortSignal) =>
      executeRequest<ContactDto>(`/api/v1/contact-requests/${requestId}/accept/`, {
        method: 'POST',
        signal,
      }),
    rejectContactRequest: (requestId: string, signal?: AbortSignal) =>
      executeRequest<ContactRequestDto>(`/api/v1/contact-requests/${requestId}/reject/`, {
        method: 'POST',
        signal,
      }),
    cancelContactRequest: (requestId: string, signal?: AbortSignal) =>
      executeRequest<ContactRequestDto>(`/api/v1/contact-requests/${requestId}/cancel/`, {
        method: 'POST',
        signal,
      }),
    listContactInvitations: (signal?: AbortSignal) =>
      executeRequest<{ results: ContactInvitationDto[] }>('/api/v1/invitations/', {
        method: 'GET',
        signal,
      }),
    createContactInvitation: (
      payload: { label?: string; max_uses?: number | null; expires_in_hours?: number },
      signal?: AbortSignal,
    ) =>
      executeRequest<ContactInvitationDto>('/api/v1/invitations/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    revokeContactInvitation: (invitationId: string, signal?: AbortSignal) =>
      executeRequest<{ revoked: boolean; id: string }>(`/api/v1/invitations/${invitationId}/`, {
        method: 'DELETE',
        signal,
      }),
    redeemContactInvitation: (token: string, introNote?: string, signal?: AbortSignal) =>
      executeRequest<ContactRequestDto>('/api/v1/invitations/redeem/', {
        method: 'POST',
        body: { token, intro_note: introNote ?? '' },
        signal,
      }),
    listBlocks: (signal?: AbortSignal) =>
      executeRequest<{ results: BlockedUserDto[] }>('/api/v1/blocks/', {
        method: 'GET',
        signal,
      }),
    blockUser: (
      payload: { target_type: SafetyTargetType; target_id: string; group_id?: string },
      signal?: AbortSignal,
    ) =>
      executeRequest<BlockedUserDto>('/api/v1/blocks/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    unblockUser: (blockId: string, signal?: AbortSignal) =>
      executeRequest<{ unblocked: boolean; id: string }>(`/api/v1/blocks/${blockId}/`, {
        method: 'DELETE',
        signal,
      }),
    submitReport: (
      payload: {
        target_type: SafetyTargetType
        target_id: string
        group_id?: string
        category: ReportCategory
        description: string
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<UserReportResponseDto>('/api/v1/reports/', {
        method: 'POST',
        body: payload,
        signal,
      }),

    // Phase 06: Groups, Privacy Roster, Invitations, Join Approvals & Group Messaging
    listGroups: (
      params?: { filter?: 'all' | 'pinned' | 'archived'; q?: string },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (params?.filter) search.set('filter', params.filter)
      if (params?.q?.trim()) search.set('q', params.q.trim())
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<PaginatedResponse<GroupConversationDto>>(`/api/v1/groups/${suffix}`, {
        method: 'GET',
        signal,
      })
    },
    createGroup: (
      payload: {
        name: string
        description?: string
        member_contact_ids?: string[]
        who_can_add_members?: GroupWhoPolicy
        who_can_edit_info?: GroupWhoPolicy
        join_approval_required?: boolean
        invite_links_enabled?: boolean
        max_members?: number
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        group: GroupConversationDto
        added_count: number
        invited_count: number
        skipped_count: number
      }>('/api/v1/groups/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    getGroupDetail: (groupId: string, signal?: AbortSignal) =>
      executeRequest<GroupConversationDto>(`/api/v1/groups/${groupId}/`, {
        method: 'GET',
        signal,
      }),
    updateGroup: (
      groupId: string,
      patch: {
        name?: string
        description?: string
        who_can_add_members?: GroupWhoPolicy
        who_can_edit_info?: GroupWhoPolicy
        join_approval_required?: boolean
        invite_links_enabled?: boolean
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<GroupConversationDto>(`/api/v1/groups/${groupId}/`, {
        method: 'PATCH',
        body: patch,
        signal,
      }),
    deleteGroup: (groupId: string, signal?: AbortSignal) =>
      executeRequest<{ deleted: boolean; group_id: string }>(`/api/v1/groups/${groupId}/`, {
        method: 'DELETE',
        signal,
      }),
    updateGroupPreferences: (
      groupId: string,
      patch: {
        is_pinned?: boolean
        is_archived?: boolean
        muted_until?: string | null
        clear_mute?: boolean
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<GroupConversationDto>(`/api/v1/groups/${groupId}/preferences/`, {
        method: 'PATCH',
        body: patch,
        signal,
      }),
    getOrdinaryGroupMembers: (groupId: string, signal?: AbortSignal) =>
      executeRequest<{ group_id: string; members: GroupOrdinaryRosterMemberDto[] }>(
        `/api/v1/groups/${groupId}/members/`,
        { method: 'GET', signal },
      ),
    addGroupMembers: (groupId: string, contactIds: string[], signal?: AbortSignal) =>
      executeRequest<{ added_count: number; invited_count: number; skipped_count: number }>(
        `/api/v1/groups/${groupId}/members/`,
        {
          method: 'POST',
          body: { contact_ids: contactIds },
          signal,
        },
      ),
    getAdminGroupMembers: (groupId: string, signal?: AbortSignal) =>
      executeRequest<{ group_id: string; members: GroupAdminMemberDto[] }>(
        `/api/v1/groups/${groupId}/admin/members/`,
        { method: 'GET', signal },
      ),
    removeGroupMember: (groupId: string, participantId: string, signal?: AbortSignal) =>
      executeRequest<{ removed: boolean; left?: boolean; group_deleted?: boolean }>(
        `/api/v1/groups/${groupId}/members/${participantId}/`,
        { method: 'DELETE', signal },
      ),
    leaveGroup: (
      groupId: string,
      newAdminParticipantId?: string,
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        left: boolean
        group_deleted: boolean
        admin_changed?: boolean
      }>(`/api/v1/groups/${groupId}/leave/`, {
        method: 'POST',
        body: newAdminParticipantId ? { new_admin_participant_id: newAdminParticipantId } : {},
        signal,
      }),
    transferGroupAdmin: (
      groupId: string,
      payload: { target_participant_id: string; demote_self?: boolean },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        transferred: boolean
        group_id: string
        target_participant_id: string
        demoted_self: boolean
      }>(`/api/v1/groups/${groupId}/transfer-admin/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    listGroupInvitations: (groupId: string, signal?: AbortSignal) =>
      executeRequest<{ results: GroupInvitationDto[] }>(
        `/api/v1/groups/${groupId}/invitations/`,
        { method: 'GET', signal },
      ),
    createGroupInvitation: (
      groupId: string,
      payload: { invite_type?: 'link' | 'qr'; max_uses?: number | null; expires_in_hours?: number },
      signal?: AbortSignal,
    ) =>
      executeRequest<GroupInvitationDto>(`/api/v1/groups/${groupId}/invitations/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    revokeGroupInvitation: (groupId: string, invitationId: string, signal?: AbortSignal) =>
      executeRequest<{ revoked: boolean; id: string }>(
        `/api/v1/groups/${groupId}/invitations/${invitationId}/`,
        { method: 'DELETE', signal },
      ),
    listPendingGroupInvitations: (signal?: AbortSignal) =>
      executeRequest<{ results: GroupInvitationDto[] }>('/api/v1/groups/invitations/pending/', {
        method: 'GET',
        signal,
      }),
    redeemGroupInvitation: (
      payload: { token?: string; invitation_id?: string; note?: string },
      signal?: AbortSignal,
    ) =>
      executeRequest<RedeemGroupInvitationResultDto>('/api/v1/groups/invitations/redeem/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    declineGroupInvitation: (invitationId: string, signal?: AbortSignal) =>
      executeRequest<{ declined: boolean; invitation_id: string }>(
        `/api/v1/groups/invitations/${invitationId}/decline/`,
        { method: 'POST', signal },
      ),
    listGroupJoinRequests: (groupId: string, signal?: AbortSignal) =>
      executeRequest<{ results: GroupJoinRequestDto[] }>(
        `/api/v1/groups/${groupId}/join-requests/`,
        { method: 'GET', signal },
      ),
    createGroupJoinRequest: (
      groupId: string,
      payload: { invite_token: string; note?: string },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        status: string
        group_id: string
        group_name?: string
        join_request_id?: string
      }>(`/api/v1/groups/${groupId}/join-requests/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    reviewGroupJoinRequest: (
      groupId: string,
      requestId: string,
      decision: 'approve' | 'reject',
      signal?: AbortSignal,
    ) =>
      executeRequest<{ status: 'approved' | 'rejected'; id: string; group_id: string }>(
        `/api/v1/groups/${groupId}/join-requests/${requestId}/${decision}/`,
        { method: 'POST', signal },
      ),
    getGroupMessages: (
      groupId: string,
      params?: { before_seq?: number; after_seq?: number; limit?: number },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (params?.before_seq !== undefined) search.set('before_seq', String(params.before_seq))
      if (params?.after_seq !== undefined) search.set('after_seq', String(params.after_seq))
      if (params?.limit !== undefined) search.set('limit', String(params.limit))
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<GroupMessagesResponseDto>(
        `/api/v1/groups/${groupId}/messages/${suffix}`,
        { method: 'GET', signal },
      )
    },
    sendGroupMessageRest: (
      groupId: string,
      payload: {
        content: string
        attachment_ids?: string[]
        client_message_id?: string
        reply_to_message_id?: string | null
        encryption_version?: number
        mls_epoch?: number
        sender_device_id?: string
        ciphertext_b64?: string
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<GroupMessageDto>(`/api/v1/groups/${groupId}/messages/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    ackGroupDelivered: (groupId: string, upToSeq?: number, signal?: AbortSignal) =>
      executeRequest<{ changed: boolean; up_to_seq: number }>(
        `/api/v1/groups/${groupId}/delivered/`,
        {
          method: 'POST',
          body: upToSeq !== undefined ? { up_to_seq: upToSeq } : {},
          signal,
        },
      ),
    ackGroupRead: (groupId: string, upToSeq?: number, signal?: AbortSignal) =>
      executeRequest<{ changed: boolean; up_to_seq: number; unread_count: number }>(
        `/api/v1/groups/${groupId}/read/`,
        {
          method: 'POST',
          body: upToSeq !== undefined ? { up_to_seq: upToSeq } : {},
          signal,
        },
      ),
    editGroupMessage: (
      messageId: string,
      content: string,
      signalOrE2ee?:
        | AbortSignal
        | {
            encryption_version?: number
            mls_epoch?: number
            sender_device_id?: string
            ciphertext_b64?: string
            signal?: AbortSignal
          },
    ) => {
      const isSignal =
        signalOrE2ee instanceof AbortSignal ||
        (typeof signalOrE2ee === 'object' && signalOrE2ee !== null && 'aborted' in signalOrE2ee)
      const signal = isSignal
        ? (signalOrE2ee as AbortSignal)
        : (signalOrE2ee as { signal?: AbortSignal } | undefined)?.signal
      const e2eeOpts =
        !isSignal && signalOrE2ee && typeof signalOrE2ee === 'object'
          ? (signalOrE2ee as {
              encryption_version?: number
              mls_epoch?: number
              sender_device_id?: string
              ciphertext_b64?: string
            })
          : undefined
      const body = e2eeOpts
        ? {
            content,
            encryption_version: e2eeOpts.encryption_version,
            mls_epoch: e2eeOpts.mls_epoch,
            sender_device_id: e2eeOpts.sender_device_id,
            ciphertext_b64: e2eeOpts.ciphertext_b64,
          }
        : { content }
      return executeRequest<GroupMessageDto>(`/api/v1/groups/messages/${messageId}/`, {
        method: 'PATCH',
        body,
        signal,
      })
    },
    deleteGroupMessage: (
      messageId: string,
      scope: 'me' | 'everyone',
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        id: string
        group_id: string
        conversation_id: string
        scope: 'me' | 'everyone'
        is_deleted: boolean
        deleted_at: string | null
      }>(`/api/v1/groups/messages/${messageId}/delete/`, {
        method: 'POST',
        body: { scope },
        signal,
      }),
    toggleGroupMessageReaction: (
      messageId: string,
      emoji: string | null,
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        message_id: string
        action: 'added' | 'updated' | 'removed'
        emoji: string | null
        reactions: MessageReactionAggregateDto[]
      }>(`/api/v1/groups/messages/${messageId}/reactions/`, {
        method: emoji === null ? 'DELETE' : 'POST',
        body: emoji === null ? undefined : { emoji },
        signal,
      }),

    // Phase 07: Private Media Sharing & Group Photo Endpoints
    createMediaUploadSession: (
      payload: {
        target_type: MediaTargetType
        target_id: string
        media_category: MediaCategory
        filename: string
        declared_mime_type: string
        size_bytes: number
        client_upload_id?: string
        duration_ms?: number | null
        encryption_scheme?: 'server_managed_storage' | 'client_e2ee_aes_gcm'
        ciphertext_sha256?: string
        has_encrypted_thumbnail?: boolean
        thumbnail_size_bytes?: number
        exif_stripped?: boolean
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<MediaUploadSessionResponseDto>('/api/v1/media/upload-sessions/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    completeMediaUploadSession: (attachmentId: string, signal?: AbortSignal) =>
      executeRequest<MediaAttachmentDto>(
        `/api/v1/media/upload-sessions/${attachmentId}/complete/`,
        { method: 'POST', signal },
      ),
    cancelMediaUploadSession: (attachmentId: string, signal?: AbortSignal) =>
      executeRequest<{ deleted: boolean; id: string }>(
        `/api/v1/media/upload-sessions/${attachmentId}/`,
        { method: 'DELETE', signal },
      ),
    getMediaDownloadUrl: (
      attachmentId: string,
      opts?: { variant?: 'original' | 'thumbnail'; download?: boolean },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (opts?.variant) search.set('variant', opts.variant)
      if (opts?.download) search.set('download', '1')
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<MediaDownloadResponseDto>(
        `/api/v1/media/${attachmentId}/download/${suffix}`,
        { method: 'GET', signal },
      )
    },
    getGroupPhotoUrl: (
      groupId: string,
      variant: 'original' | 'thumbnail' = 'thumbnail',
      signal?: AbortSignal,
    ) =>
      executeRequest<MediaDownloadResponseDto>(
        `/api/v1/groups/${groupId}/photo/?variant=${variant}`,
        { method: 'GET', signal },
      ),
    removeGroupPhoto: (groupId: string, signal?: AbortSignal) =>
      executeRequest<{ removed: boolean; group_id: string }>(
        `/api/v1/groups/${groupId}/photo/`,
        { method: 'DELETE', signal },
      ),

    // Phase 08: Individual Audio Calling Endpoints
    initiateAudioCall: (
      payload: {
        conversation_id: string
        client_call_id?: string
        require_sframe_e2ee?: boolean
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<AudioCallWithTokenDto>('/api/v1/calls/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    getActiveAudioCall: (signal?: AbortSignal) =>
      executeRequest<{
        active_call: AudioCallDto | null
        active_group_calls?: AudioCallDto[]
      }>('/api/v1/calls/active/', {
        method: 'GET',
        signal,
      }),
    getCallHistory: (
      params?: { missed?: boolean; before?: string; limit?: number },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (params?.missed) search.set('missed', '1')
      if (params?.before) search.set('before', params.before)
      if (params?.limit !== undefined) search.set('limit', String(params.limit))
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<CallHistoryResponseDto>(`/api/v1/calls/history/${suffix}`, {
        method: 'GET',
        signal,
      })
    },
    getCallDetail: (callId: string, signal?: AbortSignal) =>
      executeRequest<AudioCallDto>(`/api/v1/calls/${callId}/`, {
        method: 'GET',
        signal,
      }),
    acceptAudioCall: (callId: string, signal?: AbortSignal) =>
      executeRequest<AudioCallWithTokenDto>(`/api/v1/calls/${callId}/accept/`, {
        method: 'POST',
        signal,
      }),
    rejectAudioCall: (callId: string, signal?: AbortSignal) =>
      executeRequest<{ call: AudioCallDto }>(`/api/v1/calls/${callId}/reject/`, {
        method: 'POST',
        signal,
      }),
    cancelAudioCall: (callId: string, signal?: AbortSignal) =>
      executeRequest<{ call: AudioCallDto }>(`/api/v1/calls/${callId}/cancel/`, {
        method: 'POST',
        signal,
      }),
    endAudioCall: (callId: string, reason = 'hangup', signal?: AbortSignal) =>
      executeRequest<{ call: AudioCallDto }>(`/api/v1/calls/${callId}/end/`, {
        method: 'POST',
        body: { reason },
        signal,
      }),
    getAudioCallToken: (callId: string, signal?: AbortSignal) =>
      executeRequest<AudioCallWithTokenDto>(`/api/v1/calls/${callId}/token/`, {
        method: 'POST',
        signal,
      }),
    updateAudioCallConnection: (
      callId: string,
      connected: boolean,
      signal?: AbortSignal,
    ) =>
      executeRequest<{ call: AudioCallDto }>(`/api/v1/calls/${callId}/connection/`, {
        method: 'POST',
        body: { connected },
        signal,
      }),

    // Phase 09: Group Audio Calling Endpoints
    initiateGroupAudioCall: (
      groupId: string,
      payload?: { client_call_id?: string; require_sframe_e2ee?: boolean },
      signal?: AbortSignal,
    ) =>
      executeRequest<AudioCallWithTokenDto>(`/api/v1/groups/${groupId}/calls/`, {
        method: 'POST',
        body: payload ?? {},
        signal,
      }),
    getActiveGroupAudioCall: (groupId: string, signal?: AbortSignal) =>
      executeRequest<{ active_call: AudioCallDto | null }>(
        `/api/v1/groups/${groupId}/calls/active/`,
        { method: 'GET', signal },
      ),
    getGroupCallHistory: (
      groupId: string,
      params?: { before?: string; limit?: number },
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams()
      if (params?.before) search.set('before', params.before)
      if (params?.limit !== undefined) search.set('limit', String(params.limit))
      const suffix = search.toString() ? `?${search.toString()}` : ''
      return executeRequest<CallHistoryResponseDto>(
        `/api/v1/groups/${groupId}/calls/history/${suffix}`,
        { method: 'GET', signal },
      )
    },
    joinGroupAudioCall: (groupId: string, callId: string, signal?: AbortSignal) =>
      executeRequest<AudioCallWithTokenDto>(
        `/api/v1/groups/${groupId}/calls/${callId}/join/`,
        { method: 'POST', signal },
      ),
    declineGroupAudioCall: (groupId: string, callId: string, signal?: AbortSignal) =>
      executeRequest<{ call: AudioCallDto }>(
        `/api/v1/groups/${groupId}/calls/${callId}/decline/`,
        { method: 'POST', signal },
      ),
    leaveGroupAudioCall: (groupId: string, callId: string, signal?: AbortSignal) =>
      executeRequest<{ call: AudioCallDto }>(
        `/api/v1/groups/${groupId}/calls/${callId}/leave/`,
        { method: 'POST', signal },
      ),
    endGroupAudioCall: (
      groupId: string,
      callId: string,
      reason = 'hangup',
      signal?: AbortSignal,
    ) =>
      executeRequest<{ call: AudioCallDto }>(
        `/api/v1/groups/${groupId}/calls/${callId}/end/`,
        { method: 'POST', body: { reason }, signal },
      ),
    getGroupAudioCallToken: (groupId: string, callId: string, signal?: AbortSignal) =>
      executeRequest<AudioCallWithTokenDto>(
        `/api/v1/groups/${groupId}/calls/${callId}/token/`,
        { method: 'POST', signal },
      ),
    updateGroupAudioCallConnection: (
      groupId: string,
      callId: string,
      connected: boolean,
      signal?: AbortSignal,
    ) =>
      executeRequest<{ call: AudioCallDto }>(
        `/api/v1/groups/${groupId}/calls/${callId}/connection/`,
        { method: 'POST', body: { connected }, signal },
      ),

    // Phase 10: End-to-End Encryption & Multi-Device Key Management Endpoints
    registerE2eeDevice: (
      payload: {
        device_id?: string | null
        device_label?: string
        platform?: 'web' | 'ios' | 'android'
        ciphersuite?: string
        identity_public_key_b64: string
        signing_public_key_b64: string
        proof_signature_b64: string
        key_packages: string[]
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        device_id: string
        device_label: string
        platform: string
        ciphersuite: string
        trust_state: 'active' | 'pending_approval' | 'revoked'
        key_version: number
        identity_fingerprint_sha256: string
        available_key_packages: number
        needs_approval_from_existing_device: boolean
      }>('/api/v1/e2ee/devices/register/', {
        method: 'POST',
        body: payload,
        signal,
      }),
    uploadE2eeKeyPackages: (
      payload: { device_id: string; key_packages: string[] },
      signal?: AbortSignal,
    ) =>
      executeRequest<{ device_id: string; added_count: number; available_key_packages: number }>(
        '/api/v1/e2ee/devices/key-packages/',
        { method: 'POST', body: payload, signal },
      ),
    approveE2eeDevice: (
      deviceId: string,
      payload: {
        approving_device_id?: string
        endorsement_signature_b64?: string
        provision_envelope?: {
          ephemeral_public_key_b64: string
          nonce_b64?: string
          ciphertext_b64: string
          signature_b64?: string
        }
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        device_id: string
        trust_state: string
        approved_by_device_id: string
      }>(`/api/v1/e2ee/devices/${deviceId}/approve/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    consumeE2eeProvisionEnvelope: (deviceId: string, signal?: AbortSignal) =>
      executeRequest<{
        provision: {
          id: string
          approving_device_id: string
          target_device_id: string
          ephemeral_public_key_b64: string
          nonce_b64: string
          ciphertext_b64: string
          signature_b64?: string
          created_at: string
        } | null
      }>(`/api/v1/e2ee/devices/${deviceId}/provision/`, {
        method: 'GET',
        signal,
        deviceId,
      }),
    revokeE2eeDevice: (deviceId: string, signal?: AbortSignal) =>
      executeRequest<{ device_id: string; revoked: boolean; revoked_at: string }>(
        `/api/v1/e2ee/devices/${deviceId}/revoke/`,
        { method: 'POST', body: {}, signal },
      ),
    getConversationE2eeStatus: (conversationId: string, signal?: AbortSignal) =>
      executeRequest<ConversationE2eeStatusDto>(
        `/api/v1/e2ee/conversations/${conversationId}/status/`,
        { method: 'GET', signal },
      ),
    claimConversationE2eeBundles: (
      conversationId: string,
      opts?: { target_device_ids?: string[] } | AbortSignal,
      signal?: AbortSignal,
    ) => {
      const targetDeviceIds =
        opts && typeof opts === 'object' && !('aborted' in opts)
          ? opts.target_device_ids
          : undefined
      const effectiveSignal =
        opts && typeof opts === 'object' && 'aborted' in opts ? (opts as AbortSignal) : signal
      return executeRequest<ConversationE2eeStatusDto>(
        `/api/v1/e2ee/conversations/${conversationId}/bundles/claim/`,
        {
          method: 'POST',
          body: targetDeviceIds?.length ? { target_device_ids: targetDeviceIds } : {},
          signal: effectiveSignal,
        },
      )
    },
    verifyConversationPeer: (
      conversationId: string,
      payload: { expected_fingerprint?: string; expected_safety_number_60?: string },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        conversation_id: string
        verification_state: 'verified'
        pinned_identity_fingerprint_sha256: string
        verified_at: string
      }>(`/api/v1/e2ee/conversations/${conversationId}/verify/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    getGroupE2eeStatus: (groupId: string, signal?: AbortSignal) =>
      executeRequest<GroupE2eeStatusDto>(`/api/v1/e2ee/groups/${groupId}/status/`, {
        method: 'GET',
        signal,
      }),
    claimGroupE2eeBundles: (
      groupId: string,
      opts?: { target_device_ids?: string[] } | AbortSignal,
      signal?: AbortSignal,
    ) => {
      const targetDeviceIds =
        opts && typeof opts === 'object' && !('aborted' in opts)
          ? opts.target_device_ids
          : undefined
      const effectiveSignal =
        opts && typeof opts === 'object' && 'aborted' in opts ? (opts as AbortSignal) : signal
      return executeRequest<GroupE2eeStatusDto>(`/api/v1/e2ee/groups/${groupId}/bundles/claim/`, {
        method: 'POST',
        body: targetDeviceIds?.length ? { target_device_ids: targetDeviceIds } : {},
        signal: effectiveSignal,
      })
    },
    commitMlsEpoch: (
      payload: {
        sender_device_id?: string
        target_type: 'direct_conversation' | 'group'
        target_id: string
        expected_epoch: number
        commit_kind: 'init' | 'add' | 'remove' | 'update' | 'commit' | 'rebootstrap'
        commit_b64: string
        ratchet_tree_b64?: string
        welcomes?: Array<{ recipient_device_id: string; welcome_b64: string }>
        consumed_key_package_hashes?: string[]
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<{ commit: E2eeMlsCommitDto; welcomes_count: number }>(
        '/api/v1/e2ee/commits/',
        { method: 'POST', body: payload, signal },
      ),
    listMlsCommits: (
      targetType: 'direct_conversation' | 'group',
      targetId: string,
      afterEpoch = 0,
      signal?: AbortSignal,
    ) => {
      const search = new URLSearchParams({
        target_type: targetType,
        target_id: targetId,
        after_epoch: String(afterEpoch),
      })
      return executeRequest<{
        target_type: string
        target_id: string
        current_mls_epoch: number
        mls_rekey_required: boolean
        commits: E2eeMlsCommitDto[]
      }>(`/api/v1/e2ee/commits/?${search.toString()}`, { method: 'GET', signal })
    },
    listPendingE2eeWelcomes: (deviceId: string, signal?: AbortSignal) =>
      executeRequest<{ welcomes: E2eeMlsWelcomeDto[] }>('/api/v1/e2ee/welcomes/pending/', {
        method: 'GET',
        signal,
        deviceId,
      }),
    ackE2eeWelcome: (welcomeId: string, deviceId: string, signal?: AbortSignal) =>
      executeRequest<{ id: string; acknowledged_at: string }>(
        `/api/v1/e2ee/welcomes/${welcomeId}/ack/`,
        { method: 'POST', body: {}, signal, deviceId },
      ),
    getEncryptedKeyBackup: (signal?: AbortSignal) =>
      executeRequest<{ backup: E2eeBackupDto | null }>('/api/v1/e2ee/backup/', {
        method: 'GET',
        signal,
      }),
    putEncryptedKeyBackup: (
      payload: {
        kdf_salt_b64: string
        kdf_iterations: number
        nonce_b64: string
        ciphertext_b64: string
        backup_version?: number
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        wrapping_alg: string
        kdf_iterations: number
        backup_version: number
        updated_at: string
      }>('/api/v1/e2ee/backup/', { method: 'PUT', body: payload, signal }),
    deleteEncryptedKeyBackup: (signal?: AbortSignal) =>
      executeRequest<{ deleted: boolean }>('/api/v1/e2ee/backup/', { method: 'DELETE', signal }),
    publishCallE2eeKeys: (
      callId: string,
      payload: {
        sender_device_id?: string
        key_epoch: number
        expected_sframe_key_epoch?: number
        mls_epoch: number
        envelopes: Array<{ recipient_device_id: string; ciphertext_b64: string }>
      },
      signal?: AbortSignal,
    ) =>
      executeRequest<{
        call_id: string
        encryption_mode: string
        sframe_key_epoch: number
        delivered_count: number
      }>(`/api/v1/calls/${callId}/e2ee-keys/`, {
        method: 'POST',
        body: payload,
        signal,
      }),
    getCallE2eeKeys: (callId: string, deviceId: string, signal?: AbortSignal) =>
      executeRequest<{
        call_id: string
        encryption_mode: string
        sframe_required?: boolean
        sframe_key_epoch: number
        envelopes: CallE2eeKeyEnvelopeDto[]
      }>(`/api/v1/calls/${callId}/e2ee-keys/`, {
        method: 'GET',
        signal,
        deviceId,
      }),
  }
}

async function safeReadErrorPayload(response: Response): Promise<{
  message: string
  payload?: Record<string, unknown>
}> {
  try {
    const json = (await response.json()) as Record<string, unknown> & {
      detail?: string
      error?: { message?: string; details?: Record<string, string[] | string> }
    }
    if (json?.error?.message) {
      return { message: json.error.message, payload: json }
    }
    if (typeof json?.detail === 'string' && json.detail.trim()) {
      return { message: json.detail.trim(), payload: json }
    }
    return { message: 'Request could not be completed.', payload: json }
  } catch {
    // Non-JSON upstream error payload
  }
  if (response.status >= 500) {
    return { message: 'Backend service is temporarily unavailable.' }
  }
  return { message: 'Request could not be completed.' }
}

export const backendApi = createBackendApiClient()
