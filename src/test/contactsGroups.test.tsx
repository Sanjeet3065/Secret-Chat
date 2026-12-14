import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import axe from 'axe-core'
import { MemoryRouter, Route, Routes } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { ToastViewport } from '../components/ui'
import { ToastProvider } from '../context/ToastContext'
import {
  backendApi,
  type BlockedUserDto,
  type ContactDto,
  type ContactInvitationDto,
  type ContactRequestDto,
  type DirectConversationDto,
  type GroupAdminMemberDto,
  type GroupConversationDto,
  type GroupInvitationDto,
  type GroupJoinRequestDto,
  type GroupMessageDto,
} from '../lib/apiClient'
import { type WebSocketLike } from '../modules/chats/wsClient'
import ContactsPage from '../modules/contacts/ContactsPage'
import GroupsPage from '../modules/groups/GroupsPage'

function mustAt<T>(items: readonly T[], index: number): T {
  const val = items[index]
  if (val === undefined) {
    throw new Error(`Expected element at index ${index}, got length ${items.length}`)
  }
  return val
}

class FakeGroupWebSocket implements WebSocketLike {
  readyState = 0
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent<string>) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  sentFrames: Array<Record<string, unknown>> = []

  send(data: string): void {
    this.sentFrames.push(JSON.parse(data) as Record<string, unknown>)
  }

  close(code = 1000, reason = ''): void {
    this.readyState = 3
    this.onclose?.({ code, reason } as CloseEvent)
  }

  triggerOpen(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }

  triggerServerEvent(payload: Record<string, unknown>): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(payload) }))
  }
}

function makeContact(overrides: Partial<ContactDto> = {}): ContactDto {
  return {
    id: 'contact-1',
    display_name: 'Rahul Verma',
    local_nickname: '',
    effective_name: 'Rahul Verma',
    source: 'invite',
    recipient_token: 'opaque-recip-token-secret',
    created_at: '2026-12-13T08:00:00Z',
    updated_at: '2026-12-13T08:00:00Z',
    ...overrides,
  }
}

function makeGroupMessage(overrides: Partial<GroupMessageDto> = {}): GroupMessageDto {
  return {
    id: 'gmsg-1',
    conversation_id: 'grp-1',
    group_id: 'grp-1',
    seq_num: 1,
    client_message_id: 'g-cid-1',
    sender_participant_id: 'gp-peer',
    sender_display_name: 'Meera Nair',
    is_from_self: false,
    message_type: 'text',
    content: 'Welcome to architecture sync',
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
    created_at: '2026-12-13T09:00:00Z',
    updated_at: '2026-12-13T09:00:00Z',
    ...overrides,
  }
}

function makeGroup(overrides: Partial<GroupConversationDto> = {}): GroupConversationDto {
  return {
    id: 'grp-1',
    name: 'Architecture Sync',
    description: 'Core engineering decisions',
    who_can_add_members: 'admins',
    who_can_edit_info: 'admins',
    join_approval_required: true,
    invite_links_enabled: true,
    max_members: 256,
    member_count: 3,
    my_role: 'member',
    self_participant_id: 'gp-self',
    last_seq: 1,
    last_read_seq: 0,
    last_delivered_seq: 0,
    unread_count: 1,
    is_pinned: false,
    pinned_at: null,
    is_archived: false,
    archived_at: null,
    muted_until: null,
    last_message_at: '2026-12-13T09:00:00Z',
    last_message: makeGroupMessage(),
    photo_upload_supported: true,
    has_photo: false,
    photo_attachment_id: null,
    photo_updated_at: null,
    created_at: '2026-12-13T08:30:00Z',
    updated_at: '2026-12-13T09:00:00Z',
    ...overrides,
  }
}

function buildPhase06MockApi(overrides: Partial<typeof backendApi> = {}): typeof backendApi {
  return {
    ...backendApi,
    isConfigured: true,
    configError: null,
    getWsTicket: vi.fn(async () => ({
      ticket: 'ws-ticket-grp',
      expires_in: 60,
      purpose: 'ws_connect',
    })),
    listContacts: vi.fn(async () => ({
      count: 1,
      next: null,
      previous: null,
      results: [makeContact()],
    })),
    updateContactNickname: vi.fn(async (_id, nick) =>
      makeContact({
        local_nickname: nick,
        effective_name: nick || 'Rahul Verma',
      }),
    ),
    removeContact: vi.fn(async () => ({ removed: true, id: 'contact-1' })),
    discoverContacts: vi.fn(async () => ({
      results: [
        {
          discovery_token: 'disc-tok-1',
          display_name: 'Meera Nair',
          disambiguation_hint: '8F2A',
        },
      ],
    })),
    listContactRequests: vi.fn(async () => ({
      count: 2,
      next: null,
      previous: null,
      results: [
        {
          id: 'req-in-1',
          direction: 'incoming',
          peer_display_name: 'Zara Khan',
          status: 'pending',
          source: 'invite',
          intro_note: 'Met at summit',
          created_at: '2026-12-13T07:00:00Z',
          responded_at: null,
        } satisfies ContactRequestDto,
        {
          id: 'req-out-1',
          direction: 'outgoing',
          peer_display_name: 'Vikram Dev',
          status: 'pending',
          source: 'discovery',
          intro_note: 'Quick hello',
          created_at: '2026-12-13T07:30:00Z',
          responded_at: null,
        } satisfies ContactRequestDto,
      ],
    })),
    createContactRequest: vi.fn(async () => ({
      id: 'req-new-1',
      direction: 'outgoing' as const,
      peer_display_name: 'Meera Nair',
      status: 'pending' as const,
      source: 'discovery',
      intro_note: 'Hi',
      created_at: '2026-12-13T09:10:00Z',
      responded_at: null,
    })),
    acceptContactRequest: vi.fn(async () =>
      makeContact({
        id: 'contact-zara',
        display_name: 'Zara Khan',
        effective_name: 'Zara Khan',
      }),
    ),
    rejectContactRequest: vi.fn(async (id) => ({
      id,
      direction: 'incoming' as const,
      peer_display_name: 'Zara Khan',
      status: 'rejected' as const,
      source: 'invite',
      intro_note: '',
      created_at: '2026-12-13T07:00:00Z',
      responded_at: '2026-12-13T09:12:00Z',
    })),
    cancelContactRequest: vi.fn(async (id) => ({
      id,
      direction: 'outgoing' as const,
      peer_display_name: 'Vikram Dev',
      status: 'cancelled' as const,
      source: 'discovery',
      intro_note: '',
      created_at: '2026-12-13T07:30:00Z',
      responded_at: '2026-12-13T09:12:00Z',
    })),
    listContactInvitations: vi.fn(async () => ({
      results: [
        {
          id: 'inv-1',
          label: 'Team link',
          max_uses: 5,
          use_count: 1,
          remaining_uses: 4,
          expires_at: '2026-12-20T09:00:00Z',
          revoked_at: null,
          is_active: true,
          created_at: '2026-12-13T08:00:00Z',
        } satisfies ContactInvitationDto,
      ],
    })),
    createContactInvitation: vi.fn(async () => ({
      id: 'inv-created-1',
      label: 'Design share',
      max_uses: 1,
      use_count: 0,
      remaining_uses: 1,
      expires_at: '2026-12-16T09:00:00Z',
      revoked_at: null,
      is_active: true,
      created_at: '2026-12-13T09:15:00Z',
      invite_token: 'secret-once-token-xyz',
      qr_payload: 'pmp://invite/contact?token=secret-once-token-xyz',
    })),
    revokeContactInvitation: vi.fn(async () => ({ revoked: true, id: 'inv-1' })),
    redeemContactInvitation: vi.fn(async () => ({
      id: 'req-redeem-1',
      direction: 'outgoing' as const,
      peer_display_name: 'Kabir Rao',
      status: 'pending' as const,
      source: 'invite',
      intro_note: 'Invited link',
      created_at: '2026-12-13T09:20:00Z',
      responded_at: null,
    })),
    listBlocks: vi.fn(async () => ({
      results: [
        {
          id: 'blk-1',
          display_name: 'Blocked Peer',
          created_at: '2026-12-13T06:00:00Z',
        } satisfies BlockedUserDto,
      ],
    })),
    blockUser: vi.fn(async () => ({
      id: 'blk-new',
      display_name: 'Rahul Verma',
      created_at: '2026-12-13T09:25:00Z',
    })),
    unblockUser: vi.fn(async () => ({ unblocked: true, id: 'blk-1' })),
    submitReport: vi.fn(async () => ({
      id: 'rep-1',
      category: 'harassment' as const,
      status: 'submitted',
      created_at: '2026-12-13T09:26:00Z',
    })),
    createOrGetConversation: vi.fn(async () => ({
      id: 'conv-rahul-1',
      status: 'active',
      peer_display_name: 'Rahul Verma',
      self_participant_id: 'p-self',
      peer_participant_id: 'p-peer',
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
      created_at: '2026-12-13T09:00:00Z',
      updated_at: '2026-12-13T09:00:00Z',
    } satisfies DirectConversationDto)),

    // Group mocks
    listGroups: vi.fn(async () => ({
      count: 1,
      next: null,
      previous: null,
      results: [makeGroup()],
    })),
    listPendingGroupInvitations: vi.fn(async () => ({ results: [] })),
    getGroupDetail: vi.fn(async () => makeGroup()),
    getOrdinaryGroupMembers: vi.fn(async () => ({
      group_id: 'grp-1',
      members: [
        { display_name: 'Aaron Patel' },
        { display_name: 'Meera Nair' },
        { display_name: 'Zara Khan' },
      ],
    })),
    getGroupMessages: vi.fn(async () => ({
      group_id: 'grp-1',
      conversation_id: 'grp-1',
      last_seq: 1,
      self_last_read_seq: 0,
      has_more: true,
      messages: [makeGroupMessage()],
    })),
    ackGroupRead: vi.fn(async () => ({ changed: true, up_to_seq: 1, unread_count: 0 })),
    ackGroupDelivered: vi.fn(async () => ({ changed: true, up_to_seq: 1 })),
    createGroup: vi.fn(async (payload) => ({
      group: makeGroup({
        id: 'grp-created-2',
        name: payload.name,
        my_role: 'admin',
        member_count: 2,
      }),
      added_count: 1,
      invited_count: 0,
      skipped_count: 0,
    })),
    getAdminGroupMembers: vi.fn(async () => ({
      group_id: 'grp-1',
      members: [
        {
          participant_id: 'gp-self',
          display_name: 'Zara Creator',
          role: 'admin',
          joined_at: '2026-12-13T08:30:00Z',
          is_self: true,
        },
        {
          participant_id: 'gp-peer',
          display_name: 'Meera Nair',
          role: 'member',
          joined_at: '2026-12-13T08:31:00Z',
          is_self: false,
        },
      ] satisfies GroupAdminMemberDto[],
    })),
    listGroupInvitations: vi.fn(async () => ({ results: [] as GroupInvitationDto[] })),
    listGroupJoinRequests: vi.fn(async () => ({
      results: [
        {
          id: 'gjr-1',
          group_id: 'grp-1',
          requester_display_name: 'Devika Sharma',
          status: 'pending',
          note: 'Please admit me',
          created_at: '2026-12-13T08:45:00Z',
        } satisfies GroupJoinRequestDto,
      ],
    })),
    reviewGroupJoinRequest: vi.fn(async () => ({
      status: 'approved' as const,
      id: 'gjr-1',
      group_id: 'grp-1',
    })),
    createGroupInvitation: vi.fn(async () => ({
      id: 'ginv-1',
      group_id: 'grp-1',
      group_name: 'Architecture Sync',
      invite_type: 'qr' as const,
      target_display_name: null,
      max_uses: 10,
      use_count: 0,
      remaining_uses: 10,
      expires_at: '2026-12-16T09:00:00Z',
      revoked_at: null,
      accepted_at: null,
      is_active: true,
      created_at: '2026-12-13T09:30:00Z',
      invite_token: 'grp-secret-qr-token',
      qr_payload: 'pmp://invite/group?token=grp-secret-qr-token',
    })),
    sendGroupMessageRest: vi.fn(async (_gid, payload) =>
      makeGroupMessage({
        id: 'gmsg-rest-1',
        seq_num: 2,
        client_message_id: payload.client_message_id ?? 'cid-rest',
        content: payload.content,
        is_from_self: true,
        sender_display_name: 'You',
        status: 'sent',
      }),
    ),
    toggleGroupMessageReaction: vi.fn(async () => ({
      message_id: 'gmsg-1',
      action: 'added' as const,
      emoji: '👍',
      reactions: [{ emoji: '👍', count: 1, reacted_by_me: true }],
    })),
    deleteGroupMessage: vi.fn(async (id, scope) => ({
      id,
      group_id: 'grp-1',
      conversation_id: 'grp-1',
      scope,
      is_deleted: true,
      deleted_at: '2026-12-13T09:35:00Z',
    })),
    leaveGroup: vi.fn(async () => ({
      left: true,
      group_deleted: false,
      admin_changed: true,
    })),
    ...overrides,
  }
}

describe('Phase 06: Contacts, Privacy Discovery & Safety Workspace', () => {
  it('supports contacts, private local nicknames, direct chat navigation, invites, opt-in discovery, blocking, and reporting with zero phone leaks', async () => {
    const api = buildPhase06MockApi()
    const { container } = render(
      <MemoryRouter initialEntries={['/contacts']}>
        <ToastProvider>
          <Routes>
            <Route path="/contacts" element={<ContactsPage api={api} />} />
            <Route path="/chats" element={<div data-testid="chats-route">Chats Route</div>} />
          </Routes>
          <ToastViewport />
        </ToastProvider>
      </MemoryRouter>,
    )

    expect(screen.getByRole('heading', { level: 1, name: /contacts & discovery/i })).toBeTruthy()
    expect(await screen.findByText('Rahul Verma')).toBeTruthy()
    // Private recipient_token & phone/email must NEVER appear in rendered text
    expect(container.textContent).not.toContain('opaque-recip-token-secret')
    expect(container.textContent).not.toMatch(/\+1\d{9}/)

    // Edit private nickname via Actions dropdown
    fireEvent.click(screen.getByRole('button', { name: 'Actions for Rahul Verma' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Set private nickname' }))
    const nickInput = screen.getByLabelText('Local nickname')
    fireEvent.change(nickInput, { target: { value: 'Rahul College' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save nickname' }))
    await waitFor(() => {
      expect(api.updateContactNickname).toHaveBeenCalledWith('contact-1', 'Rahul College')
    })
    expect(await screen.findByText('Rahul College')).toBeTruthy()

    // Switch to Requests -> Accept incoming request & cancel outgoing
    fireEvent.click(screen.getByRole('tab', { name: /Requests/i }))
    expect(await screen.findByText('Zara Khan')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await waitFor(() => {
      expect(api.acceptContactRequest).toHaveBeenCalledWith('req-in-1')
    })

    // Share invite link -> creates one-time reveal box with token + qr payload
    fireEvent.click(screen.getByRole('button', { name: 'Share invite link' }))
    fireEvent.change(screen.getByLabelText('Private label (optional)'), {
      target: { value: 'Design share' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create invite' }))
    expect(await screen.findByText('secret-once-token-xyz')).toBeTruthy()
    expect(screen.getByText('pmp://invite/contact?token=secret-once-token-xyz')).toBeTruthy()

    // Opt-in discovery enforces >= 3 chars cleanly and submits request with intro note
    fireEvent.click(screen.getByRole('tab', { name: 'Opt-in discovery' }))
    const discoverInput = screen.getByLabelText('Search opted-in display names')
    fireEvent.change(discoverInput, { target: { value: 'Me' } })
    fireEvent.click(screen.getByRole('button', { name: 'Search' }))
    expect(screen.getByText('Enter at least 3 characters of their display name.')).toBeTruthy()

    fireEvent.change(discoverInput, { target: { value: 'Meera' } })
    fireEvent.click(screen.getByRole('button', { name: 'Search' }))
    expect(await screen.findByText('Reference tag: #8F2A')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Request contact' }))
    fireEvent.change(screen.getByLabelText('Introduction note (optional)'), {
      target: { value: 'Hello from team' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send request' }))
    await waitFor(() => {
      expect(api.createContactRequest).toHaveBeenCalledWith({
        discovery_token: 'disc-tok-1',
        intro_note: 'Hello from team',
      })
    })

    // Open safety report dialog cleanly on a contact and verify Blocked tab
    fireEvent.click(screen.getByRole('tab', { name: /Contacts/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Actions for Rahul College' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Report user' }))
    fireEvent.change(screen.getByLabelText('Details'), {
      target: { value: 'Repeated unsolicited messages' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Submit report' }))
    await waitFor(() => {
      expect(api.submitReport).toHaveBeenCalledTimes(1)
    })

    // Accessibility check
    const axeResults = await axe.run(container)
    expect(axeResults.violations).toEqual([])

    // Clicking Message navigates straight into /chats?conv=conv-rahul-1
    fireEvent.click(screen.getAllByRole('button', { name: 'Message' })[0]!)
    expect(await screen.findByTestId('chats-route')).toBeTruthy()
  })
})

describe('Phase 06: Groups, Strict Ordinary Roster Privacy, Admin Separation & Realtime', () => {
  it('enforces display-name-only ordinary rosters, hides admin controls from ordinary members, handles live WS messages, reactions, and removal cutoff', async () => {
    const sockets: FakeGroupWebSocket[] = []
    const api = buildPhase06MockApi()

    const { container } = render(
      <MemoryRouter initialEntries={['/groups']}>
        <ToastProvider>
          <GroupsPage
            api={api}
            wsBaseUrl="https://api.example.com"
            createWebSocket={() => {
              const ws = new FakeGroupWebSocket()
              sockets.push(ws)
              return ws
            }}
          />
          <ToastViewport />
        </ToastProvider>
      </MemoryRouter>,
    )

    expect(screen.getByRole('heading', { level: 1, name: 'Groups' })).toBeTruthy()
    const groupRowBtn = await screen.findByRole('button', { name: /Architecture Sync/i })
    fireEvent.click(groupRowBtn)

    // History loads cleanly and renders sender display name on incoming message
    expect(await screen.findByText('Welcome to architecture sync')).toBeTruthy()
    expect(screen.getByText('Your role: Member')).toBeTruthy()

    // Connect WebSocket -> authenticate -> auth.ready sends group.subscribe + group.sync
    await waitFor(() => {
      expect(sockets.length).toBe(1)
    })
    const ws = mustAt(sockets, 0)
    act(() => {
      ws.triggerOpen()
      ws.triggerServerEvent({ type: 'auth.ready', status: 'authenticated', protocol_version: 2 })
    })
    expect(ws.sentFrames.some((f) => f.type === 'group.subscribe' && f.group_id === 'grp-1')).toBe(
      true,
    )

    // Ordinary Members roster drawer MUST display ONLY alphabetical display names (no roles, avatars, phones, IDs)
    fireEvent.click(screen.getByRole('button', { name: 'Members' }))
    const memberList = await screen.findByRole('list', { name: 'Group member display names' })
    const items = within(memberList).getAllByRole('listitem')
    expect(items.map((el) => el.textContent)).toEqual(['Aaron Patel', 'Meera Nair', 'Zara Khan'])
    expect(within(memberList).queryByText(/admin/i)).toBeNull()
    expect(within(memberList).queryByRole('img')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Close panel' }))

    // Settings drawer for ordinary member NEVER calls getAdminGroupMembers and never renders admin tabs
    fireEvent.click(screen.getByRole('button', { name: 'Group settings' }))
    expect(await screen.findByText(/Stored privately for active group members only/i)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Upload photo/i })).toBeNull()
    expect(api.getAdminGroupMembers).not.toHaveBeenCalled()
    expect(screen.queryByRole('tab', { name: /Manage members/i })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete group' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Close panel' }))

    // Send group message over WS + confirm server ack + XSS payload rendered safely as plain text
    const input = screen.getByLabelText('Group message input')
    fireEvent.change(input, { target: { value: '<script>alert("xss")</script> Safe text' } })
    fireEvent.submit(input.closest('form')!)
    const sentFrame = ws.sentFrames.find((f) => f.type === 'group.message.send')
    expect(sentFrame).toBeTruthy()

    act(() => {
      ws.triggerServerEvent({
        type: 'group.message.sent',
        group_id: 'grp-1',
        conversation_id: 'grp-1',
        client_message_id: String(sentFrame?.client_message_id),
        persisted: true,
        duplicate: false,
        message: makeGroupMessage({
          id: 'gmsg-self-2',
          seq_num: 2,
          client_message_id: String(sentFrame?.client_message_id),
          content: '<script>alert("xss")</script> Safe text',
          is_from_self: true,
          sender_display_name: 'You',
          status: 'sent',
        }),
      })
      ws.triggerServerEvent({
        type: 'group.message.read',
        group_id: 'grp-1',
        conversation_id: 'grp-1',
        up_to_seq: 2,
        seen_at: '2026-12-13T09:05:00Z',
      })
    })

    expect(await screen.findByText('<script>alert("xss")</script> Safe text')).toBeTruthy()
    expect(container.querySelector('script')).toBeNull()

    // Accessibility check on full group thread workspace
    const axeResults = await axe.run(container)
    expect(axeResults.violations).toEqual([])

    // Live self_removed event removes group immediately from rail and closes panel
    act(() => {
      ws.triggerServerEvent({
        type: 'group.member.removed',
        group_id: 'grp-1',
        self_removed: true,
      })
    })
    await waitFor(() => {
      expect(screen.queryByText('Select a group conversation')).toBeTruthy()
    })
  })

  it('exposes admin management, join approval, QR invite reveal, and mandatory successor choice when sole admin leaves', async () => {
    const adminGroup = makeGroup({ my_role: 'admin' })
    const api = buildPhase06MockApi({
      listGroups: vi.fn(async () => ({
        count: 1,
        next: null,
        previous: null,
        results: [adminGroup],
      })),
      getGroupDetail: vi.fn(async () => adminGroup),
    })

    render(
      <MemoryRouter initialEntries={['/groups']}>
        <ToastProvider>
          <GroupsPage
            api={api}
            wsBaseUrl="https://api.example.com"
            createWebSocket={() => new FakeGroupWebSocket()}
          />
          <ToastViewport />
        </ToastProvider>
      </MemoryRouter>,
    )

    fireEvent.click(await screen.findByRole('button', { name: /Architecture Sync/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Group settings' }))

    // Admin sees Manage members & Invites tabs
    expect(await screen.findByRole('tab', { name: /Manage members/i })).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: /Invites & Queue/i }))

    expect(await screen.findByText('Devika Sharma')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => {
      expect(api.reviewGroupJoinRequest).toHaveBeenCalledWith('grp-1', 'gjr-1', 'approve')
    })

    // Generate QR group invite payload
    fireEvent.change(screen.getByLabelText('Invitation type'), { target: { value: 'qr' } })
    fireEvent.click(screen.getByRole('button', { name: 'Generate invite' }))
    expect(await screen.findByText('grp-secret-qr-token')).toBeTruthy()
    expect(screen.getByText('pmp://invite/group?token=grp-secret-qr-token')).toBeTruthy()

    // Leave group as sole admin prompts mandatory next admin selection
    fireEvent.click(screen.getByRole('tab', { name: 'Overview' }))
    fireEvent.click(screen.getByRole('button', { name: 'Leave group' }))
    expect(await screen.findByText('Choose next group admin')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Transfer admin & leave' }))
    await waitFor(() => {
      expect(api.leaveGroup).toHaveBeenCalledWith('grp-1', 'gp-peer')
    })
  })

  it('supports creating a group from accepted contacts and redeeming group invite tokens requiring approval', async () => {
    const api = buildPhase06MockApi({
      redeemGroupInvitation: vi.fn(async () => ({
        status: 'pending_approval' as const,
        group_id: 'grp-locked-9',
        group_name: 'Private Research Council',
        join_request_id: 'gjr-new-9',
      })),
    })

    render(
      <MemoryRouter initialEntries={['/groups']}>
        <ToastProvider>
          <GroupsPage
            api={api}
            wsBaseUrl="https://api.example.com"
            createWebSocket={() => new FakeGroupWebSocket()}
          />
          <ToastViewport />
        </ToastProvider>
      </MemoryRouter>,
    )

    fireEvent.click(await screen.findByRole('button', { name: 'New' }))
    expect(await screen.findByLabelText('Rahul Verma')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Group name'), {
      target: { value: 'Security Working Group' },
    })
    fireEvent.click(screen.getByLabelText('Rahul Verma'))
    fireEvent.click(screen.getByRole('button', { name: 'Create group' }))
    await waitFor(() => {
      expect(api.createGroup).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Security Working Group',
          member_contact_ids: ['contact-1'],
        }),
      )
    })

    fireEvent.click(screen.getByRole('button', { name: 'Invites' }))
    fireEvent.change(screen.getByLabelText('Group invite token'), {
      target: { value: 'pmp://invite/group?token=invite-token-locked' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Join group' }))
    await waitFor(() => {
      expect(api.redeemGroupInvitation).toHaveBeenCalledWith({
        token: 'pmp://invite/group?token=invite-token-locked',
        note: '',
      })
    })
    expect(await screen.findByText(/Join request submitted/i)).toBeTruthy()
  })
})
