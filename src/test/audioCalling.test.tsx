import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import axe from 'axe-core'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ToastViewport } from '../components/ui'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import { backendApi, type AudioCallDto, type AudioCallWithTokenDto } from '../lib/apiClient'
import { CallProvider } from '../modules/calls/CallContext'
import { CallOverlay } from '../modules/calls/CallOverlay'
import CallsPage from '../modules/calls/CallsPage'
import type {
  LiveKitAudioAdapter,
  LiveKitAudioCallbacks,
} from '../modules/calls/livekitAudioAdapter'
import type { WebSocketLike } from '../modules/chats/wsClient'
import { createMockSession, createMockSupabaseAuth } from './mockAuthClient'

class FakeCallWebSocket implements WebSocketLike {
  readyState = 0
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent<string>) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  sentFrames: Array<Record<string, unknown>> = []
  readonly url: string

  constructor(url: string) {
    this.url = url
  }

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

function makeCallDto(overrides: Partial<AudioCallDto> = {}): AudioCallDto {
  const nowIso = '2026-12-13T08:00:00+00:00'
  return {
    id: 'call-1111',
    conversation_id: 'conv-1111',
    call_scope: 'individual',
    media_mode: 'audio_only',
    encryption_mode: 'dtls_srtp_transport',
    direction: 'outgoing',
    my_role: 'caller',
    peer_display_name: 'Meera Patel',
    status: 'ringing',
    my_participant_state: 'joined',
    peer_participant_state: 'invited',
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

function createFakeAudioAdapter(options?: {
  canSelectAudioOutput?: boolean
  micError?: string
}): {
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
        { deviceId: 'default-spk', label: 'Built-in Speaker' },
        { deviceId: 'headset-1', label: 'Studio Headset' },
      ])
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
      canSelectAudioOutput: options?.canSelectAudioOutput ?? true,
      requestMicrophonePermission: requestMicMock,
      connectAudioOnly: connectMock,
      setMuted: setMutedMock,
      listAudioOutputDevices: vi.fn(async () => [
        { deviceId: 'default-spk', label: 'Built-in Speaker' },
        { deviceId: 'headset-1', label: 'Studio Headset' },
      ]),
      selectAudioOutputDevice: selectOutputMock,
      unlockAudioPlayback: vi.fn(async () => {
        activeCallbacks?.onAutoplayBlockedChanged(false)
      }),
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

describe('Phase 08 — Individual Audio Calling & LiveKit Transport', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('enforces explicit mic gating, outgoing ringing -> connected lifecycle, mute, speaker output, reconnect, and end', async () => {
    const sockets: FakeCallWebSocket[] = []
    const outgoingCall = makeCallDto()
    const acceptedCall = makeCallDto({
      status: 'accepted',
      accepted_at: '2026-12-13T08:00:05+00:00',
    })
    const endedCall = makeCallDto({
      status: 'ended',
      ended_at: '2026-12-13T08:00:20+00:00',
      duration_seconds: 15,
      ended_by_me: true,
    })

    const apiMock = {
      ...backendApi,
      isConfigured: true,
      getWsTicket: vi.fn(async () => ({ ticket: 'ws-tkt-1', expires_in: 60 })),
      getCallHistory: vi.fn(async () => ({
        results: [
          makeCallDto({
            id: 'hist-1',
            status: 'ended',
            duration_seconds: 65,
          }),
        ],
        has_more: false,
        next_cursor: null,
      })),
      getActiveAudioCall: vi.fn(async () => ({ active_call: null })),
      initiateAudioCall: vi.fn(
        async (): Promise<AudioCallWithTokenDto> => ({
          call: outgoingCall,
          livekit: {
            url: 'wss://lk.example.invalid',
            token: 'jwt-caller-90s',
            expires_in: 90,
            media_mode: 'audio_only',
            audio_only: true,
            encryption_mode: 'dtls_srtp_transport',
            e2ee_enabled: false,
          },
        }),
      ),
      acceptAudioCall: vi.fn(),
      rejectAudioCall: vi.fn(),
      cancelAudioCall: vi.fn(),
      endAudioCall: vi.fn(async () => ({ call: endedCall })),
      getAudioCallToken: vi.fn(),
      updateAudioCallConnection: vi.fn(async () => ({ call: acceptedCall })),
    } as unknown as typeof backendApi

    const { adapter, callbacks, requestMicMock, connectMock, setMutedMock, selectOutputMock, disconnectMock } =
      createFakeAudioAdapter({ canSelectAudioOutput: true })
    const { client } = createMockSupabaseAuth(createMockSession())

    const { container } = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <MemoryRouter>
              <CallProvider
                api={apiMock}
                adapter={adapter}
                wsBaseUrl="https://api.example.invalid"
                createWebSocket={(url) => {
                  const s = new FakeCallWebSocket(url)
                  sockets.push(s)
                  return s
                }}
              >
                <CallsPage api={apiMock} />
                <CallOverlay />
              </CallProvider>
            </MemoryRouter>
          </AuthProvider>
          <ToastViewport />
        </ToastProvider>
      </ThemeProvider>,
    )

    // Mic permission NEVER requested passively on mount
    await waitFor(() => {
      expect(screen.getByText('Meera Patel')).toBeInTheDocument()
      expect(sockets.length).toBeGreaterThan(0)
    })
    expect(requestMicMock).not.toHaveBeenCalled()

    const sock = sockets[0]!
    await act(async () => {
      sock.triggerOpen()
      sock.triggerServerEvent({ type: 'auth.ready', heartbeat_seconds: 25 })
    })

    // User clicks explicit Audio Call action -> mic requested, call starts in outgoing ringing WITHOUT timer running
    const callBtn = screen.getByRole('button', { name: 'Audio call Meera Patel' })
    fireEvent.click(callBtn)

    await waitFor(() => {
      expect(requestMicMock).toHaveBeenCalledTimes(1)
      expect(screen.getByText('Ringing...')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('call-duration-timer')).not.toBeInTheDocument()
    expect(connectMock).not.toHaveBeenCalled()

    // Peer accepts over WS -> LiveKit audio-only connects & timer renders 00:00
    await act(async () => {
      sock.triggerServerEvent({ type: 'call.accepted', call: acceptedCall })
    })

    await waitFor(() => {
      expect(connectMock).toHaveBeenCalledWith(
        'wss://lk.example.invalid',
        'jwt-caller-90s',
        expect.any(Object),
      )
      expect(screen.getByText('Connected · Audio-only')).toBeInTheDocument()
      expect(screen.getByTestId('call-duration-timer')).toHaveTextContent('00:00')
    })

    // Toggle mute mic updates aria-pressed cleanly
    const muteBtn = screen.getByRole('button', { name: 'Mute mic' })
    expect(muteBtn).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(muteBtn)
    await waitFor(() => {
      expect(setMutedMock).toHaveBeenCalledWith(true)
      expect(screen.getByRole('button', { name: 'Unmute mic' })).toHaveAttribute(
        'aria-pressed',
        'true',
      )
    })

    // Switch audio output device when browser supports setSinkId
    const selectEl = screen.getByLabelText('Speaker output device') as HTMLSelectElement
    fireEvent.change(selectEl, { target: { value: 'headset-1' } })
    expect(selectOutputMock).toHaveBeenCalledWith('headset-1')

    // Reconnecting -> Reconnected state feedback
    await act(async () => {
      callbacks()?.onReconnecting()
    })
    expect(screen.getByText('Reconnecting audio...')).toBeInTheDocument()
    await act(async () => {
      callbacks()?.onReconnected()
    })
    expect(screen.getByText('Connected · Audio-only')).toBeInTheDocument()

    // Zero video/camera/screen-share controls anywhere & zero phone/room leaks & zero axe violations
    expect(screen.queryByRole('button', { name: /video|camera|screen/i })).not.toBeInTheDocument()
    const results = await axe.run(container)
    expect(results.violations).toEqual([])

    // End call cleans up audio transport & notifies API
    const overlayPanel = screen.getByRole('region', { name: 'Audio call panel' })
    fireEvent.click(within(overlayPanel).getByRole('button', { name: 'End call' }))
    await waitFor(() => {
      expect(disconnectMock).toHaveBeenCalled()
      expect(apiMock.endAudioCall).toHaveBeenCalledWith('call-1111', 'hangup')
    })
  })

  it('handles denied mic permission, incoming-while-busy second call, history pagination, & zero leaks', async () => {
    const sockets: FakeCallWebSocket[] = []

    const page1Calls: AudioCallDto[] = [
      makeCallDto({
        id: 'hist-a',
        peer_display_name: 'Meera Patel',
        status: 'missed',
        direction: 'incoming',
        my_role: 'callee',
      }),
    ]
    const page2Calls: AudioCallDto[] = [
      makeCallDto({
        id: 'hist-b',
        conversation_id: 'conv-2222',
        peer_display_name: 'Rohan Verma',
        status: 'ended',
        duration_seconds: 120,
      }),
    ]

    const apiMock = {
      ...backendApi,
      isConfigured: true,
      getWsTicket: vi.fn(async () => ({ ticket: 'ws-tkt-2', expires_in: 60 })),
      getCallHistory: vi.fn(async (params?: { before?: string; missed?: boolean }) => {
        if (params?.before === 'cursor-2') {
          return { results: page2Calls, has_more: false, next_cursor: null }
        }
        return {
          results: page1Calls,
          has_more: true,
          next_cursor: 'cursor-2',
        }
      }),
      getActiveAudioCall: vi.fn(async () => ({ active_call: null })),
      initiateAudioCall: vi.fn(),
      acceptAudioCall: vi.fn(async (callId: string) => ({
        call: makeCallDto({
          id: callId,
          peer_display_name: callId === 'call-incoming-2' ? 'Rohan Verma' : 'Meera Patel',
          status: 'accepted',
          direction: 'incoming',
          my_role: 'callee',
        }),
        livekit: {
          url: 'wss://lk.example.invalid',
          token: `jwt-${callId}`,
          expires_in: 90,
          media_mode: 'audio_only' as const,
          audio_only: true as const,
          encryption_mode: 'dtls_srtp_transport',
          e2ee_enabled: false,
        },
      })),
      rejectAudioCall: vi.fn(async (callId: string) => ({
        call: makeCallDto({ id: callId, status: 'rejected' }),
      })),
      cancelAudioCall: vi.fn(),
      endAudioCall: vi.fn(async (callId: string) => ({
        call: makeCallDto({ id: callId, status: 'ended' }),
      })),
      getAudioCallToken: vi.fn(),
      updateAudioCallConnection: vi.fn(async () => ({
        call: makeCallDto({ status: 'accepted' }),
      })),
    } as unknown as typeof backendApi

    // Test 1: Mic permission denied displays accessible alert without initiating call
    const deniedAdapter = createFakeAudioAdapter({
      canSelectAudioOutput: false,
      micError: 'Microphone permission was denied. Allow microphone access in browser settings to make audio calls.',
    })
    const { client } = createMockSupabaseAuth(createMockSession())

    const { unmount } = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <MemoryRouter>
              <CallProvider
                api={apiMock}
                adapter={deniedAdapter.adapter}
                wsBaseUrl="https://api.example.invalid"
                createWebSocket={(url) => {
                  const s = new FakeCallWebSocket(url)
                  sockets.push(s)
                  return s
                }}
              >
                <CallsPage api={apiMock} />
                <CallOverlay />
              </CallProvider>
            </MemoryRouter>
          </AuthProvider>
          <ToastViewport />
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(screen.getByText('Meera Patel')).toBeInTheDocument()
      expect(sockets.length).toBeGreaterThan(0)
    })
    fireEvent.click(screen.getByRole('button', { name: 'Audio call Meera Patel' }))
    await waitFor(() => {
      const panelEl = screen.getByRole('region', { name: 'Audio call panel' })
      expect(within(panelEl).getByRole('alert')).toHaveTextContent(
        'Microphone permission was denied',
      )
    })
    expect(apiMock.initiateAudioCall).not.toHaveBeenCalled()

    // Test pagination ("Load older calls")
    fireEvent.click(screen.getByRole('button', { name: 'Load older calls' }))
    await waitFor(() => expect(screen.getByText('Rohan Verma')).toBeInTheDocument())
    unmount()

    // Test 2: Incoming call notification (zero mic request on ring!), accept, & second busy call switch
    sockets.length = 0
    const healthyAdapter = createFakeAudioAdapter({ canSelectAudioOutput: false })
    const { container: darkContainer } = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <MemoryRouter>
              <CallProvider
                api={apiMock}
                adapter={healthyAdapter.adapter}
                wsBaseUrl="https://api.example.invalid"
                createWebSocket={(url) => {
                  const s = new FakeCallWebSocket(url)
                  sockets.push(s)
                  return s
                }}
              >
                <div data-theme="dark" className="dark">
                  <CallsPage api={apiMock} />
                  <CallOverlay />
                </div>
              </CallProvider>
            </MemoryRouter>
          </AuthProvider>
          <ToastViewport />
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(sockets.length).toBeGreaterThan(0))
    const sock2 = sockets[0]!
    await act(async () => {
      sock2.triggerOpen()
      sock2.triggerServerEvent({ type: 'auth.ready', heartbeat_seconds: 25 })
      sock2.triggerServerEvent({
        type: 'call.incoming',
        call: makeCallDto({
          id: 'call-incoming-1',
          peer_display_name: 'Meera Patel',
          direction: 'incoming',
          my_role: 'callee',
        }),
      })
    })

    // Incoming ring panel shows without requesting mic yet
    const panel = await screen.findByRole('region', { name: 'Audio call panel' })
    expect(within(panel).getByText('Incoming audio call')).toBeInTheDocument()
    expect(healthyAdapter.requestMicMock).not.toHaveBeenCalled()

    // Accept call -> connects & falls back gracefully without output selector when setSinkId unsupported
    fireEvent.click(within(panel).getByRole('button', { name: 'Accept' }))
    await waitFor(() => {
      expect(healthyAdapter.requestMicMock).toHaveBeenCalledTimes(1)
      expect(within(panel).getByText('Connected · Audio-only')).toBeInTheDocument()
      expect(within(panel).getByText('Audio output follows system speaker routing')).toBeInTheDocument()
    })

    // Deliver second incoming call while busy -> shows "Second incoming audio call" region
    await act(async () => {
      sock2.triggerServerEvent({
        type: 'call.incoming',
        call: makeCallDto({
          id: 'call-incoming-2',
          peer_display_name: 'Rohan Verma',
          direction: 'incoming',
          my_role: 'callee',
        }),
      })
    })

    const secondRegion = await screen.findByRole('region', {
      name: 'Second incoming audio call',
    })
    expect(within(secondRegion).getByText('Rohan Verma')).toBeInTheDocument()
    fireEvent.click(within(secondRegion).getByRole('button', { name: 'Switch & Accept' }))

    await waitFor(() => {
      expect(apiMock.endAudioCall).toHaveBeenCalledWith('call-incoming-1', 'hangup')
      expect(apiMock.acceptAudioCall).toHaveBeenCalledWith('call-incoming-2')
      expect(within(panel).getByText('Rohan Verma')).toBeInTheDocument()
    })
    // Deliver call.state.sync with terminal status clears UI cleanly without restoring dead call
    await act(async () => {
      sock2.triggerServerEvent({
        type: 'call.state.sync',
        call: makeCallDto({
          id: 'call-incoming-2',
          peer_display_name: 'Rohan Verma',
          status: 'ended',
          end_reason: 'unavailable',
        }),
      })
    })
    await waitFor(() => {
      expect(screen.getByText('Call ended')).toBeInTheDocument()
    })

    // Deliver second incoming while another tab answered -> call.accepted without livekit
    // must dismiss ring cleanly WITHOUT touching the microphone on this secondary device
    const callInOtherTab = makeCallDto({
      id: 'call-tab-2',
      peer_display_name: 'Meera Patel',
      direction: 'incoming',
      my_role: 'callee',
    })
    await act(async () => {
      sock2.triggerServerEvent({ type: 'call.incoming', call: callInOtherTab })
    })
    await waitFor(() => expect(screen.getByText('Incoming audio call')).toBeInTheDocument())
    const micCallsBefore = healthyAdapter.requestMicMock.mock.calls.length
    await act(async () => {
      sock2.triggerServerEvent({
        type: 'call.accepted',
        call: { ...callInOtherTab, status: 'accepted' },
      })
    })
    await waitFor(() => {
      expect(screen.queryByText('Incoming audio call')).not.toBeInTheDocument()
    })
    expect(healthyAdapter.requestMicMock.mock.calls.length).toBe(micCallsBefore)

    expect(darkContainer.textContent).not.toMatch(/\+\d{7,}|pmp-c-/)
    const darkAxe = await axe.run(darkContainer)
    expect(darkAxe.violations).toEqual([])
  })
})
