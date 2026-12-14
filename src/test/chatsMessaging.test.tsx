import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import axe from 'axe-core'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ToastViewport } from '../components/ui'
import { ToastProvider } from '../context/ToastContext'
import {
  ApiClientError,
  backendApi,
  type DirectConversationDto,
  type DirectMessageDto,
} from '../lib/apiClient'
import ChatsWorkspacePage from '../modules/chats/ChatsWorkspacePage'
import { ChatWebSocketClient, buildWebSocketConnectUrl, type WebSocketLike } from '../modules/chats/wsClient'

function mustAt<T>(items: readonly T[], index: number): T {
  const value = items[index]
  if (value === undefined) {
    throw new Error(`Expected element at index ${index}, got length ${items.length}`)
  }
  return value
}

class FakeMockWebSocket implements WebSocketLike {
  readyState = 0
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent<string>) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  sentFrames: Array<Record<string, unknown>> = []
  closedWith: { code?: number; reason?: string } | null = null
  readonly url: string

  constructor(url: string) {
    this.url = url
  }

  send(data: string): void {
    this.sentFrames.push(JSON.parse(data) as Record<string, unknown>)
  }

  close(code?: number, reason?: string): void {
    this.readyState = 3
    this.closedWith = { code, reason }
    this.onclose?.({ code: code ?? 1000, reason: reason ?? '' } as CloseEvent)
  }

  triggerOpen(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }

  triggerServerEvent(payload: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent<string>)
  }

  triggerUnexpectedClose(code = 1011): void {
    this.readyState = 3
    this.onclose?.({ code, reason: 'unexpected' } as CloseEvent)
  }
}

function makeMessage(overrides: Partial<DirectMessageDto> = {}): DirectMessageDto {
  return {
    id: '00000000-0000-4000-8000-000000000101',
    conversation_id: 'conv-1',
    seq_num: 1,
    client_message_id: 'cid-1',
    sender_participant_id: 'part-peer',
    sender_display_name: 'Meera Nair',
    is_from_self: false,
    message_type: 'text',
    content: 'Hello from Meera',
    is_forwarded: false,
    is_edited: false,
    edited_at: null,
    is_deleted: false,
    deleted_at: null,
    reply_to: null,
    reactions: [],
    status: 'sent',
    delivered_at: null,
    seen_at: null,
    created_at: '2026-12-13T08:00:00Z',
    updated_at: '2026-12-13T08:00:00Z',
    ...overrides,
  }
}

function makeConversation(overrides: Partial<DirectConversationDto> = {}): DirectConversationDto {
  const lastMsg = overrides.last_message ?? makeMessage()
  return {
    id: 'conv-1',
    status: 'active',
    peer_display_name: 'Meera Nair',
    self_participant_id: 'part-self',
    peer_participant_id: 'part-peer',
    last_seq: lastMsg.seq_num,
    last_read_seq: 0,
    last_delivered_seq: 0,
    unread_count: 1,
    is_pinned: false,
    pinned_at: null,
    is_archived: false,
    archived_at: null,
    muted_until: null,
    last_message_at: lastMsg.created_at,
    last_message: lastMsg,
    created_at: '2026-12-13T07:50:00Z',
    updated_at: '2026-12-13T08:00:00Z',
    ...overrides,
  }
}

function createMockChatApi(overrides: Partial<typeof backendApi> = {}): typeof backendApi {
  return {
    ...backendApi,
    isConfigured: true,
    configError: null,
    getHealth: vi.fn(),
    getProfile: vi.fn(),
    updateDisplayName: vi.fn(),
    getPrivacySettings: vi.fn(),
    updatePrivacySettings: vi.fn(),
    getDevices: vi.fn(),
    getSessions: vi.fn(),
    getAccountStatus: vi.fn(),
    getWsTicket: vi.fn(async () => ({
      ticket: 'ws-ticket-one-time',
      expires_in: 60,
      purpose: 'ws_connect',
    })),
    getConversations: vi.fn(async () => ({
      count: 0,
      next: null,
      previous: null,
      results: [],
    })),
    createOrGetConversation: vi.fn(),
    getConversationDetail: vi.fn(),
    updateConversationPreferences: vi.fn(async (id, patch) =>
      makeConversation({
        id,
        is_pinned: patch.is_pinned ?? false,
        is_archived: patch.is_archived ?? false,
        muted_until: patch.muted_until ?? null,
      }),
    ),
    getConversationMessages: vi.fn(async (convId) => ({
      conversation_id: convId,
      last_seq: 0,
      self_last_read_seq: 0,
      has_more: false,
      messages: [],
    })),
    sendMessageRest: vi.fn(),
    ackConversationDelivered: vi.fn(async (_cid: string, upToSeq = 1) => ({
      changed: true,
      up_to_seq: upToSeq,
    })),
    ackConversationRead: vi.fn(async (_cid: string, upToSeq = 1) => ({
      changed: true,
      up_to_seq: upToSeq,
      unread_count: 0,
    })),
    editMessage: vi.fn(),
    deleteMessage: vi.fn(async (id: string, scope: 'me' | 'everyone') => ({
      id,
      conversation_id: 'conv-1',
      scope,
      is_deleted: true,
      deleted_at: '2026-12-13T08:10:00Z',
    })),
    forwardMessage: vi.fn(),
    toggleMessageReaction: vi.fn(async (id, emoji) => ({
      message_id: id,
      action: 'added' as const,
      emoji,
      reactions: emoji ? [{ emoji, count: 1, reacted_by_me: true }] : [],
    })),
    ...overrides,
  }
}

function renderWorkspace(
  api: typeof backendApi,
  createWebSocket?: (url: string) => WebSocketLike,
) {
  return render(
    <MemoryRouter>
      <ToastProvider>
        <ChatsWorkspacePage
          api={api}
          wsBaseUrl="https://api.example.test"
          createWebSocket={createWebSocket}
        />
        <ToastViewport />
      </ToastProvider>
    </MemoryRouter>,
  )
}

afterEach(() => {
  vi.useRealTimers()
})

describe('ChatWebSocketClient lifecycle & ticket security', () => {
  it('builds ws/wss URLs without query tokens and handles heartbeat + backoff + 4401 halt', async () => {
    vi.useFakeTimers()
    expect(buildWebSocketConnectUrl('https://api.example.test/')).toBe(
      'wss://api.example.test/ws/v1/connect/',
    )
    expect(buildWebSocketConnectUrl('http://localhost:8000')).toBe(
      'ws://localhost:8000/ws/v1/connect/',
    )

    const sockets: FakeMockWebSocket[] = []
    const statuses: string[] = []
    const events: string[] = []
    const mintTicket = vi
      .fn()
      .mockResolvedValueOnce({ ticket: 't-1', expires_in: 60, purpose: 'ws_connect' })
      .mockResolvedValueOnce({ ticket: 't-2', expires_in: 60, purpose: 'ws_connect' })

    const client = new ChatWebSocketClient({
      apiBaseUrl: 'https://api.example.test',
      mintTicket,
      onEvent: (ev) => events.push(ev.type),
      onStatusChange: (status) => statuses.push(status),
      createWebSocket: (url) => {
        expect(url).not.toContain('?')
        expect(url).not.toContain('ticket=')
        const s = new FakeMockWebSocket(url)
        sockets.push(s)
        return s
      },
      heartbeatIntervalMs: 1000,
      baseReconnectDelayMs: 500,
      randomFn: () => 0,
    })

    await client.connect()
    expect(sockets).toHaveLength(1)
    const sock0 = mustAt(sockets, 0)
    sock0.triggerOpen()
    expect(sock0.sentFrames[0]).toEqual({ type: 'auth.authenticate', ticket: 't-1' })

    sock0.triggerServerEvent({ type: 'auth.ready', device_id: 'dev-1' })
    expect(client.isConnected).toBe(true)
    expect(sock0.sentFrames[1]).toEqual({ type: 'conversation.sync' })

    // Heartbeat ping emitted every interval
    await act(async () => {
      vi.advanceTimersByTime(1000)
    })
    expect(sock0.sentFrames.some((f) => f.type === 'ping')).toBe(true)

    // Unexpected close triggers exponential backoff reconnect with a fresh ticket
    sock0.triggerUnexpectedClose(1011)
    expect(statuses).toContain('reconnecting')

    await act(async () => {
      vi.advanceTimersByTime(500)
      await Promise.resolve()
    })
    expect(sockets).toHaveLength(2)
    const sock1 = mustAt(sockets, 1)
    sock1.triggerOpen()
    expect(sock1.sentFrames[0]).toEqual({ type: 'auth.authenticate', ticket: 't-2' })

    // Auth failure (4401) stops reconnect loop immediately
    sock1.triggerUnexpectedClose(4401)
    expect(statuses[statuses.length - 1]).toBe('auth_failed')
    await act(async () => {
      vi.advanceTimersByTime(60_000)
    })
    expect(sockets).toHaveLength(2)
    expect(events).toEqual(['auth.ready'])

    client.disconnect(true)
  })
})

describe('Phase 05 ChatsWorkspacePage real-time messaging & UX', () => {
  it('shows honest unconfigured state when VITE_API_BASE_URL is missing', () => {
    const api = createMockChatApi({ isConfigured: false })
    renderWorkspace(api)
    expect(screen.getByRole('heading', { name: 'Chats' })).toBeInTheDocument()
    expect(screen.getByText('Backend API URL pending')).toBeInTheDocument()
    expect(api.getConversations).not.toHaveBeenCalled()
  })

  it('handles conversation loading errors, retries, search filter, and tabs', async () => {
    const convPinned = makeConversation({
      id: 'conv-pinned',
      peer_display_name: 'Pinned Rohan',
      is_pinned: true,
    })
    const getConversations = vi
      .fn()
      .mockRejectedValueOnce(new ApiClientError('service_unavailable', 'Backend temporarily offline', 503))
      .mockResolvedValue({
        count: 1,
        next: null,
        previous: null,
        results: [convPinned],
      })

    const api = createMockChatApi({ getConversations })
    renderWorkspace(api, (url) => new FakeMockWebSocket(url))

    expect(await screen.findByText('Conversations unavailable')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Pinned Rohan')).toBeInTheDocument()

    // Search and switch tabs
    fireEvent.change(screen.getByLabelText('Search conversations'), { target: { value: 'Rohan' } })
    await waitFor(() =>
      expect(getConversations).toHaveBeenLastCalledWith(
        { filter: 'all', q: 'Rohan' },
        expect.any(AbortSignal),
      ),
    )

    fireEvent.click(screen.getByRole('tab', { name: /Pinned/i }))
    await waitFor(() =>
      expect(getConversations).toHaveBeenLastCalledWith(
        { filter: 'pinned', q: 'Rohan' },
        expect.any(AbortSignal),
      ),
    )
  })

  it('supports real-time WS messaging, receipts, typing, gap sync, pagination, reply, edit, delete, forward, reactions, and XSS safety', async () => {
    const conv1 = makeConversation({ id: 'conv-1', peer_display_name: 'Meera Nair', last_seq: 2, unread_count: 1 })
    const conv2 = makeConversation({ id: 'conv-2', peer_display_name: 'Karan Verma', last_seq: 0, unread_count: 0, last_message: null })
    const peerMsg = makeMessage({
      id: 'msg-2',
      conversation_id: 'conv-1',
      seq_num: 2,
      client_message_id: 'cid-2',
      content: 'Hi <script>alert("xss")</script>',
      is_from_self: false,
    })
    const olderMsg = makeMessage({
      id: 'msg-1',
      conversation_id: 'conv-1',
      seq_num: 1,
      client_message_id: 'cid-1',
      content: 'Earlier history note',
      is_from_self: true,
      status: 'read',
    })
    const gapMsg = makeMessage({
      id: 'msg-4',
      conversation_id: 'conv-1',
      seq_num: 4,
      client_message_id: 'cid-4',
      content: 'Recovered gap seq 4',
      is_from_self: false,
    })

    const getConversationMessages = vi.fn(async (_convId: string, params?: { before_seq?: number; after_seq?: number }) => {
      if (params?.before_seq === 2) {
        return {
          conversation_id: 'conv-1',
          last_seq: 2,
          self_last_read_seq: 2,
          has_more: false,
          messages: [olderMsg],
        }
      }
      if (params?.after_seq === 3) {
        return {
          conversation_id: 'conv-1',
          last_seq: 5,
          self_last_read_seq: 3,
          has_more: false,
          messages: [gapMsg],
        }
      }
      return {
        conversation_id: 'conv-1',
        last_seq: 2,
        self_last_read_seq: 2,
        has_more: true,
        messages: [peerMsg],
      }
    })

    let capturedClientMsgId = 'cid-self'
    const editMessage = vi.fn(async (id: string, content: string) =>
      makeMessage({
        id,
        conversation_id: 'conv-1',
        seq_num: 3,
        client_message_id: capturedClientMsgId,
        is_from_self: true,
        sender_participant_id: 'part-self',
        sender_display_name: 'You',
        content,
        is_edited: true,
        edited_at: '2026-12-13T08:05:00Z',
        status: 'read',
      }),
    )

    const forwardMessage = vi.fn(async () =>
      makeMessage({
        id: 'msg-fwd-1',
        conversation_id: 'conv-2',
        seq_num: 1,
        is_from_self: true,
        sender_participant_id: 'part-self',
        sender_display_name: 'You',
        content: 'Forward target copy',
        is_forwarded: true,
        status: 'sent',
      }),
    )

    const api = createMockChatApi({
      getConversations: vi.fn(async () => ({
        count: 2,
        next: null,
        previous: null,
        results: [conv1, conv2],
      })),
      getConversationMessages,
      editMessage,
      forwardMessage,
    })

    let socketInstance: FakeMockWebSocket | null = null
    const { container } = renderWorkspace(api, (url) => {
      socketInstance = new FakeMockWebSocket(url)
      return socketInstance
    })

    // Authenticate fake WebSocket connection cleanly
    await waitFor(() => expect(socketInstance).not.toBeNull())
    await act(async () => {
      socketInstance!.triggerOpen()
      socketInstance!.triggerServerEvent({ type: 'auth.ready', device_id: 'dev-1' })
      socketInstance!.triggerServerEvent({ type: 'connection.ready', unread_total: 1 })
    })
    expect(screen.getByText('Connected')).toBeInTheDocument()

    // Select Meera Nair's thread
    const meeraBtn = await screen.findByRole('button', { name: /Meera Nair/i })
    fireEvent.click(meeraBtn)

    // XSS payload renders literally as plain text (never executed) and read ACK sent
    const log = await screen.findByRole('log', { name: 'Messages with Meera Nair' })
    expect(within(log).getByText('Hi <script>alert("xss")</script>')).toBeInTheDocument()
    expect(container.querySelectorAll('script')).toHaveLength(0)
    expect(
      socketInstance!.sentFrames.some(
        (f) => f.type === 'message.read' && f.conversation_id === 'conv-1' && f.up_to_seq === 2,
      ),
    ).toBe(true)

    // Load earlier page via before_seq
    fireEvent.click(screen.getByRole('button', { name: 'Load earlier messages' }))
    expect(await within(log).findByText('Earlier history note')).toBeInTheDocument()

    // Typing indicator displayed and cleared cleanly without phone number
    await act(async () => {
      socketInstance!.triggerServerEvent({
        type: 'typing.started',
        conversation_id: 'conv-1',
        participant_id: 'part-peer',
        display_name: 'Meera Nair',
      })
    })
    expect(screen.getAllByText('Meera Nair is typing...').length).toBeGreaterThanOrEqual(1)
    await act(async () => {
      socketInstance!.triggerServerEvent({
        type: 'typing.stopped',
        conversation_id: 'conv-1',
        participant_id: 'part-peer',
      })
    })
    expect(screen.queryByText('Meera Nair is typing...')).not.toBeInTheDocument()

    // Send a new message (with reply quote) over WebSocket -> optimistic Sending -> Sent -> Delivered -> Read
    fireEvent.click(mustAt(within(log).getAllByRole('button', { name: 'Message options' }), 1))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Reply' }))
    expect(screen.getByText('Replying to Meera Nair')).toBeInTheDocument()

    const composer = screen.getByLabelText('Message text')
    fireEvent.change(composer, { target: { value: 'Outbound secret note' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))

    const sendFrame = socketInstance!.sentFrames.find(
      (f) => f.type === 'message.send' && f.content === 'Outbound secret note',
    )
    expect(sendFrame).toBeDefined()
    expect(sendFrame!.reply_to_message_id).toBe('msg-2')
    const clientMsgId = String(sendFrame!.client_message_id)
    capturedClientMsgId = clientMsgId
    expect(within(log).getByLabelText('Sending')).toBeInTheDocument()

    await act(async () => {
      socketInstance!.triggerServerEvent({
        type: 'message.sent',
        conversation_id: 'conv-1',
        client_message_id: clientMsgId,
        persisted: true,
        duplicate: false,
        message: makeMessage({
          id: 'msg-self-2',
          conversation_id: 'conv-1',
          seq_num: 3,
          client_message_id: clientMsgId,
          sender_participant_id: 'part-self',
          sender_display_name: 'You',
          is_from_self: true,
          content: 'Outbound secret note',
          status: 'sent',
        }),
      })
    })
    expect(within(log).getAllByLabelText('Sent').length).toBeGreaterThanOrEqual(1)

    await act(async () => {
      socketInstance!.triggerServerEvent({
        type: 'message.delivered',
        conversation_id: 'conv-1',
        recipient_participant_id: 'part-peer',
        up_to_seq: 3,
        delivered_at: '2026-12-13T08:02:00Z',
      })
    })
    expect(within(log).getByLabelText('Delivered')).toBeInTheDocument()

    await act(async () => {
      socketInstance!.triggerServerEvent({
        type: 'message.read',
        conversation_id: 'conv-1',
        reader_participant_id: 'part-peer',
        up_to_seq: 3,
        seen_at: '2026-12-13T08:03:00Z',
      })
    })
    expect(within(log).getAllByLabelText('Read').length).toBeGreaterThanOrEqual(2)

    // Sequence gap on message.created (seq 5 when local max is 3) triggers after_seq catch-up sync
    await act(async () => {
      socketInstance!.triggerServerEvent({
        type: 'message.created',
        conversation_id: 'conv-1',
        sender_participant_id: 'part-peer',
        message: makeMessage({
          id: 'msg-5',
          conversation_id: 'conv-1',
          seq_num: 5,
          client_message_id: 'cid-5',
          content: 'Msg seq 5 after gap',
        }),
      })
    })
    expect(await within(log).findByText('Recovered gap seq 4')).toBeInTheDocument()
    expect(within(log).getByText('Msg seq 5 after gap')).toBeInTheDocument()

    // Reaction add & toggle
    const reactButtons = within(log).getAllByRole('button', { name: 'React to message' })
    fireEvent.click(mustAt(reactButtons, 0))
    fireEvent.click(screen.getByRole('button', { name: 'React with ❤️' }))
    expect(await within(log).findByRole('button', { name: /❤️ reaction count 1/i })).toBeInTheDocument()

    // Edit own message (`msg-self-2`)
    const optionButtons = within(log).getAllByRole('button', { name: 'Message options' })
    fireEvent.click(mustAt(optionButtons, 2))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Edit message' }))
    expect(screen.getByText('Editing message')).toBeInTheDocument()
    fireEvent.change(composer, { target: { value: 'Outbound edited note' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save edited message' }))
    expect(await within(log).findByText('Outbound edited note')).toBeInTheDocument()
    expect(within(log).getByText('edited')).toBeInTheDocument()

    // Forward message to Karan Verma
    fireEvent.click(mustAt(within(log).getAllByRole('button', { name: 'Message options' }), 2))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Forward message' }))
    const forwardDialog = await screen.findByRole('dialog')
    fireEvent.click(within(forwardDialog).getByRole('button', { name: /Karan Verma/i }))
    fireEvent.click(within(forwardDialog).getByRole('button', { name: 'Forward' }))
    await waitFor(() => expect(forwardMessage).toHaveBeenCalledWith('msg-self-2', { target_conversation_id: 'conv-2' }))

    // Delete for everyone shows tombstone
    fireEvent.click(mustAt(within(log).getAllByRole('button', { name: 'Message options' }), 2))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete for everyone' }))
    const deleteDialog = await screen.findByRole('dialog')
    fireEvent.click(within(deleteDialog).getByRole('button', { name: 'Delete for everyone' }))
    expect(await within(log).findByText('Message removed')).toBeInTheDocument()

    // Accessibility check on interactive chat workspace
    const axeResults = await axe.run(container)
    expect(axeResults.violations).toEqual([])

    // Back button clears selected conversation (mobile navigation behavior)
    fireEvent.click(screen.getByRole('button', { name: 'Back to conversations' }))
    expect(screen.getByText('Select a conversation to begin')).toBeInTheDocument()
  })

  it('queues offline messages, handles failed REST retry idempotently, and flushes outbox on reconnect', async () => {
    const conv1 = makeConversation({ id: 'conv-1', peer_display_name: 'Meera Nair', last_seq: 0, last_message: null, unread_count: 0 })
    const sentClientIds: string[] = []
    let failNextRest = true

    const sendMessageRest = vi.fn(
      async (
        _convId: string,
        payload: { content: string; client_message_id?: string; reply_to_message_id?: string | null },
      ): Promise<DirectMessageDto> => {
        const cid = payload.client_message_id ?? 'cid-fallback'
        sentClientIds.push(cid)
        if (failNextRest) {
          throw new ApiClientError('network_unavailable', 'Offline')
        }
        return makeMessage({
          id: 'msg-rest-ok',
          conversation_id: 'conv-1',
          seq_num: 1,
          client_message_id: cid,
          sender_participant_id: 'part-self',
          sender_display_name: 'You',
          is_from_self: true,
          content: payload.content,
          status: 'sent',
        })
      },
    )

    const api = createMockChatApi({
      getConversations: vi.fn(async () => ({
        count: 1,
        next: null,
        previous: null,
        results: [conv1],
      })),
      sendMessageRest,
    })

    const sockets: FakeMockWebSocket[] = []
    renderWorkspace(api, (url) => {
      const sock = new FakeMockWebSocket(url)
      sockets.push(sock)
      return sock
    })

    fireEvent.click(await screen.findByRole('button', { name: /Meera Nair/i }))
    const log = await screen.findByRole('log', { name: 'Messages with Meera Nair' })

    // Compose while WS is still disconnected -> falls back to REST and marks failed
    const composer = screen.getByLabelText('Message text')
    fireEvent.change(composer, { target: { value: 'Offline draft 1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))

    expect(await within(log).findByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(sentClientIds).toHaveLength(1)

    // Retry while WS reconnects on next attempt preserves exact same client_message_id
    failNextRest = false
    fireEvent.click(within(log).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(sentClientIds).toHaveLength(2))
    expect(sentClientIds[1]).toBe(sentClientIds[0])
    expect(await within(log).findByLabelText('Sent')).toBeInTheDocument()

    // Compose second message queued while offline, then let WS come online & flush outbox automatically
    failNextRest = true
    fireEvent.change(composer, { target: { value: 'Outbox queued on disconnect' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
    expect(await within(log).findByRole('button', { name: 'Discard failed message' })).toBeInTheDocument()

    const sock0 = mustAt(sockets, 0)
    await act(async () => {
      sock0.triggerOpen()
      sock0.triggerServerEvent({ type: 'auth.ready', device_id: 'dev-1' })
      sock0.triggerServerEvent({ type: 'connection.ready', unread_total: 0 })
    })

    // Queued item was automatically re-transmitted over WebSocket upon connection.ready!
    expect(
      sock0.sentFrames.some(
        (f) => f.type === 'message.send' && f.content === 'Outbox queued on disconnect',
      ),
    ).toBe(true)
  })
})
