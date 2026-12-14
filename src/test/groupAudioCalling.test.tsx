import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
  type AudioCallWithTokenDto,
  type GroupConversationDto,
} from '../lib/apiClient'
import { CallProvider } from '../modules/calls/CallContext'
import { CallOverlay } from '../modules/calls/CallOverlay'
import CallsPage from '../modules/calls/CallsPage'
import type {
  LiveKitAudioAdapter,
  LiveKitAudioCallbacks,
} from '../modules/calls/livekitAudioAdapter'
import GroupsPage from '../modules/groups/GroupsPage'
import type { WebSocketLike } from '../modules/chats/wsClient'
import { createMockSession, createMockSupabaseAuth } from './mockAuthClient'

class FakeGroupCallWs implements WebSocketLike {
  readyState = 0
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent<string>) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  readonly sentFrames: Array<Record<string, unknown>> = []

  send(data: string): void {
    this.sentFrames.push(JSON.parse(data) as Record<string, unknown>)
  }

  close(): void {
    this.readyState = 3
  }

  triggerOpen(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }

  triggerServerEvent(payload: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent<string>)
  }
}

function makeGroupDto(overrides: Partial<GroupConversationDto> = {}): GroupConversationDto {
  const nowIso = '2026-12-13T09:00:00+00:00'
  return {
    id: 'grp-1001',
    name: 'Core Architecture',
    description: 'Privacy architecture discussions',
    who_can_add_members: 'admins',
    who_can_edit_info: 'admins',
    join_approval_required: false,
    invite_links_enabled: true,
    max_members: 50,
    member_count: 3,
    my_role: 'admin',
    self_participant_id: 'gp-self-1',
    last_seq: 0,
    last_read_seq: 0,
    last_delivered_seq: 0,
    unread_count: 0,
    is_pinned: false,
    pinned_at: null,
    is_archived: false,
    archived_at: null,
    muted_until: null,
    last_message_at: null,
    last_message: null,
    photo_upload_supported: true,
    created_at: nowIso,
    updated_at: nowIso,
    ...overrides,
  }
}

function makeGroupCallDto(overrides: Partial<AudioCallDto> = {}): AudioCallDto {
  const nowIso = '2026-12-13T09:10:00+00:00'
  return {
    id: 'gcall-2001',
    conversation_id: 'grp-1001',
    group_id: 'grp-1001',
    group_name: 'Core Architecture',
    call_scope: 'group',
    media_mode: 'audio_only',
    encryption_mode: 'dtls_srtp_transport',
    direction: 'outgoing',
    my_role: 'initiator',
    is_initiator: true,
    can_end_call: true,
    peer_display_name: 'Core Architecture',
    initiator_display_name: 'Alice Admin',
    status: 'ringing',
    my_participant_state: 'joined',
    peer_participant_state: '',
    max_participants: 12,
    active_participant_count: 1,
    participants: [
      { display_name: 'Alice Admin', state: 'joined', is_self: true },
      { display_name: 'Bob Member', state: 'ringing', is_self: false },
      { display_name: 'Charlie Member', state: 'ringing', is_self: false },
    ],
    initiated_at: nowIso,
    ringing_at: nowIso,
    ring_expires_at: '2099-01-01T00:00:00+00:00',
    accepted_at: null,
    connected_at: null,
    ended_at: null,
    duration_seconds: null,
    ended_by_me: false,
    end_reason: '',
    created_at: nowIso,
    updated_at: nowIso,
    ...overrides,
  }
}

function createFakeAudioAdapter(options?: { micError?: string }): {
  adapter: LiveKitAudioAdapter
  callbacks: () => LiveKitAudioCallbacks | null
  requestMicMock: ReturnType<typeof vi.fn>
  connectMock: ReturnType<typeof vi.fn>
  setMutedMock: ReturnType<typeof vi.fn>
  selectOutputMock: ReturnType<typeof vi.fn>
  disconnectMock: ReturnType<typeof vi.fn>
} {
  let activeCallbacks: LiveKitAudioCallbacks | null = null
  const requestMicMock = vi.fn(async () => {
    if (options?.micError) throw new Error(options.micError)
  })
  const connectMock = vi.fn(
    async (_url: string, _token: string, callbacks: LiveKitAudioCallbacks) => {
      activeCallbacks = callbacks
      callbacks.onDevicesChanged([
        { deviceId: 'spk-1', label: 'Headset Earphone' },
        { deviceId: 'spk-2', label: 'Studio Monitor' },
      ])
      callbacks.onMicrophoneStateChanged(false)
      callbacks.onConnected()
    },
  )
  const setMutedMock = vi.fn(async (muted: boolean) => {
    activeCallbacks?.onMicrophoneStateChanged(muted)
    return muted
  })
  const selectOutputMock = vi.fn(async () => {})
  const disconnectMock = vi.fn(async () => {})

  return {
    adapter: {
      canSelectAudioOutput: true,
      requestMicrophonePermission: requestMicMock,
      connectAudioOnly: connectMock,
      setMuted: setMutedMock,
      listAudioOutputDevices: async () => [],
      selectAudioOutputDevice: selectOutputMock,
      unlockAudioPlayback: async () => {},
      disconnect: disconnectMock,
    },
    callbacks: () => activeCallbacks,
    requestMicMock,
    connectMock,
    setMutedMock,
    selectOutputMock,
    disconnectMock,
  }
}

function createApiStub(
  group = makeGroupDto(),
  overrides: Partial<typeof backendApi> = {},
): typeof backendApi {
  return {
    ...backendApi,
    isConfigured: true,
    getWsTicket: vi.fn(async () => ({
      ticket: 'ws-ticket-grp',
      expires_in: 60,
      purpose: 'websocket' as const,
    })),
    listGroups: vi.fn(async () => ({
      count: 1,
      next: null,
      previous: null,
      results: [group],
      has_more: false,
    })),
    listPendingGroupInvitations: vi.fn(async () => ({ results: [] })),
    getOrdinaryGroupMembers: vi.fn(async () => ({
      group_id: group.id,
      member_count: 3,
      members: [
        { display_name: 'Alice Admin' },
        { display_name: 'Bob Member' },
        { display_name: 'Charlie Member' },
      ],
    })),
    getGroupDetail: vi.fn(async () => group),
    getGroupMessages: vi.fn(async () => ({
      group_id: group.id,
      conversation_id: group.id,
      last_seq: 0,
      self_last_read_seq: 0,
      has_more: false,
      messages: [],
    })),
    getActiveAudioCall: vi.fn(async () => ({ active_call: null, active_group_calls: [] })),
    getCallHistory: vi.fn(async () => ({ results: [], has_more: false, next_cursor: null })),
    getGroupCallHistory: vi.fn(async () => ({ results: [], has_more: false, next_cursor: null })),
    ...overrides,
  }
}

afterEach(() => {
  vi.restoreAllMocks()
  document.documentElement.classList.remove('dark')
})

describe('Phase 09 — Group Audio Calling & Privacy UI', () => {
  it('enforces explicit mic access, initiates group call, renders display-name roster, mute/output, and leave/end controls', async () => {
    const sockets: FakeGroupCallWs[] = []
    const session = createMockSession({ id: 'alice-uid', phone: '+14155553001' })
    const mockAuth = createMockSupabaseAuth(session)
    const fakeMedia = createFakeAudioAdapter()

    const ringingCall = makeGroupCallDto()
    const activeTwoCall = makeGroupCallDto({
      status: 'active',
      accepted_at: '2026-12-13T09:10:03+00:00',
      connected_at: '2026-12-13T09:10:03+00:00',
      active_participant_count: 2,
      participants: [
        { display_name: 'Alice Admin', state: 'joined', is_self: true },
        { display_name: 'Bob Member', state: 'joined', is_self: false },
        { display_name: 'Charlie Member', state: 'ringing', is_self: false },
      ],
    })

    const initiateGroupMock = vi.fn(
      async (): Promise<AudioCallWithTokenDto> => ({
        call: ringingCall,
        livekit: {
          url: 'wss://lk.example.test',
          token: 'grp-jwt-alice',
          expires_in: 90,
          media_mode: 'audio_only',
          audio_only: true,
          encryption_mode: 'dtls_srtp_transport',
          e2ee_enabled: false,
        },
      }),
    )
    const leaveGroupMock = vi.fn(async () => ({ call: activeTwoCall }))
    const api = createApiStub(makeGroupDto(), {
      initiateGroupAudioCall: initiateGroupMock,
      leaveGroupAudioCall: leaveGroupMock,
      updateGroupAudioCallConnection: vi.fn(async () => ({ call: activeTwoCall })),
    })

    render(
      <MemoryRouter initialEntries={['/groups']}>
        <ThemeProvider>
          <ToastProvider>
            <AuthProvider
              authClient={mockAuth.client}
              initialConfigStatus={{ isConfigured: true, errorMessage: null }}
            >
              <CallProvider
                api={api}
                adapter={fakeMedia.adapter}
                wsBaseUrl="https://api.example.test"
                createWebSocket={() => {
                  const s = new FakeGroupCallWs()
                  sockets.push(s)
                  return s
                }}
              >
                <GroupsPage api={api} wsBaseUrl="https://api.example.test" createWebSocket={() => new FakeGroupCallWs()} />
                <CallOverlay />
                <ToastViewport />
              </CallProvider>
            </AuthProvider>
          </ToastProvider>
        </ThemeProvider>
      </MemoryRouter>,
    )

    const grpBtn = await screen.findByRole('button', { name: /Core Architecture/i })
    fireEvent.click(grpBtn)

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Audio call' })).toBeInTheDocument()
      expect(sockets.length).toBeGreaterThan(0)
    })

    // Passive open NEVER triggers microphone prompt and NEVER renders video/screen share buttons
    expect(fakeMedia.requestMicMock).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: /video|camera|screen/i })).toBeNull()

    await act(async () => {
      for (const s of sockets) {
        s.triggerOpen()
        s.triggerServerEvent({ type: 'auth.ready' })
      }
    })

    fireEvent.click(screen.getByRole('button', { name: 'Audio call' }))

    await waitFor(() => {
      expect(fakeMedia.requestMicMock).toHaveBeenCalledTimes(1)
      expect(initiateGroupMock).toHaveBeenCalledWith('grp-1001', expect.objectContaining({ client_call_id: expect.any(String) }))
      expect(fakeMedia.connectMock).toHaveBeenCalledWith(
        'wss://lk.example.test',
        'grp-jwt-alice',
        expect.any(Object),
      )
    })

    const panel = screen.getByRole('region', { name: 'Audio call panel' })
    expect(within(panel).getByText('Core Architecture')).toBeInTheDocument()
    expect(within(panel).getByText('Group')).toBeInTheDocument()
    expect(within(panel).getByText('Audio-only')).toBeInTheDocument()
    expect(within(panel).getByText('Calling group · 1 in call')).toBeInTheDocument()
    expect(within(panel).getByText('Alice Admin (You)')).toBeInTheDocument()
    expect(within(panel).getByText('Bob Member')).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: 'End all' })).toBeInTheDocument()
    expect(within(panel).getByRole('button', { name: 'Leave' })).toBeInTheDocument()

    // No phone numbers or raw UUIDs leaked anywhere in overlay
    expect(panel.textContent).not.toMatch(/\+1415555/)
    expect(panel.textContent).not.toMatch(/alice-uid/)

    // Peer joins via WebSocket + LiveKit SDK speaking state updates
    act(() => {
      for (const s of sockets) {
        s.triggerServerEvent({
          type: 'group_call.participant_joined',
          group_id: 'grp-1001',
          call: activeTwoCall,
        })
      }
      fakeMedia.callbacks()?.onParticipantsChanged?.([
        { displayName: 'Alice Admin', isMuted: false, isSpeaking: false, isSelf: true },
        { displayName: 'Bob Member', isMuted: false, isSpeaking: true, isSelf: false },
      ])
    })

    await waitFor(() => {
      expect(within(panel).getByText('2 in call · Audio-only')).toBeInTheDocument()
      expect(within(panel).getByText('Speaking')).toBeInTheDocument()
      expect(within(panel).getByText('2 / 12')).toBeInTheDocument()
    })

    // Toggle mute and output selector
    fireEvent.click(within(panel).getByRole('button', { name: 'Mute mic' }))
    await waitFor(() => expect(fakeMedia.setMutedMock).toHaveBeenCalledWith(true))
    await waitFor(() => expect(within(panel).getByRole('button', { name: 'Unmute mic' })).toBeInTheDocument())

    const selectEl = within(panel).getByLabelText('Speaker output device')
    fireEvent.change(selectEl, { target: { value: 'spk-2' } })
    await waitFor(() => expect(fakeMedia.selectOutputMock).toHaveBeenCalledWith('spk-2'))

    // Leave independently
    fireEvent.click(within(panel).getByRole('button', { name: 'Leave' }))
    await waitFor(() => {
      expect(leaveGroupMock).toHaveBeenCalledWith('grp-1001', 'gcall-2001')
      expect(fakeMedia.disconnectMock).toHaveBeenCalled()
    })
  })

  it('handles incoming group banner, multi-device dismissal without mic capture, member removal cutoff, mic error & axe', async () => {
    document.documentElement.classList.add('dark')
    const sockets: FakeGroupCallWs[] = []
    const session = createMockSession({ id: 'bob-uid', phone: '+14155553002' })
    const mockAuth = createMockSupabaseAuth(session)
    const fakeMedia = createFakeAudioAdapter()

    const memberGroup = makeGroupDto({ my_role: 'member' })
    const incomingBannerCall = makeGroupCallDto({
      id: 'gcall-incoming-1',
      direction: 'incoming',
      my_role: 'member',
      is_initiator: false,
      can_end_call: false,
      my_participant_state: 'ringing',
    })
    const joinedCall = makeGroupCallDto({
      id: 'gcall-incoming-2',
      status: 'active',
      direction: 'incoming',
      my_role: 'member',
      is_initiator: false,
      can_end_call: false,
      my_participant_state: 'joined',
      active_participant_count: 2,
    })

    const joinMock = vi.fn(
      async (): Promise<AudioCallWithTokenDto> => ({
        call: joinedCall,
        livekit: {
          url: 'wss://lk.example.test',
          token: 'grp-jwt-bob',
          expires_in: 90,
          media_mode: 'audio_only',
          audio_only: true,
          encryption_mode: 'dtls_srtp_transport',
          e2ee_enabled: false,
        },
      }),
    )
    const api = createApiStub(memberGroup, {
      joinGroupAudioCall: joinMock,
      updateGroupAudioCallConnection: vi.fn(async () => ({ call: joinedCall })),
    })

    const { container } = render(
      <MemoryRouter initialEntries={['/groups']}>
        <ThemeProvider>
          <ToastProvider>
            <AuthProvider
              authClient={mockAuth.client}
              initialConfigStatus={{ isConfigured: true, errorMessage: null }}
            >
              <CallProvider
                api={api}
                adapter={fakeMedia.adapter}
                wsBaseUrl="https://api.example.test"
                createWebSocket={() => {
                  const s = new FakeGroupCallWs()
                  sockets.push(s)
                  return s
                }}
              >
                <GroupsPage api={api} wsBaseUrl="https://api.example.test" createWebSocket={() => new FakeGroupCallWs()} />
                <CallOverlay />
                <ToastViewport />
              </CallProvider>
            </AuthProvider>
          </ToastProvider>
        </ThemeProvider>
      </MemoryRouter>,
    )

    const grpBtn = await screen.findByRole('button', { name: /Core Architecture/i })
    fireEvent.click(grpBtn)

    await waitFor(() => expect(sockets.length).toBeGreaterThan(0))
    act(() => {
      for (const s of sockets) {
        s.triggerOpen()
        s.triggerServerEvent({ type: 'auth.ready' })
      }
      for (const s of sockets) {
        s.triggerServerEvent({
          type: 'group_call.incoming',
          group_id: 'grp-1001',
          call: incomingBannerCall,
        })
      }
    })

    const incomingRegion = await screen.findByRole('region', {
      name: 'Incoming group audio call',
    })
    expect(within(incomingRegion).getByText(/Alice Admin started a group audio call/)).toBeInTheDocument()

    // Multi-device join elsewhere -> token-free group_call.joined dismisses popup without grabbing mic
    act(() => {
      for (const s of sockets) {
        s.triggerServerEvent({
          type: 'group_call.joined',
          group_id: 'grp-1001',
          call: { ...incomingBannerCall, my_participant_state: 'joined', status: 'active' },
        })
      }
    })
    await waitFor(() => {
      expect(screen.queryByRole('region', { name: 'Incoming group audio call' })).toBeNull()
    })
    expect(fakeMedia.requestMicMock).not.toHaveBeenCalled()

    // Second incoming group call -> ordinary member joins explicitly -> no "End all" button visible
    act(() => {
      for (const s of sockets) {
        s.triggerServerEvent({
          type: 'group_call.incoming',
          group_id: 'grp-1001',
          call: { ...incomingBannerCall, id: 'gcall-incoming-2' },
        })
      }
    })
    const incoming2 = await screen.findByRole('region', {
      name: 'Incoming group audio call',
    })
    fireEvent.click(within(incoming2).getByRole('button', { name: 'Join call' }))

    await waitFor(() => {
      expect(joinMock).toHaveBeenCalledWith('grp-1001', 'gcall-incoming-2')
      expect(fakeMedia.connectMock).toHaveBeenCalledTimes(1)
    })

    const panel = screen.getByRole('region', { name: 'Audio call panel' })
    expect(within(panel).getByRole('button', { name: 'Leave' })).toBeInTheDocument()
    expect(within(panel).queryByRole('button', { name: 'End all' })).toBeNull()

    const axeResults = await axe.run(container)
    expect(axeResults.violations).toHaveLength(0)

    // Admin removes member mid-call -> WebKit/LiveKit disconnects & banner cleared safely
    act(() => {
      for (const s of sockets) {
        s.triggerServerEvent({
          type: 'group_call.participant_removed',
          group_id: 'grp-1001',
          self_removed: true,
          reason: 'unavailable',
          call: { ...joinedCall, status: 'ended' },
        })
      }
    })
    await waitFor(() => {
      expect(fakeMedia.disconnectMock).toHaveBeenCalled()
      expect(screen.getByText('Group call is no longer accessible.')).toBeInTheDocument()
    })
  })

  it('shows friendly error on denied mic permission and renders group calls in CallsPage filter tab', async () => {
    const sockets: FakeGroupCallWs[] = []
    const session = createMockSession({ id: 'alice-uid', phone: '+14155553009' })
    const mockAuth = createMockSupabaseAuth(session)
    const fakeMedia = createFakeAudioAdapter({
      micError: 'Microphone permission was denied.',
    })

    const groupHistoryItem = makeGroupCallDto({
      id: 'gcall-hist-1',
      status: 'ended',
      duration_seconds: 125,
      active_participant_count: 3,
      created_at: '2026-12-13T08:00:00+00:00',
    })
    const directHistoryItem: AudioCallDto = {
      ...makeGroupCallDto({ id: 'dcall-hist-1' }),
      call_scope: 'individual',
      group_id: null,
      group_name: null,
      conversation_id: 'conv-1',
      peer_display_name: 'Meera Patel',
      status: 'missed',
      direction: 'incoming',
      my_role: 'callee',
    }
    const initiateGroupMock = vi.fn()
    const api = createApiStub(makeGroupDto(), {
      initiateGroupAudioCall: initiateGroupMock,
      getCallHistory: vi.fn(async () => ({
        results: [groupHistoryItem, directHistoryItem],
        has_more: false,
        next_cursor: null,
      })),
    })

    render(
      <MemoryRouter initialEntries={['/calls']}>
        <ThemeProvider>
          <ToastProvider>
            <AuthProvider
              authClient={mockAuth.client}
              initialConfigStatus={{ isConfigured: true, errorMessage: null }}
            >
              <CallProvider
                api={api}
                adapter={fakeMedia.adapter}
                wsBaseUrl="https://api.example.test"
                createWebSocket={() => {
                  const s = new FakeGroupCallWs()
                  sockets.push(s)
                  return s
                }}
              >
                <CallsPage api={api} />
                <CallOverlay />
                <ToastViewport />
              </CallProvider>
            </AuthProvider>
          </ToastProvider>
        </ThemeProvider>
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(sockets.length).toBeGreaterThan(0)
      expect(screen.getByText('Core Architecture')).toBeInTheDocument()
      expect(screen.getByText('Meera Patel')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('tab', { name: /Group calls/i }))
    await waitFor(() => {
      expect(screen.getByText('Core Architecture')).toBeInTheDocument()
      expect(screen.queryByText('Meera Patel')).toBeNull()
    })
    expect(screen.getByText('3 joined')).toBeInTheDocument()

    // Clicking redial with denied mic triggers friendly error without invoking backend API
    fireEvent.click(
      screen.getByRole('button', { name: 'Start group audio call in Core Architecture' }),
    )
    await waitFor(() => {
      expect(screen.getAllByText('Microphone permission was denied.').length).toBeGreaterThan(0)
    })
    expect(initiateGroupMock).not.toHaveBeenCalled()
  })

  it('disconnects audio session gracefully if left from another device via WS participant_left', async () => {
    const sockets: FakeGroupCallWs[] = []
    const session = createMockSession({ id: 'bob-uid', phone: '+14155553010' })
    const mockAuth = createMockSupabaseAuth(session)
    const fakeMedia = createFakeAudioAdapter()

    const joinedCall = makeGroupCallDto({
      id: 'gcall-md-1',
      status: 'active',
      direction: 'incoming',
      my_role: 'member',
      is_initiator: false,
      can_end_call: false,
      my_participant_state: 'joined',
      active_participant_count: 2,
    })

    const api = createApiStub(makeGroupDto({ my_role: 'member' }), {
      joinGroupAudioCall: vi.fn(async () => ({
        call: joinedCall,
        livekit: {
          url: 'wss://lk.example.test',
          token: 'grp-jwt-md',
          expires_in: 90,
          media_mode: 'audio_only' as const,
          audio_only: true as const,
          encryption_mode: 'dtls_srtp_transport',
          e2ee_enabled: false,
        },
      })),
      updateGroupAudioCallConnection: vi.fn(async () => ({ call: joinedCall })),
    })

    render(
      <MemoryRouter initialEntries={['/groups']}>
        <ThemeProvider>
          <ToastProvider>
            <AuthProvider
              authClient={mockAuth.client}
              initialConfigStatus={{ isConfigured: true, errorMessage: null }}
            >
              <CallProvider
                api={api}
                adapter={fakeMedia.adapter}
                wsBaseUrl="https://api.example.test"
                createWebSocket={() => {
                  const s = new FakeGroupCallWs()
                  sockets.push(s)
                  return s
                }}
              >
                <GroupsPage api={api} wsBaseUrl="https://api.example.test" createWebSocket={() => new FakeGroupCallWs()} />
                <CallOverlay />
                <ToastViewport />
              </CallProvider>
            </AuthProvider>
          </ToastProvider>
        </ThemeProvider>
      </MemoryRouter>,
    )

    const grpBtn = await screen.findByRole('button', { name: /Core Architecture/i })
    fireEvent.click(grpBtn)
    await waitFor(() => expect(sockets.length).toBeGreaterThan(0))

    act(() => {
      for (const s of sockets) {
        s.triggerOpen()
        s.triggerServerEvent({ type: 'auth.ready' })
        s.triggerServerEvent({
          type: 'group_call.incoming',
          group_id: 'grp-1001',
          call: { ...joinedCall, status: 'ringing', my_participant_state: 'ringing' },
        })
      }
    })

    const inc = await screen.findByRole('region', { name: 'Incoming group audio call' })
    fireEvent.click(within(inc).getByRole('button', { name: 'Join call' }))
    await waitFor(() => expect(fakeMedia.connectMock).toHaveBeenCalledTimes(1))

    act(() => {
      for (const s of sockets) {
        s.triggerServerEvent({
          type: 'group_call.participant_left',
          group_id: 'grp-1001',
          call: { ...joinedCall, my_participant_state: 'left', active_participant_count: 1 },
        })
      }
    })

    await waitFor(() => {
      expect(fakeMedia.disconnectMock).toHaveBeenCalled()
      expect(screen.queryByRole('region', { name: 'Audio call panel' })).toBeNull()
    })
  })
})
