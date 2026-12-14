import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import axe from 'axe-core'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ToastViewport } from '../components/ui'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import {
  backendApi,
  type AudioCallDto,
  type ConversationE2eeStatusDto,
  type DirectConversationDto,
  type DirectMessageDto,
  type GroupConversationDto,
  type GroupE2eeStatusDto,
} from '../lib/apiClient'
import AccountSettingsPage from '../modules/auth/pages/AccountSettingsPage'
import { CallProvider } from '../modules/calls/CallContext'
import { CallContext, type CallContextValue } from '../modules/calls/callContextDef'
import { CallOverlay } from '../modules/calls/CallOverlay'
import type { LiveKitAudioAdapter } from '../modules/calls/livekitAudioAdapter'
import ChatsWorkspacePage from '../modules/chats/ChatsWorkspacePage'
import { WebSocketLike } from '../modules/chats/wsClient'
import { EncryptionStatusBadge } from '../modules/e2ee/components/EncryptionStatusBadge'
import { SecurityDetailsDrawer } from '../modules/e2ee/components/SecurityDetailsDrawer'
import { E2eeContext, type E2eeContextValue } from '../modules/e2ee/e2eeContextDef'
import { MLS_CIPHERSUITE } from '../modules/e2ee/mlsEngine'
import GroupsPage from '../modules/groups/GroupsPage'
import PrivacyPage from '../modules/privacy/PrivacyPage'
import { createMockSession, createMockSupabaseAuth } from './mockAuthClient'

class NoopWebSocket implements WebSocketLike {
  readyState = 0
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent<string>) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send(): void {}
  close(): void {
    this.readyState = 3
  }
  triggerOpen(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }
  triggerServerEvent(payload: Record<string, unknown>): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(payload) }))
  }
}

function makeMockE2eeContext(overrides?: Partial<E2eeContextValue>): E2eeContextValue {
  return {
    isReady: true,
    isSupported: true,
    deviceIdentity: {
      authUserId: 'user-self-1',
      deviceId: '11111111-1111-4111-8111-111111111111',
      deviceLabel: 'Primary Browser',
      ciphersuite: MLS_CIPHERSUITE,
      keyVersion: 1,
      trustState: 'active',
      fingerprintSha256: 'a1'.repeat(32),
      keys: {
        ciphersuite: MLS_CIPHERSUITE,
        signingPublicKeyB64: 'c2lnLXB1Yg==',
        signingPrivateKeyB64: 'c2lnLXByaXY=',
        identityPublicKeyB64: 'aWQtcHVi',
        identityPrivateKeyB64: 'aWQtcHJpdg==',
      },
    },
    deviceError: null,
    statusVersion: 1,
    refreshDeviceStatus: vi.fn(async () => {}),
    getConversationStatus: vi.fn(async () => null),
    getGroupStatus: vi.fn(async () => null),
    initializeOrRekeyConversation: vi.fn(async () => null),
    initializeOrRekeyGroup: vi.fn(async () => null),
    encryptConversationPayload: vi.fn(async () => ({
      ciphertext_b64: 'Y2lwaGVy',
      mls_epoch: 1,
      sender_device_id: '11111111-1111-4111-8111-111111111111',
    })),
    encryptGroupPayload: vi.fn(async () => ({
      ciphertext_b64: 'Z3JwLWNpcGhlcg==',
      mls_epoch: 1,
      sender_device_id: '11111111-1111-4111-8111-111111111111',
    })),
    cacheSentPlaintext: vi.fn(async () => {}),
    decryptDirectMessage: vi.fn(async () => ({
      plaintext: 'Decrypted DM',
    })),
    decryptGroupMessage: vi.fn(async () => ({
      plaintext: 'Decrypted Group',
    })),
    verifyConversationPeer: vi.fn(async () => {}),
    verifyGroupMemberLocally: vi.fn(async () => {}),
    rebootstrapSession: vi.fn(async () => {}),
    approvePendingDevice: vi.fn(async () => {}),
    revokeDevice: vi.fn(async () => {}),
    uploadEncryptedBackup: vi.fn(async () => {}),
    restoreEncryptedBackup: vi.fn(async () => true),
    deleteEncryptedBackup: vi.fn(async () => {}),
    distributeCallSframeKey: vi.fn(async () => 1),
    fetchAndUnwrapCallSframeKey: vi.fn(async () => null),
    unwrapIncomingCallKeyEvent: vi.fn(async () => null),
    handleWsE2eeEvent: vi.fn(async () => {}),
    ...overrides,
  }
}

function wrapProviders(
  ui: React.ReactElement,
  e2eeVal: E2eeContextValue,
  initialEntries: string[] = ['/'],
) {
  const { client } = createMockSupabaseAuth(createMockSession())
  return render(
    <ThemeProvider>
      <ToastProvider>
        <AuthProvider
          authClient={client}
          initialConfigStatus={{ isConfigured: true, errorMessage: null }}
        >
          <E2eeContext.Provider value={e2eeVal}>
            <MemoryRouter initialEntries={initialEntries}>
              {ui}
              <ToastViewport />
            </MemoryRouter>
          </E2eeContext.Provider>
        </AuthProvider>
      </ToastProvider>
    </ThemeProvider>,
  )
}

describe('Phase 10 E2EE UI, Security Boundaries & Call SFrame Integration', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders EncryptionStatusBadge states and SecurityDetailsDrawer safety number verification without axe violations', async () => {
    const onVerify = vi.fn(async () => {})
    const onRekey = vi.fn(async () => {})
    const digits60 = '1234567890'.repeat(6)
    const convStatus: ConversationE2eeStatusDto = {
      conversation_id: 'conv-1',
      e2ee_enabled: true,
      current_mls_epoch: 3,
      mls_rekey_required: false,
      encryption_status: 'identity_changed',
      verification: {
        peer_verified: false,
        verification_state: 'identity_changed',
        identity_changed: true,
        safety_number_60: digits60,
        qr_payload: 'pmp-verify:v1:abc:def',
        account_fingerprint_sha256: 'b1'.repeat(32),
        self_account_fingerprint_sha256: 'a1'.repeat(32),
        verified_at: null,
      },
      devices: [
        {
          device_id: 'dev-1',
          owner_role: 'self',
          display_name: 'Primary Browser',
          is_self_device: true,
          platform: 'web',
          ciphersuite: MLS_CIPHERSUITE,
          signing_public_key_b64: 'pk1',
          identity_public_key_b64: 'ik1',
          identity_fingerprint_sha256: 'a1'.repeat(32),
          key_version: 1,
        },
        {
          device_id: 'dev-2',
          owner_role: 'peer',
          display_name: 'Aarav Tablet',
          is_self_device: false,
          platform: 'ios',
          ciphersuite: MLS_CIPHERSUITE,
          signing_public_key_b64: 'pk2',
          identity_public_key_b64: 'ik2',
          identity_fingerprint_sha256: 'b1'.repeat(32),
          key_version: 2,
        },
      ],
    }

    const { container } = render(
      <ThemeProvider>
        <div>
          <EncryptionStatusBadge status="identity_changed" onClick={() => {}} />
          <SecurityDetailsDrawer
            isOpen={true}
            onClose={() => {}}
            targetType="direct_conversation"
            targetName="Aarav Sharma"
            conversationStatus={convStatus}
            onVerifySafetyNumber={onVerify}
            onInitializeOrRekey={onRekey}
          />
        </div>
      </ThemeProvider>,
    )

    expect(screen.getByText('Key Changed')).toBeInTheDocument()
    expect(screen.getByText('Security keys changed')).toBeInTheDocument()
    expect(screen.getByLabelText('60-digit safety number')).toHaveTextContent('12345')
    expect(screen.getByText(/Aarav Tablet/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Mark Safety Number Verified/i }))
    await waitFor(() => expect(onVerify).toHaveBeenCalledWith(digits60))

    fireEvent.click(
      screen.getByRole('button', { name: /Rotate Session Keys/i }),
    )
    await waitFor(() => expect(onRekey).toHaveBeenCalledTimes(1))

    const results = await axe.run(container)
    expect(results.violations).toEqual([])
  })

  it('manages E2EE device approval, revocation, and zero-knowledge key backup in AccountSettingsPage', async () => {
    const e2eeMock = makeMockE2eeContext()
    vi.spyOn(backendApi, 'isConfigured', 'get').mockReturnValue(true)
    vi.spyOn(backendApi, 'getAccountStatus').mockResolvedValue({
      account_status: 'active',
      profile_initialized: true,
      privacy_configured: true,
      updated_at: '2026-01-01T00:00:00Z',
    })
    vi.spyOn(backendApi, 'getDevices').mockResolvedValue({
      results: [
        {
          id: '11111111-1111-4111-8111-111111111111',
          device_label: 'Primary Browser',
          platform: 'web',
          is_current: true,
          last_active_at: '2026-01-01T00:00:00Z',
          created_at: '2026-01-01T00:00:00Z',
          revoked_at: null,
          e2ee_trust_state: 'active',
          e2ee_fingerprint: 'a1'.repeat(32),
        },
        {
          id: '22222222-2222-4222-8222-222222222222',
          device_label: 'Secondary Desktop',
          platform: 'web',
          is_current: false,
          last_active_at: '2026-01-01T00:00:00Z',
          created_at: '2026-01-01T00:00:00Z',
          revoked_at: null,
          e2ee_trust_state: 'pending_approval',
          e2ee_fingerprint: 'c3'.repeat(32),
        },
      ],
      count: 2,
      next: null,
      previous: null,
    })
    vi.spyOn(backendApi, 'getSessions').mockResolvedValue({
      results: [],
      count: 0,
      next: null,
      previous: null,
    })

    wrapProviders(<AccountSettingsPage />, e2eeMock, ['/account'])

    await waitFor(() => {
      expect(screen.getByText('Pending Approval')).toBeInTheDocument()
    })
    expect(screen.getByText('Trusted E2EE')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() =>
      expect(e2eeMock.approvePendingDevice).toHaveBeenCalledWith(
        '22222222-2222-4222-8222-222222222222',
      ),
    )

    const revokeButtons = screen.getAllByRole('button', { name: 'Revoke' })
    fireEvent.click(revokeButtons[1]!)
    await waitFor(() =>
      expect(e2eeMock.revokeDevice).toHaveBeenCalledWith('22222222-2222-4222-8222-222222222222'),
    )

    const passInput = screen.getByLabelText('Backup passphrase')
    fireEvent.change(passInput, { target: { value: 'super-strong-backup-pass' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Encrypted Backup' }))
    await waitFor(() =>
      expect(e2eeMock.uploadEncryptedBackup).toHaveBeenCalledWith('super-strong-backup-pass'),
    )
  })

  it('displays active browser E2EE fingerprint on PrivacyPage Verification & Encryption tab cleanly', async () => {
    const e2eeMock = makeMockE2eeContext()
    wrapProviders(<PrivacyPage />, e2eeMock, ['/privacy'])

    fireEvent.click(screen.getByRole('tab', { name: 'Verification & Encryption' }))
    await waitFor(() => {
      expect(screen.getByText('Device E2EE Active')).toBeInTheDocument()
    })
    expect(screen.getByText('a1'.repeat(32))).toBeInTheDocument()
    expect(screen.queryByText(/Phase 10/i)).not.toBeInTheDocument()
  })

  it('blocks E2EE downgrade on ChatsWorkspacePage, decrypts messages, and computes local reply excerpts without server plaintext', async () => {
    const conv: DirectConversationDto = {
      id: 'conv-e2ee-1',
      peer_display_name: 'Meera Patel',
      self_participant_id: 'part-self',
      peer_participant_id: 'part-peer',
      status: 'active',
      e2ee_enabled: true,
      current_mls_epoch: 1,
      mls_rekey_required: false,
      is_pinned: false,
      pinned_at: null,
      is_archived: false,
      archived_at: null,
      muted_until: null,
      last_seq: 2,
      last_delivered_seq: 2,
      last_read_seq: 2,
      unread_count: 0,
      last_message_at: '2026-01-01T10:02:00Z',
      last_message: null,
      created_at: '2026-01-01T10:00:00Z',
      updated_at: '2026-01-01T10:02:00Z',
    }
    const msg1: DirectMessageDto = {
      id: 'm-1',
      conversation_id: 'conv-e2ee-1',
      seq_num: 1,
      client_message_id: 'cid-1',
      sender_participant_id: 'part-peer',
      sender_display_name: 'Meera Patel',
      is_from_self: false,
      message_type: 'text',
      content: '',
      ciphertext_b64: 'ZW5jLTE=',
      is_encrypted: true,
      encryption_version: 1,
      mls_epoch: 1,
      sender_device_id: '22222222-2222-4222-8222-222222222222',
      is_forwarded: false,
      is_edited: false,
      edited_at: null,
      is_deleted: false,
      deleted_at: null,
      reply_to: null,
      reactions: [],
      status: 'delivered',
      delivered_at: null,
      seen_at: null,
      created_at: '2026-01-01T10:01:00Z',
      updated_at: '2026-01-01T10:01:00Z',
    }
    const msg2: DirectMessageDto = {
      ...msg1,
      id: 'm-2',
      seq_num: 2,
      client_message_id: 'cid-2',
      ciphertext_b64: 'ZW5jLTI=',
      reply_to: {
        id: 'm-1',
        seq_num: 1,
        sender_participant_id: 'part-peer',
        sender_display_name: 'Meera Patel',
        is_deleted: false,
        excerpt: '', // scrubbed on backend! UI must hydrate locally
      },
      created_at: '2026-01-01T10:02:00Z',
      updated_at: '2026-01-01T10:02:00Z',
    }

    const fakeApi = {
      ...backendApi,
      isConfigured: true,
      getConversations: vi.fn(async () => ({ results: [conv], count: 1 })),
      getConversationMessages: vi.fn(async () => ({
        conversation_id: conv.id,
        messages: [msg1, msg2],
        has_more: false,
        last_seq: 2,
      })),
      sendMessageRest: vi.fn(),
      ackConversationRead: vi.fn(async () => ({
        changed: true,
        up_to_seq: 2,
        unread_count: 0,
      })),
      getWsTicket: vi.fn(async () => ({ ticket: 't', expires_in: 30, ws_url: '' })),
    } as unknown as typeof backendApi

    const decryptMock = vi.fn(async (m: DirectMessageDto) => ({
      plaintext: m.id === 'm-1' ? 'First secret line' : 'Encrypted follow-up reply',
    }))

    // 1. Test anti-downgrade guard when device is pending_approval
    const pendingE2ee = makeMockE2eeContext({
      deviceIdentity: {
        ...makeMockE2eeContext().deviceIdentity!,
        trustState: 'pending_approval',
      },
      decryptDirectMessage: decryptMock,
    })

    const { unmount } = wrapProviders(
      <ChatsWorkspacePage
        api={fakeApi}
        wsBaseUrl="https://api.example.test"
        createWebSocket={() => new NoopWebSocket()}
      />,
      pendingE2ee,
      ['/chats'],
    )

    fireEvent.click(await screen.findByText('Meera Patel'))
    await waitFor(() => {
      expect(screen.getAllByText('First secret line').length).toBeGreaterThanOrEqual(1)
    })
    // Reply quote hydrated locally even though server excerpt was ""
    expect(screen.getAllByText('First secret line').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText('Encrypted follow-up reply')).toBeInTheDocument()

    const box = screen.getByLabelText('Message text')
    fireEvent.change(box, { target: { value: 'Attempt plaintext downgrade' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => {
      expect(screen.getByText('Encryption setup required')).toBeInTheDocument()
    })
    expect(fakeApi.sendMessageRest).not.toHaveBeenCalled()
    unmount()
  })

  it('preserves strict group roster privacy and renders rekey notice cleanly in GroupsPage', async () => {
    const grp: GroupConversationDto = {
      id: 'grp-1',
      name: 'Crypto Working Group',
      description: 'Private test group',
      self_participant_id: 'gp-self',
      my_role: 'member',
      member_count: 2,
      max_members: 100,
      who_can_add_members: 'admins',
      who_can_edit_info: 'admins',
      join_approval_required: false,
      invite_links_enabled: false,
      has_photo: false,
      photo_updated_at: null,
      photo_upload_supported: true,
      e2ee_enabled: true,
      current_key_epoch: 2,
      current_mls_epoch: 2,
      mls_rekey_required: true,
      is_pinned: false,
      pinned_at: null,
      is_archived: false,
      archived_at: null,
      muted_until: null,
      last_seq: 0,
      last_delivered_seq: 0,
      last_read_seq: 0,
      unread_count: 0,
      last_message_at: null,
      last_message: null,
      created_at: '2026-01-01T10:00:00Z',
      updated_at: '2026-01-01T10:00:00Z',
    }
    const grpStatus: GroupE2eeStatusDto = {
      group_id: 'grp-1',
      e2ee_enabled: true,
      current_key_epoch: 2,
      current_mls_epoch: 2,
      mls_rekey_required: true,
      encryption_status: 'rekey_required',
      identity_changed_members: [],
      devices: [],
    }
    const fakeApi = {
      ...backendApi,
      isConfigured: true,
      listGroups: vi.fn(async () => ({ results: [grp], count: 1 })),
      listPendingGroupInvitations: vi.fn(async () => ({ results: [] })),
      getGroupMessages: vi.fn(async () => ({
        group_id: 'grp-1',
        messages: [],
        has_more: false,
        last_seq: 0,
      })),
      getOrdinaryGroupMembers: vi.fn(async () => ({
        group_id: 'grp-1',
        members: [{ display_name: 'Aarav Sharma' }, { display_name: 'Meera Patel' }],
      })),
      getGroupDetail: vi.fn(async () => grp),
      getWsTicket: vi.fn(async () => ({ ticket: 't', expires_in: 30, ws_url: '' })),
    } as unknown as typeof backendApi

    const rekeySpy = vi.fn(async () => ({ ...grpStatus, mls_rekey_required: false }))
    const e2eeMock = makeMockE2eeContext({
      getGroupStatus: vi.fn(async () => grpStatus),
      initializeOrRekeyGroup: rekeySpy,
    })

    wrapProviders(
      <GroupsPage
        api={fakeApi}
        wsBaseUrl="https://api.example.test"
        createWebSocket={() => new NoopWebSocket()}
      />,
      e2eeMock,
      ['/groups'],
    )

    fireEvent.click(await screen.findByText('Crypto Working Group'))
    await waitFor(() => {
      expect(screen.getByText('Rekey Required')).toBeInTheDocument()
    })
    expect(screen.queryByText(/arrives later/i)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Sync group keys' }))
    await waitFor(() => expect(rekeySpy).toHaveBeenCalledWith('grp-1'))

    fireEvent.click(screen.getByRole('button', { name: 'Members' }))
    expect(await screen.findByText('Aarav Sharma')).toBeInTheDocument()
    expect(screen.getByText('Meera Patel')).toBeInTheDocument()
  })

  it('shows truthful SFrame E2EE vs unsupported browser indicators in CallOverlay and CallProvider', async () => {
    // 1. Unsupported browser never claims SFrame E2EE
    const unsupportedAdapter: LiveKitAudioAdapter = {
      canSelectAudioOutput: false,
      isSframeSupported: vi.fn(async () => false),
      requestMicrophonePermission: vi.fn(async () => {}),
      connectAudioOnly: vi.fn(async (_u, _t, cbs) => {
        cbs.onConnected()
      }),
      setMuted: vi.fn(async () => false),
      listAudioOutputDevices: vi.fn(async () => []),
      selectAudioOutputDevice: vi.fn(async () => {}),
      unlockAudioPlayback: vi.fn(async () => {}),
      disconnect: vi.fn(async () => {}),
    }

    const activeCall: AudioCallDto = {
      id: 'call-e2ee-test',
      conversation_id: 'conv-1',
      call_scope: 'individual',
      media_mode: 'audio_only',
      encryption_mode: 'dtls_srtp_transport',
      sframe_key_epoch: 0,
      e2ee_enabled: false,
      direction: 'outgoing',
      my_role: 'caller',
      peer_display_name: 'Rohan',
      status: 'accepted',
      my_participant_state: 'joined',
      peer_participant_state: 'joined',
      initiated_at: '2026-01-01T10:00:00Z',
      ringing_at: '2026-01-01T10:00:01Z',
      ring_expires_at: '2026-01-01T10:01:00Z',
      accepted_at: '2026-01-01T10:00:05Z',
      connected_at: '2026-01-01T10:00:06Z',
      ended_at: null,
      duration_seconds: null,
      ended_by_me: false,
      end_reason: '',
      created_at: '2026-01-01T10:00:00Z',
      updated_at: '2026-01-01T10:00:06Z',
    }

    const callApi = {
      ...backendApi,
      isConfigured: true,
      getWsTicket: vi.fn(async () => ({ ticket: 't', expires_in: 30, ws_url: '' })),
      getActiveAudioCall: vi.fn(async () => ({ active_call: activeCall, active_group_calls: [] })),
      getAudioCallToken: vi.fn(async () => ({
        call: activeCall,
        livekit: {
          url: 'wss://lk.example.test',
          token: 'tok',
          expires_in: 90,
          media_mode: 'audio_only' as const,
          audio_only: true as const,
          encryption_mode: 'dtls_srtp_transport',
          e2ee_enabled: false,
        },
      })),
      updateAudioCallConnection: vi.fn(async () => ({ call: { ...activeCall, status: 'active' as const } })),
    } as unknown as typeof backendApi

    const sockets: NoopWebSocket[] = []
    const { container, unmount } = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={createMockSupabaseAuth(createMockSession()).client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeContext.Provider value={makeMockE2eeContext()}>
              <CallProvider
                api={callApi}
                adapter={unsupportedAdapter}
                wsBaseUrl="https://api.example.test"
                createWebSocket={(u) => {
                  void u
                  const ws = new NoopWebSocket()
                  sockets.push(ws)
                  return ws
                }}
              >
                <CallOverlay />
              </CallProvider>
            </E2eeContext.Provider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(sockets.length).toBeGreaterThan(0)
    })
    await act(async () => {
      sockets[0]!.triggerOpen()
      sockets[0]!.triggerServerEvent({ type: 'auth.ready', heartbeat_seconds: 25 })
    })

    await waitFor(() => {
      expect(screen.getByTestId('call-encryption-status')).toHaveTextContent(
        'Transport only (SFrame unsupported)',
      )
    })
    unmount()

    // 2. Active SFrame key verified -> displays SFrame epoch and passes axe
    const sframeMockCallCtx: CallContextValue = {
      activeCall: { ...activeCall, encryption_mode: 'sframe_e2ee_v1', sframe_key_epoch: 2, e2ee_enabled: true },
      incomingWhileBusy: null,
      incomingGroupCalls: [],
      activeGroupCallsByGroupId: {},
      liveParticipants: [],
      uiPhase: 'connected',
      callEncryptionStatus: {
        mode: 'sframe_e2ee_v1',
        sframeKeyEpoch: 2,
        e2eeVerified: true,
        detail: 'E2EE Audio (SFrame epoch 2)',
      },
      isMuted: false,
      connectionQuality: 'excellent',
      audioOutputs: [],
      selectedOutputId: '',
      canSelectAudioOutput: false,
      autoplayBlocked: false,
      elapsedSeconds: 12,
      callError: null,
      hasActiveOrRingingCall: true,
      startAudioCall: async () => {},
      startGroupAudioCall: async () => {},
      joinGroupAudioCall: async () => {},
      declineGroupAudioCall: async () => {},
      leaveGroupAudioCall: async () => {},
      acceptIncomingCall: async () => {},
      rejectIncomingCall: async () => {},
      cancelOutgoingCall: async () => {},
      endCurrentCall: async () => {},
      toggleMute: async () => {},
      selectAudioOutput: async () => {},
      unlockAudio: async () => {},
      dismissCallError: () => {},
      clearFinishedCallBanner: () => {},
    }

    let renderedSframe!: ReturnType<typeof render>
    await act(async () => {
      renderedSframe = render(
        <ThemeProvider>
          <CallContext.Provider value={sframeMockCallCtx}>
            <CallOverlay />
          </CallContext.Provider>
        </ThemeProvider>,
      )
    })
    expect(screen.getByTestId('call-encryption-status')).toHaveTextContent(
      'E2EE Audio (SFrame epoch 2)',
    )
    const overlayAxe = await axe.run(renderedSframe.container)
    expect(overlayAxe.violations).toEqual([])
    void container
  })
})
