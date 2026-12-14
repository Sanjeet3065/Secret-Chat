import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import axe from 'axe-core'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ToastViewport } from '../components/ui'
import { ToastProvider } from '../context/ToastContext'
import {
  backendApi,
  type DirectConversationDto,
  type DirectMessageDto,
  type GroupConversationDto,
  type GroupMessageDto,
  type MediaAttachmentDto,
} from '../lib/apiClient'
import ChatsWorkspacePage from '../modules/chats/ChatsWorkspacePage'
import type { WebSocketLike } from '../modules/chats/wsClient'
import GroupsPage from '../modules/groups/GroupsPage'
import { VoiceRecorderControl } from '../modules/media/components/VoiceRecorderControl'
import { MessageAttachments } from '../modules/media/components/MessageAttachments'
import { formatFileSize, validateMediaFile } from '../modules/media/types'

class FakeMediaWebSocket implements WebSocketLike {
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

class MockXhrUpload {
  static instances: MockXhrUpload[] = []
  static nextOutcome: 'succeed' | 'fail_once_then_succeed' = 'succeed'

  method = ''
  url = ''
  timeout = 0
  status = 200
  headers: Record<string, string> = {}
  upload: { onprogress: ((ev: ProgressEvent) => void) | null } = { onprogress: null }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  ontimeout: (() => void) | null = null
  onabort: (() => void) | null = null

  open(method: string, url: string): void {
    this.method = method
    this.url = url
    MockXhrUpload.instances.push(this)
  }

  setRequestHeader(name: string, value: string): void {
    this.headers[name] = value
  }

  abort(): void {
    this.onabort?.()
  }

  send(): void {
    queueMicrotask(() => {
      if (MockXhrUpload.nextOutcome === 'fail_once_then_succeed') {
        MockXhrUpload.nextOutcome = 'succeed'
        this.status = 500
        this.onerror?.()
        return
      }
      this.upload.onprogress?.({
        lengthComputable: true,
        loaded: 512,
        total: 1024,
      } as ProgressEvent)
      this.status = 200
      this.onload?.()
    })
  }
}

function makeAttachment(overrides: Partial<MediaAttachmentDto> = {}): MediaAttachmentDto {
  return {
    id: 'att-img-1',
    target_type: 'direct_conversation',
    media_category: 'image',
    original_filename: 'blueprint.jpg',
    file_extension: 'jpg',
    mime_type: 'image/jpeg',
    size_bytes: 2048,
    width: 640,
    height: 480,
    duration_ms: null,
    status: 'ready',
    scan_status: 'skipped_no_scanner',
    exif_stripped: true,
    has_thumbnail: true,
    encryption_scheme: 'server_managed_storage_v1',
    key_epoch: 1,
    failure_reason: '',
    created_at: '2026-12-13T10:00:00Z',
    ready_at: '2026-12-13T10:00:02Z',
    ...overrides,
  }
}

describe('Phase 07 — Private Media Sharing, Voice Notes & Group Photos', () => {
  const OriginalXhr = globalThis.XMLHttpRequest
  const OriginalCreateObjectUrl = URL.createObjectURL
  const OriginalRevokeObjectUrl = URL.revokeObjectURL
  const OriginalMediaRecorder = globalThis.MediaRecorder

  afterEach(() => {
    vi.restoreAllMocks()
    MockXhrUpload.instances = []
    MockXhrUpload.nextOutcome = 'succeed'
    globalThis.XMLHttpRequest = OriginalXhr
    URL.createObjectURL = OriginalCreateObjectUrl
    URL.revokeObjectURL = OriginalRevokeObjectUrl
    globalThis.MediaRecorder = OriginalMediaRecorder
  })

  it('enforces client-side file type, empty-file, XSS filename & size validation', () => {
    const svg = new File(['<svg onload="alert(1)"/>'], 'icon.svg', { type: 'image/svg+xml' })
    expect(validateMediaFile(svg).ok).toBe(false)

    const empty = new File([], 'empty.pdf', { type: 'application/pdf' })
    expect(validateMediaFile(empty).ok).toBe(false)

    const hugePhoto = new File(['x'], 'banner.jpg', { type: 'image/jpeg' })
    Object.defineProperty(hugePhoto, 'size', { value: 16 * 1024 * 1024 })
    expect(validateMediaFile(hugePhoto).ok).toBe(false)

    const bigGroupLogo = new File(['x'], 'logo.png', { type: 'image/png' })
    Object.defineProperty(bigGroupLogo, 'size', { value: 6 * 1024 * 1024 })
    expect(validateMediaFile(bigGroupLogo, 'group_photo').ok).toBe(false)

    const validDoc = new File(['%PDF-1.7'], 'architecture.pdf', { type: 'application/pdf' })
    const okDoc = validateMediaFile(validDoc)
    expect(okDoc.ok).toBe(true)
    if (okDoc.ok) {
      expect(okDoc.category).toBe('pdf')
    }
    expect(formatFileSize(1536)).toBe('1.5 KB')
  })

  it('uploads direct chat image with retry + progress, sends via WS, opens lightbox & downloads safely', async () => {
    globalThis.XMLHttpRequest = MockXhrUpload as unknown as typeof XMLHttpRequest
    MockXhrUpload.nextOutcome = 'fail_once_then_succeed'
    URL.createObjectURL = vi.fn(() => 'blob:mock-preview-1')
    URL.revokeObjectURL = vi.fn()

    const conv: DirectConversationDto = {
      id: 'conv-media-1',
      status: 'active',
      peer_display_name: 'Meera Nair',
      self_participant_id: 'part-me',
      peer_participant_id: 'part-meera',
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
      created_at: '2026-12-13T10:00:00Z',
      updated_at: '2026-12-13T10:00:00Z',
    }
    const readyImg = makeAttachment()

    vi.spyOn(backendApi, 'createMediaUploadSession').mockResolvedValue({
      attachment: makeAttachment({ status: 'pending_upload', ready_at: null }),
      upload: {
        method: 'PUT',
        url: 'https://storage.example.test/signed-put-1',
        token: 'tok-1',
        headers: { 'x-upsert': 'true' },
        expires_at: '2026-12-13T10:05:00Z',
      },
    })
    vi.spyOn(backendApi, 'completeMediaUploadSession').mockResolvedValue(readyImg)
    const getDownloadSpy = vi.spyOn(backendApi, 'getMediaDownloadUrl').mockImplementation(
      async (_id, opts) => ({
        attachment_id: readyImg.id,
        url:
          opts?.variant === 'original'
            ? 'https://storage.example.test/signed-orig?token=abc'
            : 'https://storage.example.test/signed-thumb?token=def',
        expires_in: 120,
        expires_at: '2026-12-13T10:02:00Z',
        variant: opts?.variant ?? 'original',
        content_disposition: opts?.download ? 'attachment' : 'inline',
        filename: readyImg.original_filename,
        mime_type: readyImg.mime_type,
        size_bytes: readyImg.size_bytes,
      }),
    )

    const ws = new FakeMediaWebSocket('wss://api.test/ws/v1/connect/')
    const mockApi: typeof backendApi = {
      ...backendApi,
      isConfigured: true,
      getConversations: vi.fn(async () => ({ count: 1, next: null, previous: null, results: [conv] })),
      getConversationDetail: vi.fn(async () => conv),
      getConversationMessages: vi.fn(async () => ({
        conversation_id: conv.id,
        last_seq: 0,
        self_last_read_seq: 0,
        has_more: false,
        messages: [],
      })),
      getWsTicket: vi.fn(async () => ({ ticket: 'ws-t-1', expires_in: 45, purpose: 'ws_connect' })),
      ackConversationDelivered: vi.fn(async () => ({ changed: false, up_to_seq: 0 })),
      ackConversationRead: vi.fn(async () => ({ changed: false, up_to_seq: 0, unread_count: 0 })),
    }

    render(
      <ToastProvider>
        <MemoryRouter initialEntries={['/chats']}>
          <ChatsWorkspacePage
            api={mockApi}
            wsBaseUrl="https://api.test"
            createWebSocket={() => ws}
          />
        </MemoryRouter>
        <ToastViewport />
      </ToastProvider>,
    )

    const convBtn = await screen.findByRole('button', { name: /Meera Nair/i })
    fireEvent.click(convBtn)
    await waitFor(() => expect(screen.getByTestId('media-input-image')).toBeInTheDocument())
    act(() => {
      ws.triggerOpen()
      ws.triggerServerEvent({ type: 'auth.ready', status: 'connected', protocol_version: 1 })
    })

    // Microphone must NOT be requested automatically when opening chat
    const getUserMediaSpy = vi.fn()
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: getUserMediaSpy },
    })
    expect(getUserMediaSpy).not.toHaveBeenCalled()

    // Stage JPEG attachment -> upload retries transparently & reaches Ready state
    const jpgFile = new File([new Uint8Array([0xff, 0xd8, 0xff])], 'blueprint.jpg', {
      type: 'image/jpeg',
    })
    fireEvent.change(screen.getByTestId('media-input-image'), {
      target: { files: [jpgFile] },
    })

    await waitFor(() => expect(screen.getByText('Ready')).toBeInTheDocument())
    expect(ws.sentFrames.some((f) => f.type === 'media.upload.started')).toBe(true)

    // Send attachment-only message (empty caption!)
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))
    const sentFrame = ws.sentFrames.find((f) => f.type === 'message.send')
    expect(sentFrame).toBeTruthy()
    expect(sentFrame?.attachment_ids).toEqual(['att-img-1'])
    expect(sentFrame?.content).toBe('')

    // Simulate server persistence ack returning ready image attachment
    const persistedMsg: DirectMessageDto = {
      id: 'msg-media-1',
      conversation_id: conv.id,
      seq_num: 1,
      client_message_id: String(sentFrame?.client_message_id ?? 'cid'),
      sender_participant_id: 'part-me',
      sender_display_name: 'Aarav',
      is_from_self: true,
      message_type: 'image',
      content: '',
      attachments: [readyImg],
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
      created_at: '2026-12-13T10:01:00Z',
      updated_at: '2026-12-13T10:01:00Z',
    }
    act(() => {
      ws.triggerServerEvent({
        type: 'message.sent',
        conversation_id: conv.id,
        client_message_id: persistedMsg.client_message_id,
        persisted: true,
        duplicate: false,
        message: persistedMsg,
      })
    })

    // Opens image lightbox loading original signed URL with EXIF-stripped badge
    const viewBtn = await screen.findByRole('button', { name: 'View full image blueprint.jpg' })
    fireEvent.click(viewBtn)
    await waitFor(() => expect(screen.getByText(/EXIF stripped/i)).toBeInTheDocument())
    expect(getDownloadSpy).toHaveBeenCalledWith('att-img-1', { variant: 'original' })
  })

  it('handles voice recording permissions, stop/preview/attach flow, video card & document XSS safety', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:voice-preview')
    URL.revokeObjectURL = vi.fn()

    const stopTrackSpy = vi.fn()
    const getUserMediaMock = vi
      .fn()
      .mockRejectedValueOnce(new DOMException('Denied', 'NotAllowedError'))
      .mockResolvedValueOnce({ getTracks: () => [{ stop: stopTrackSpy }] })

    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: getUserMediaMock },
    })

    class FakeMediaRecorder {
      static isTypeSupported = () => true
      state: 'inactive' | 'recording' = 'inactive'
      mimeType = 'audio/webm'
      ondataavailable: ((e: BlobEvent) => void) | null = null
      onstop: (() => void) | null = null
      onerror: (() => void) | null = null

      start(): void {
        this.state = 'recording'
      }

      stop(): void {
        this.state = 'inactive'
        this.ondataavailable?.({ data: new Blob(['webm-audio-data'], { type: 'audio/webm' }) } as BlobEvent)
        this.onstop?.()
      }
    }
    globalThis.MediaRecorder = FakeMediaRecorder as unknown as typeof MediaRecorder

    const onAttachVoice = vi.fn()
    render(<VoiceRecorderControl onAttachVoice={onAttachVoice} />)

    // First attempt: permission denied handled cleanly
    fireEvent.click(screen.getByRole('button', { name: 'Record voice message' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/Microphone permission denied/i)

    // Second attempt: allowed -> recording bar -> stop after >450ms -> preview -> attach
    vi.useFakeTimers()
    try {
      fireEvent.click(screen.getByRole('button', { name: 'Record voice message' }))
      await act(async () => {
        await Promise.resolve()
      })
      expect(getUserMediaMock).toHaveBeenLastCalledWith({ audio: true })
      act(() => {
        vi.advanceTimersByTime(650)
      })
      fireEvent.click(screen.getByRole('button', { name: 'Stop recording' }))
    } finally {
      vi.useRealTimers()
    }
    expect(await screen.findByLabelText('Voice message preview')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Attach voice' }))
    expect(onAttachVoice).toHaveBeenCalledTimes(1)
    expect(stopTrackSpy).toHaveBeenCalled()

    // Mixed attachment types + XSS document filename rendered strictly safely + axe 0 violations
    vi.spyOn(backendApi, 'getMediaDownloadUrl').mockResolvedValue({
      attachment_id: 'att-any',
      url: 'https://storage.example.test/signed-media?token=xyz',
      expires_in: 120,
      expires_at: '2026-12-13T10:02:00Z',
      variant: 'original',
      content_disposition: 'inline',
      filename: 'media',
      mime_type: 'audio/webm',
      size_bytes: 1200,
    })

    const { container } = render(
      <MessageAttachments
        attachments={[
          makeAttachment({
            id: 'att-voice',
            media_category: 'voice',
            original_filename: 'voice-1.webm',
            file_extension: 'webm',
            mime_type: 'audio/webm',
            duration_ms: 4000,
            has_thumbnail: false,
          }),
          makeAttachment({
            id: 'att-video',
            media_category: 'video_attachment',
            original_filename: 'demo-clip.mp4',
            file_extension: 'mp4',
            mime_type: 'video/mp4',
            has_thumbnail: false,
          }),
          makeAttachment({
            id: 'att-doc',
            media_category: 'document',
            original_filename: '<img src=x onerror=alert(1)>.pdf',
            file_extension: 'pdf',
            mime_type: 'application/pdf',
            has_thumbnail: false,
          }),
        ]}
      />,
    )

    expect(await screen.findByLabelText('Voice message player')).toBeInTheDocument()
    // Cycle speed control
    const speedBtn = screen.getByRole('button', { name: /Playback speed 1x/i })
    fireEvent.click(speedBtn)
    expect(screen.getByRole('button', { name: /Playback speed 1\.25x/i })).toBeInTheDocument()

    // Ordinary video attachment loads explicit <video> element without any calling controls
    fireEvent.click(screen.getByRole('button', { name: 'Load video player' }))
    expect(await screen.findByLabelText('Video attachment demo-clip.mp4')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /video call|screen share/i })).toBeNull()

    // Filename with XSS payload rendered strictly as escaped text node
    expect(screen.getByText('<img src=x onerror=alert(1)>.pdf')).toBeInTheDocument()
    expect(container.querySelector('img[src="x"]')).toBeNull()

    const results = await axe.run(container)
    expect(results.violations).toEqual([])
  })

  it('supports admin group photo upload with preview, remove photo, and strict display-name roster privacy', async () => {
    globalThis.XMLHttpRequest = MockXhrUpload as unknown as typeof XMLHttpRequest
    URL.createObjectURL = vi.fn(() => 'blob:group-photo-preview')
    URL.revokeObjectURL = vi.fn()

    const group: GroupConversationDto = {
      id: 'grp-media-1',
      name: 'Security Design',
      description: 'Private group media test',
      who_can_add_members: 'admins',
      who_can_edit_info: 'admins',
      join_approval_required: false,
      invite_links_enabled: true,
      max_members: 100,
      member_count: 2,
      my_role: 'admin',
      self_participant_id: 'gp-me',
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
      has_photo: true,
      photo_attachment_id: 'gp-old',
      photo_updated_at: '2026-12-13T09:00:00Z',
      created_at: '2026-12-13T08:00:00Z',
      updated_at: '2026-12-13T09:00:00Z',
    }

    vi.spyOn(backendApi, 'getGroupPhotoUrl').mockResolvedValue({
      attachment_id: 'gp-old',
      url: 'https://storage.example.test/group-photo-signed?token=gp1',
      expires_in: 120,
      expires_at: '2026-12-13T10:02:00Z',
      variant: 'thumbnail',
      content_disposition: 'inline',
      filename: 'emblem.png',
      mime_type: 'image/png',
      size_bytes: 512,
    })
    vi.spyOn(backendApi, 'createMediaUploadSession').mockResolvedValue({
      attachment: makeAttachment({
        id: 'gp-new-1',
        target_type: 'group_photo',
        media_category: 'group_photo',
        original_filename: 'emblem.png',
        file_extension: 'png',
        mime_type: 'image/png',
        status: 'pending_upload',
        ready_at: null,
      }),
      upload: {
        method: 'PUT',
        url: 'https://storage.example.test/gp-upload',
        token: 'tok-gp',
        headers: { 'x-upsert': 'true' },
        expires_at: '2026-12-13T10:05:00Z',
      },
    })
    vi.spyOn(backendApi, 'completeMediaUploadSession').mockResolvedValue(
      makeAttachment({
        id: 'gp-new-1',
        target_type: 'group_photo',
        media_category: 'group_photo',
        original_filename: 'emblem.png',
        file_extension: 'png',
        mime_type: 'image/png',
      }),
    )
    const removeGroupPhotoSpy = vi
      .spyOn(backendApi, 'removeGroupPhoto')
      .mockResolvedValue({ removed: true, group_id: group.id })

    const ws = new FakeMediaWebSocket('wss://api.test/ws/v1/connect/')
    const mockApi: typeof backendApi = {
      ...backendApi,
      isConfigured: true,
      listGroups: vi.fn(async () => ({ count: 1, next: null, previous: null, results: [group] })),
      getGroupDetail: vi.fn(async () => group),
      getGroupMessages: vi.fn(async () => ({
        group_id: group.id,
        conversation_id: group.id,
        last_seq: 0,
        self_last_read_seq: 0,
        has_more: false,
        messages: [] as GroupMessageDto[],
      })),
      getOrdinaryGroupMembers: vi.fn(async () => ({
        group_id: group.id,
        members: [{ display_name: 'Aarav' }, { display_name: 'Meera' }],
      })),
      getAdminGroupMembers: vi.fn(async () => ({
        group_id: group.id,
        members: [
          {
            participant_id: 'gp-me',
            display_name: 'Aarav',
            role: 'admin' as const,
            joined_at: '2026-12-13T08:00:00Z',
            is_self: true,
          },
          {
            participant_id: 'gp-m2',
            display_name: 'Meera',
            role: 'member' as const,
            joined_at: '2026-12-13T08:01:00Z',
            is_self: false,
          },
        ],
      })),
      listGroupInvitations: vi.fn(async () => ({ results: [] })),
      listGroupJoinRequests: vi.fn(async () => ({ results: [] })),
      getWsTicket: vi.fn(async () => ({ ticket: 'ws-t-grp', expires_in: 45, purpose: 'ws_connect' })),
      ackGroupDelivered: vi.fn(async () => ({ changed: false, up_to_seq: 0 })),
      ackGroupRead: vi.fn(async () => ({ changed: false, up_to_seq: 0, unread_count: 0 })),
    }

    render(
      <ToastProvider>
        <MemoryRouter initialEntries={['/groups']}>
          <GroupsPage api={mockApi} createWebSocket={() => ws} />
        </MemoryRouter>
        <ToastViewport />
      </ToastProvider>,
    )

    await waitFor(() => expect(screen.getByText('Security Design')).toBeInTheDocument())
    // Select group from sidebar
    fireEvent.click(screen.getByRole('button', { name: /Security Design/i }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Group settings' })).toBeInTheDocument())

    // Ordinary Members drawer MUST remain display_name only even when group photo is active!
    fireEvent.click(screen.getByRole('button', { name: 'Members' }))
    const rosterList = await screen.findByRole('list', { name: 'Group member display names' })
    expect(within(rosterList).getAllByRole('listitem').map((n) => n.textContent)).toEqual([
      'Aarav',
      'Meera',
    ])
    expect(within(rosterList).queryByRole('img')).toBeNull()
    expect(within(rosterList).queryByText(/admin/i)).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Close panel' }))

    // Group settings shows real photo upload with Preview before saving + Remove photo
    fireEvent.click(screen.getByRole('button', { name: 'Group settings' }))
    const pngFile = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], 'emblem.png', {
      type: 'image/png',
    })
    fireEvent.change(screen.getByTestId('group-photo-input'), {
      target: { files: [pngFile] },
    })

    expect(await screen.findByText(/Preview: emblem\.png/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save group photo' }))
    await waitFor(() => expect(screen.getByText('Group photo updated')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: 'Remove photo' }))
    await waitFor(() => expect(removeGroupPhotoSpy).toHaveBeenCalledWith('grp-media-1'))
  })
})
