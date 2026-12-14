import { useEffect, useId, useState, type FormEvent } from 'react'
import {
  Ban,
  Check,
  KeyRound,
  Link2,
  MessageSquare,
  MoreVertical,
  Pencil,
  Plus,
  Search,
  Shield,
  ShieldAlert,
  Trash2,
  UserPlus,
  Users,
  X,
} from 'lucide-react'
import { useNavigate } from 'react-router'
import {
  Avatar,
  Badge,
  Button,
  ConfirmationDialog,
  Dialog,
  DropdownMenu,
  EmptyState,
  ErrorState,
  IconButton,
  Input,
  ListRowSkeleton,
  SearchField,
  Tabs,
} from '../../components/ui'
import { useToast } from '../../hooks/useAppContexts'
import {
  ApiClientError,
  backendApi,
  type BlockedUserDto,
  type ContactDto,
  type ContactInvitationDto,
  type ContactRequestDto,
  type DiscoverableUserDto,
  type ReportCategory,
  type SafetyTargetType,
} from '../../lib/apiClient'
import { getApiErrorMessage } from '../chats/utils'
import { InviteTokenRevealBox, ReportUserDialog } from './components/SafetyDialogs'
import { formatShortDate, type ContactsTabId } from './types'

export interface ContactsPageProps {
  api?: typeof backendApi
}

export default function ContactsPage({ api = backendApi }: ContactsPageProps = {}) {
  const navigate = useNavigate()
  const { showToast } = useToast()
  const isConfigured = api.isConfigured

  const [activeTab, setActiveTab] = useState<ContactsTabId>('contacts')
  const [contactSearch, setContactSearch] = useState('')
  const [contacts, setContacts] = useState<ContactDto[]>([])
  const [requests, setRequests] = useState<ContactRequestDto[]>([])
  const [invitations, setInvitations] = useState<ContactInvitationDto[]>([])
  const [blocks, setBlocks] = useState<BlockedUserDto[]>([])

  const [loading, setLoading] = useState(() => isConfigured)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  // Opt-in discovery search state
  const [discoverQuery, setDiscoverQuery] = useState('')
  const [discoverResults, setDiscoverResults] = useState<DiscoverableUserDto[]>([])
  const [discoverLoading, setDiscoverLoading] = useState(false)
  const [discoverError, setDiscoverError] = useState<string | null>(null)
  const [discoverTarget, setDiscoverTarget] = useState<DiscoverableUserDto | null>(null)
  const [discoverNote, setDiscoverNote] = useState('')
  const [discoverSubmitting, setDiscoverSubmitting] = useState(false)

  // Invitation create & single-reveal state
  const [createInviteOpen, setCreateInviteOpen] = useState(false)
  const [inviteLabel, setInviteLabel] = useState('')
  const [inviteMaxUses, setInviteMaxUses] = useState('1')
  const [inviteExpiryHours, setInviteExpiryHours] = useState('72')
  const [inviteCreating, setInviteCreating] = useState(false)
  const [revealedInvite, setRevealedInvite] = useState<ContactInvitationDto | null>(null)

  // Redeem invitation token state
  const [redeemOpen, setRedeemOpen] = useState(false)
  const [redeemToken, setRedeemToken] = useState('')
  const [redeemNote, setRedeemNote] = useState('')
  const [redeemSubmitting, setRedeemSubmitting] = useState(false)
  const [redeemError, setRedeemError] = useState<string | null>(null)

  // Private nickname editor
  const [nicknameTarget, setNicknameTarget] = useState<ContactDto | null>(null)
  const [nicknameDraft, setNicknameDraft] = useState('')
  const [nicknameSaving, setNicknameSaving] = useState(false)

  // Confirm actions: remove contact / block user / unblock
  const [removeTarget, setRemoveTarget] = useState<ContactDto | null>(null)
  const [blockTarget, setBlockTarget] = useState<{
    displayName: string
    targetType: SafetyTargetType
    targetId: string
  } | null>(null)
  const [confirmBusy, setConfirmBusy] = useState(false)

  // Report modal state
  const [reportTarget, setReportTarget] = useState<{
    displayName: string
    targetType: SafetyTargetType
    targetId: string
  } | null>(null)

  const [openingChatForId, setOpeningChatForId] = useState<string | null>(null)
  const [requestBusyId, setRequestBusyId] = useState<string | null>(null)

  const inviteLabelId = useId()
  const inviteMaxUsesId = useId()
  const inviteExpiryId = useId()
  const nicknameInputId = useId()
  const redeemTokenId = useId()
  const redeemNoteId = useId()
  const discoverNoteId = useId()

  useEffect(() => {
    if (!isConfigured) return
    const controller = new AbortController()
    let active = true
    Promise.all([
      api.listContacts(contactSearch || undefined, controller.signal),
      api.listContactRequests({ direction: 'all', status: 'all' }, controller.signal),
      api.listContactInvitations(controller.signal),
      api.listBlocks(controller.signal),
    ])
      .then(([cRes, rRes, iRes, bRes]) => {
        if (!active || controller.signal.aborted) return
        setContacts(cRes.results)
        setRequests(rRes.results)
        setInvitations(iRes.results)
        setBlocks(bRes.results)
        setLoadError(null)
      })
      .catch((err: unknown) => {
        if (
          !active ||
          controller.signal.aborted ||
          (err instanceof ApiClientError && err.kind === 'aborted')
        ) {
          return
        }
        setLoadError(getApiErrorMessage(err, 'Unable to load contacts and invitations right now.'))
      })
      .finally(() => {
        if (active && !controller.signal.aborted) setLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [api, contactSearch, isConfigured, reloadNonce])

  const incomingPending = requests.filter(
    (r) => r.direction === 'incoming' && r.status === 'pending',
  )
  const outgoingPending = requests.filter(
    (r) => r.direction === 'outgoing' && r.status === 'pending',
  )

  const handleOpenDirectChat = async (contact: ContactDto) => {
    setOpeningChatForId(contact.id)
    try {
      const conv = await api.createOrGetConversation(contact.recipient_token)
      navigate(`/chats?conv=${encodeURIComponent(conv.id)}`)
    } catch (err: unknown) {
      showToast({
        title: 'Unable to open chat',
        description: getApiErrorMessage(err, 'Could not start conversation with this contact.'),
        variant: 'danger',
      })
    } finally {
      setOpeningChatForId(null)
    }
  }

  const handleSaveNickname = async (e: FormEvent) => {
    e.preventDefault()
    if (!nicknameTarget) return
    setNicknameSaving(true)
    try {
      const updated = await api.updateContactNickname(nicknameTarget.id, nicknameDraft.trim())
      setContacts((prev) => prev.map((c) => (c.id === updated.id ? updated : c)))
      setNicknameTarget(null)
      showToast({
        title: updated.local_nickname ? 'Private nickname updated' : 'Nickname cleared',
        description: 'Only you see this local label.',
        variant: 'success',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Nickname update failed',
        description: getApiErrorMessage(err, 'Could not save nickname.'),
        variant: 'danger',
      })
    } finally {
      setNicknameSaving(false)
    }
  }

  const handleConfirmRemoveContact = async () => {
    if (!removeTarget) return
    setConfirmBusy(true)
    try {
      await api.removeContact(removeTarget.id)
      setContacts((prev) => prev.filter((c) => c.id !== removeTarget.id))
      setRemoveTarget(null)
      showToast({ title: 'Contact removed', variant: 'info' })
    } catch (err: unknown) {
      showToast({
        title: 'Failed to remove contact',
        description: getApiErrorMessage(err, 'Could not remove contact right now.'),
        variant: 'danger',
      })
    } finally {
      setConfirmBusy(false)
    }
  }

  const handleConfirmBlock = async () => {
    if (!blockTarget) return
    setConfirmBusy(true)
    try {
      const created = await api.blockUser({
        target_type: blockTarget.targetType,
        target_id: blockTarget.targetId,
      })
      setBlocks((prev) => [created, ...prev])
      setBlockTarget(null)
      setReloadNonce((n) => n + 1)
      showToast({
        title: 'User blocked',
        description: 'Contact links and new requests are now blocked.',
        variant: 'info',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Unable to block user',
        description: getApiErrorMessage(err, 'Could not update block list.'),
        variant: 'danger',
      })
    } finally {
      setConfirmBusy(false)
    }
  }

  const handleUnblock = async (blockId: string) => {
    try {
      await api.unblockUser(blockId)
      setBlocks((prev) => prev.filter((b) => b.id !== blockId))
      showToast({ title: 'User unblocked', variant: 'info' })
    } catch (err: unknown) {
      showToast({
        title: 'Unable to unblock',
        description: getApiErrorMessage(err, 'Please try again.'),
        variant: 'danger',
      })
    }
  }

  const handleRequestAction = async (
    requestId: string,
    action: 'accept' | 'reject' | 'cancel',
  ) => {
    setRequestBusyId(requestId)
    try {
      if (action === 'accept') {
        const contact = await api.acceptContactRequest(requestId)
        setContacts((prev) => [contact, ...prev.filter((c) => c.id !== contact.id)])
        setRequests((prev) =>
          prev.map((r) => (r.id === requestId ? { ...r, status: 'accepted' } : r)),
        )
        showToast({
          title: `${contact.effective_name} added to contacts`,
          variant: 'success',
        })
      } else if (action === 'reject') {
        const updated = await api.rejectContactRequest(requestId)
        setRequests((prev) => prev.map((r) => (r.id === requestId ? updated : r)))
        showToast({ title: 'Request declined', variant: 'info' })
      } else {
        const updated = await api.cancelContactRequest(requestId)
        setRequests((prev) => prev.map((r) => (r.id === requestId ? updated : r)))
        showToast({ title: 'Outgoing request cancelled', variant: 'info' })
      }
    } catch (err: unknown) {
      showToast({
        title: 'Request action failed',
        description: getApiErrorMessage(err, 'Could not process this request.'),
        variant: 'danger',
      })
    } finally {
      setRequestBusyId(null)
    }
  }

  const handleCreateInvitation = async (e: FormEvent) => {
    e.preventDefault()
    setInviteCreating(true)
    try {
      const parsedMax = inviteMaxUses.trim() === '' ? null : Number(inviteMaxUses)
      const parsedHours = Number(inviteExpiryHours) || 72
      const created = await api.createContactInvitation({
        label: inviteLabel.trim(),
        max_uses: parsedMax,
        expires_in_hours: parsedHours,
      })
      setInvitations((prev) => [created, ...prev])
      setRevealedInvite(created)
      setInviteLabel('')
      setCreateInviteOpen(false)
      setActiveTab('invitations')
      showToast({
        title: 'Invitation link created',
        description: 'Copy the token or QR payload now; it is only displayed once.',
        variant: 'success',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Could not create invitation',
        description: getApiErrorMessage(err, 'Invalid invitation options.'),
        variant: 'danger',
      })
    } finally {
      setInviteCreating(false)
    }
  }

  const handleRevokeInvitation = async (invitationId: string) => {
    try {
      await api.revokeContactInvitation(invitationId)
      setInvitations((prev) =>
        prev.map((inv) =>
          inv.id === invitationId
            ? { ...inv, is_active: false, revoked_at: new Date().toISOString() }
            : inv,
        ),
      )
      showToast({ title: 'Invitation revoked', variant: 'info' })
    } catch (err: unknown) {
      showToast({
        title: 'Failed to revoke invitation',
        description: getApiErrorMessage(err, 'Could not revoke invitation.'),
        variant: 'danger',
      })
    }
  }

  const handleRedeemSubmit = async (e: FormEvent) => {
    e.preventDefault()
    const cleaned = redeemToken.trim()
    if (!cleaned) {
      setRedeemError('Paste a contact invitation token or QR link payload.')
      return
    }
    setRedeemSubmitting(true)
    setRedeemError(null)
    try {
      const createdReq = await api.redeemContactInvitation(cleaned, redeemNote.trim())
      setRequests((prev) => [createdReq, ...prev])
      setRedeemToken('')
      setRedeemNote('')
      setRedeemOpen(false)
      setActiveTab('requests')
      showToast({
        title: 'Contact request sent',
        description: `Waiting for ${createdReq.peer_display_name} to accept.`,
        variant: 'success',
      })
    } catch (err: unknown) {
      setRedeemError(getApiErrorMessage(err, 'Invalid or expired invitation token.'))
    } finally {
      setRedeemSubmitting(false)
    }
  }

  const handleDiscoverSubmit = async (e: FormEvent) => {
    e.preventDefault()
    const trimmed = discoverQuery.trim()
    if (trimmed.length < 3) {
      setDiscoverError('Enter at least 3 characters of their display name.')
      return
    }
    setDiscoverLoading(true)
    setDiscoverError(null)
    try {
      const res = await api.discoverContacts(trimmed)
      setDiscoverResults(res.results)
    } catch (err: unknown) {
      setDiscoverError(getApiErrorMessage(err, 'Discovery search is currently unavailable.'))
    } finally {
      setDiscoverLoading(false)
    }
  }

  const handleSendDiscoveryRequest = async (e: FormEvent) => {
    e.preventDefault()
    if (!discoverTarget) return
    setDiscoverSubmitting(true)
    try {
      const created = await api.createContactRequest({
        discovery_token: discoverTarget.discovery_token,
        intro_note: discoverNote.trim(),
      })
      setRequests((prev) => [created, ...prev])
      setDiscoverTarget(null)
      setDiscoverNote('')
      setActiveTab('requests')
      showToast({
        title: 'Request sent',
        description: `Sent contact request to ${discoverTarget.display_name}.`,
        variant: 'success',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Could not send request',
        description: getApiErrorMessage(err, 'Request cannot be completed right now.'),
        variant: 'danger',
      })
    } finally {
      setDiscoverSubmitting(false)
    }
  }

  const handleSubmitReport = async (payload: {
    target_type: SafetyTargetType
    target_id: string
    group_id?: string
    category: ReportCategory
    description: string
  }) => {
    await api.submitReport(payload)
    showToast({
      title: 'Safety report submitted',
      description: 'Thank you. Moderation review happens confidentially.',
      variant: 'success',
    })
  }

  if (!isConfigured) {
    return (
      <div className="flex flex-1 flex-col bg-canvas p-4 sm:p-6 overflow-y-auto">
        <div className="mx-auto w-full max-w-4xl space-y-6">
          <div>
            <h1 className="text-xl font-semibold text-ink-primary tracking-tight">
              Contacts &amp; Discovery
            </h1>
            <p className="mt-1 text-sm text-ink-secondary">
              Consent-based contacts, revocable invitations, and privacy protection.
            </p>
          </div>
          <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-6">
            <EmptyState
              icon={<Shield className="h-5 w-5" aria-hidden="true" />}
              title="Backend connection required"
              description="Configure VITE_API_BASE_URL to enable encrypted contact requests, revocable invitations, private nicknames, and blocking controls."
            />
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="flex flex-1 flex-col bg-canvas overflow-y-auto">
      <div className="mx-auto w-full max-w-4xl px-4 py-5 sm:px-6 space-y-5">
        <header className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between border-b border-hairline pb-4">
          <div className="min-w-0">
            <h1 className="text-xl font-semibold text-ink-primary tracking-tight">
              Contacts &amp; Discovery
            </h1>
            <p className="mt-1 text-sm text-ink-secondary">
              Consent-based invitations and private local nicknames. Phone numbers stay private.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                setRedeemError(null)
                setRedeemOpen(true)
              }}
              leftIcon={<KeyRound className="h-4 w-4" aria-hidden="true" />}
            >
              Redeem invite
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => setCreateInviteOpen(true)}
              leftIcon={<Plus className="h-4 w-4" aria-hidden="true" />}
            >
              Share invite link
            </Button>
          </div>
        </header>

        <Tabs
          label="Contacts workspace sections"
          activeId={activeTab}
          onChange={(id) => setActiveTab(id as ContactsTabId)}
          items={[
            { id: 'contacts', label: 'Contacts', badge: contacts.length },
            {
              id: 'requests',
              label: 'Requests',
              badge: incomingPending.length > 0 ? incomingPending.length : undefined,
            },
            { id: 'invitations', label: 'Invites' },
            { id: 'discover', label: 'Opt-in discovery' },
            {
              id: 'blocked',
              label: 'Blocked',
              badge: blocks.length > 0 ? blocks.length : undefined,
            },
          ]}
        />

        {loadError && (
          <ErrorState
            title="Could not load contacts"
            message={loadError}
            onRetry={() => {
              setLoading(true)
              setReloadNonce((n) => n + 1)
            }}
          />
        )}

        {activeTab === 'contacts' && (
          <section aria-label="Accepted contacts" className="space-y-4">
            <SearchField
              label="Filter accepted contacts"
              placeholder="Search by name or local nickname"
              value={contactSearch}
              onChange={(value) => setContactSearch(value)}
              onClear={() => setContactSearch('')}
            />

            {loading ? (
              <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                <ListRowSkeleton />
                <ListRowSkeleton />
                <ListRowSkeleton />
              </div>
            ) : contacts.length === 0 ? (
              <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-6">
                <EmptyState
                  icon={<Users className="h-5 w-5" aria-hidden="true" />}
                  title={contactSearch.trim() ? 'No matching contacts' : 'No contacts yet'}
                  description={
                    contactSearch.trim()
                      ? 'Try another name or clear your search filter.'
                      : 'Create a revocable invite link or redeem an invite token from someone you trust.'
                  }
                  action={
                    !contactSearch.trim() ? (
                      <Button
                        size="sm"
                        variant="primary"
                        onClick={() => setCreateInviteOpen(true)}
                      >
                        Share invite link
                      </Button>
                    ) : undefined
                  }
                />
              </div>
            ) : (
              <ul className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                {contacts.map((contact) => (
                  <li
                    key={contact.id}
                    className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <Avatar displayName={contact.effective_name} size="md" />
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <p className="text-sm font-semibold text-ink-primary truncate">
                            {contact.effective_name}
                          </p>
                          <Badge variant="neutral">
                            {contact.source === 'discovery' ? 'Discovery' : 'Invite'}
                          </Badge>
                        </div>
                        {contact.local_nickname ? (
                          <p className="text-xs text-ink-secondary truncate">
                            Display name: {contact.display_name} · Added{' '}
                            {formatShortDate(contact.created_at)}
                          </p>
                        ) : (
                          <p className="text-xs text-ink-muted">
                            Connected {formatShortDate(contact.created_at)}
                          </p>
                        )}
                      </div>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <Button
                        size="sm"
                        variant="secondary"
                        loading={openingChatForId === contact.id}
                        onClick={() => void handleOpenDirectChat(contact)}
                        leftIcon={<MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />}
                      >
                        Message
                      </Button>
                      <DropdownMenu
                        label={`Actions for ${contact.effective_name}`}
                        align="right"
                        trigger={(triggerProps) => (
                          <IconButton
                            {...triggerProps}
                            label={`Actions for ${contact.effective_name}`}
                            size="sm"
                            icon={<MoreVertical className="h-4 w-4" aria-hidden="true" />}
                          />
                        )}
                        items={[
                          {
                            id: 'nickname',
                            label: contact.local_nickname
                              ? 'Edit private nickname'
                              : 'Set private nickname',
                            icon: <Pencil className="h-3.5 w-3.5" aria-hidden="true" />,
                            onSelect: () => {
                              setNicknameTarget(contact)
                              setNicknameDraft(contact.local_nickname)
                            },
                          },
                          {
                            id: 'remove',
                            label: 'Remove contact',
                            dividerBefore: true,
                            icon: <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />,
                            onSelect: () => setRemoveTarget(contact),
                          },
                          {
                            id: 'block',
                            label: 'Block user',
                            variant: 'danger',
                            icon: <Ban className="h-3.5 w-3.5" aria-hidden="true" />,
                            onSelect: () =>
                              setBlockTarget({
                                displayName: contact.effective_name,
                                targetType: 'contact',
                                targetId: contact.id,
                              }),
                          },
                          {
                            id: 'report',
                            label: 'Report user',
                            variant: 'danger',
                            icon: <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />,
                            onSelect: () =>
                              setReportTarget({
                                displayName: contact.effective_name,
                                targetType: 'contact',
                                targetId: contact.id,
                              }),
                          },
                        ]}
                      />
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}

        {activeTab === 'requests' && (
          <section aria-label="Contact requests" className="space-y-6">
            <div className="space-y-2.5">
              <h2 className="text-sm font-semibold text-ink-primary">
                Incoming requests ({incomingPending.length})
              </h2>
              {incomingPending.length === 0 ? (
                <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-5">
                  <EmptyState
                    icon={<UserPlus className="h-5 w-5" aria-hidden="true" />}
                    title="No incoming contact requests"
                    description="Requests submitted from your invitation links or opt-in discovery will appear here for your approval."
                  />
                </div>
              ) : (
                <ul className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                  {incomingPending.map((req) => (
                    <li
                      key={req.id}
                      className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                    >
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-sm font-semibold text-ink-primary">
                            {req.peer_display_name}
                          </span>
                          <Badge variant="accent">
                            {req.source === 'discovery' ? 'Via discovery' : 'Via invite'}
                          </Badge>
                        </div>
                        {req.intro_note && (
                          <p className="text-xs text-ink-secondary">&ldquo;{req.intro_note}&rdquo;</p>
                        )}
                        <p className="text-xs text-ink-muted">
                          Received {formatShortDate(req.created_at)}
                        </p>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        <Button
                          size="sm"
                          variant="primary"
                          disabled={requestBusyId === req.id}
                          onClick={() => void handleRequestAction(req.id, 'accept')}
                          leftIcon={<Check className="h-3.5 w-3.5" aria-hidden="true" />}
                        >
                          Accept
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          disabled={requestBusyId === req.id}
                          onClick={() => void handleRequestAction(req.id, 'reject')}
                          leftIcon={<X className="h-3.5 w-3.5" aria-hidden="true" />}
                        >
                          Decline
                        </Button>
                        <DropdownMenu
                          label={`Safety actions for ${req.peer_display_name}`}
                          align="right"
                          trigger={(triggerProps) => (
                            <IconButton
                              {...triggerProps}
                              label={`Safety actions for ${req.peer_display_name}`}
                              size="sm"
                              icon={<MoreVertical className="h-4 w-4" aria-hidden="true" />}
                            />
                          )}
                          items={[
                            {
                              id: 'block-req',
                              label: 'Block user',
                              variant: 'danger',
                              onSelect: () =>
                                setBlockTarget({
                                  displayName: req.peer_display_name,
                                  targetType: 'contact_request',
                                  targetId: req.id,
                                }),
                            },
                            {
                              id: 'report-req',
                              label: 'Report user',
                              variant: 'danger',
                              onSelect: () =>
                                setReportTarget({
                                  displayName: req.peer_display_name,
                                  targetType: 'contact_request',
                                  targetId: req.id,
                                }),
                            },
                          ]}
                        />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="space-y-2.5">
              <h2 className="text-sm font-semibold text-ink-primary">
                Outgoing pending requests ({outgoingPending.length})
              </h2>
              {outgoingPending.length === 0 ? (
                <p className="text-xs text-ink-muted">No pending outgoing requests.</p>
              ) : (
                <ul className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                  {outgoingPending.map((req) => (
                    <li
                      key={req.id}
                      className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                    >
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-ink-primary">
                          {req.peer_display_name}
                        </p>
                        {req.intro_note && (
                          <p className="text-xs text-ink-secondary">Note: {req.intro_note}</p>
                        )}
                      </div>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={requestBusyId === req.id}
                        onClick={() => void handleRequestAction(req.id, 'cancel')}
                      >
                        Cancel request
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </section>
        )}

        {activeTab === 'invitations' && (
          <section aria-label="Personal invitations" className="space-y-4">
            {revealedInvite?.invite_token && (
              <InviteTokenRevealBox
                title="Share your new contact invitation"
                subtitle="Tokens are stored hashed on the server and will not be shown again once dismissed."
                token={revealedInvite.invite_token}
                qrPayload={revealedInvite.qr_payload}
                onDismiss={() => setRevealedInvite(null)}
              />
            )}

            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs text-ink-secondary">
                Share a revocable link or QR payload instead of sharing your phone number.
              </p>
              <Button
                size="sm"
                variant="primary"
                onClick={() => setCreateInviteOpen(true)}
                leftIcon={<Link2 className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                New invite link
              </Button>
            </div>

            {invitations.length === 0 ? (
              <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-6">
                <EmptyState
                  icon={<Link2 className="h-5 w-5" aria-hidden="true" />}
                  title="No invitations created"
                  description="Generate an expiring, revocable invite link whenever you want to connect privately."
                />
              </div>
            ) : (
              <ul className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                {invitations.map((inv) => (
                  <li
                    key={inv.id}
                    className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex items-center gap-2 flex-wrap">
                        <p className="text-sm font-medium text-ink-primary">
                          {inv.label || 'Personal invite'}
                        </p>
                        <Badge variant={inv.is_active ? 'success' : 'neutral'}>
                          {inv.is_active ? 'Active' : inv.revoked_at ? 'Revoked' : 'Expired / Used'}
                        </Badge>
                      </div>
                      <p className="text-xs text-ink-muted tabular-nums-strict">
                        Uses: {inv.use_count}
                        {inv.max_uses !== null ? ` / ${inv.max_uses}` : ' (unlimited)'} · Expires{' '}
                        {formatShortDate(inv.expires_at)}
                      </p>
                    </div>
                    {inv.is_active && (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => void handleRevokeInvitation(inv.id)}
                      >
                        Revoke
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}

        {activeTab === 'discover' && (
          <section aria-label="Opt-in user discovery" className="space-y-4">
            <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-4 space-y-3">
              <p className="text-xs text-ink-secondary leading-relaxed">
                Search display names of users who explicitly enabled discoverability in Privacy
                Settings. There is no phone-number directory, email lookup, or @handle index.
              </p>
              <form
                onSubmit={(e) => void handleDiscoverSubmit(e)}
                className="flex flex-col sm:flex-row gap-2"
              >
                <div className="flex-1">
                  <SearchField
                    label="Search opted-in display names"
                    placeholder="Enter at least 3 characters (e.g. Meera)"
                    value={discoverQuery}
                    onChange={(value) => {
                      setDiscoverQuery(value)
                      if (discoverError) setDiscoverError(null)
                    }}
                    onClear={() => {
                      setDiscoverQuery('')
                      setDiscoverResults([])
                      setDiscoverError(null)
                    }}
                  />
                </div>
                <Button
                  type="submit"
                  variant="primary"
                  loading={discoverLoading}
                  leftIcon={<Search className="h-4 w-4" aria-hidden="true" />}
                >
                  Search
                </Button>
              </form>
              {discoverError && (
                <p role="alert" className="text-xs font-medium text-danger">
                  {discoverError}
                </p>
              )}
            </div>

            {discoverResults.length > 0 && (
              <ul className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                {discoverResults.map((candidate) => (
                  <li
                    key={candidate.discovery_token}
                    className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <Avatar displayName={candidate.display_name} size="md" />
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-ink-primary truncate">
                          {candidate.display_name}
                        </p>
                        <p className="text-xs text-ink-muted">
                          Reference tag: #{candidate.disambiguation_hint}
                        </p>
                      </div>
                    </div>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setDiscoverTarget(candidate)
                        setDiscoverNote('')
                      }}
                      leftIcon={<UserPlus className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      Request contact
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}

        {activeTab === 'blocked' && (
          <section aria-label="Blocked users" className="space-y-3">
            <p className="text-xs text-ink-secondary">
              Blocked users cannot message you, discover you, send requests, or add you to groups.
            </p>
            {blocks.length === 0 ? (
              <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-6">
                <EmptyState
                  icon={<Ban className="h-5 w-5" aria-hidden="true" />}
                  title="No blocked users"
                  description="Accounts you block from contacts, requests, or group management appear here."
                />
              </div>
            ) : (
              <ul className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                {blocks.map((blk) => (
                  <li
                    key={blk.id}
                    className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                  >
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-ink-primary">{blk.display_name}</p>
                      <p className="text-xs text-ink-muted">
                        Blocked {formatShortDate(blk.created_at)}
                      </p>
                    </div>
                    <Button size="sm" variant="secondary" onClick={() => void handleUnblock(blk.id)}>
                      Unblock
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
      </div>

      {/* Create invitation dialog */}
      <Dialog
        isOpen={createInviteOpen}
        onClose={() => setCreateInviteOpen(false)}
        title="Create contact invitation"
        description="Generate a revocable link or QR payload without sharing your phone number."
        size="sm"
      >
        <form onSubmit={(e) => void handleCreateInvitation(e)} className="space-y-4">
          <Input
            id={inviteLabelId}
            label="Private label (optional)"
            placeholder="e.g. Conference meetup"
            maxLength={64}
            value={inviteLabel}
            onChange={(e) => setInviteLabel(e.target.value)}
            helperText="Only visible to you in your invitations list."
          />
          <div className="grid grid-cols-2 gap-3">
            <Input
              id={inviteMaxUsesId}
              label="Max uses"
              type="number"
              min={1}
              max={100}
              value={inviteMaxUses}
              onChange={(e) => setInviteMaxUses(e.target.value)}
            />
            <Input
              id={inviteExpiryId}
              label="Expires (hours)"
              type="number"
              min={1}
              max={720}
              value={inviteExpiryHours}
              onChange={(e) => setInviteExpiryHours(e.target.value)}
            />
          </div>
          <div className="flex justify-end gap-2 pt-2 border-t border-hairline">
            <Button
              type="button"
              variant="secondary"
              onClick={() => setCreateInviteOpen(false)}
              disabled={inviteCreating}
            >
              Cancel
            </Button>
            <Button type="submit" variant="primary" loading={inviteCreating}>
              Create invite
            </Button>
          </div>
        </form>
      </Dialog>

      {/* Redeem invitation dialog */}
      <Dialog
        isOpen={redeemOpen}
        onClose={() => setRedeemOpen(false)}
        title="Redeem contact invitation"
        description="Paste an invite token or pmp:// QR link payload to send a contact request."
        size="sm"
      >
        <form onSubmit={(e) => void handleRedeemSubmit(e)} className="space-y-4">
          <Input
            id={redeemTokenId}
            label="Invitation token or QR payload"
            placeholder="Paste token or pmp://invite/contact?token=..."
            value={redeemToken}
            onChange={(e) => {
              setRedeemToken(e.target.value)
              if (redeemError) setRedeemError(null)
            }}
            error={redeemError ?? undefined}
          />
          <Input
            id={redeemNoteId}
            label="Intro note (optional)"
            placeholder="Say how you know each other"
            maxLength={160}
            value={redeemNote}
            onChange={(e) => setRedeemNote(e.target.value)}
          />
          <div className="flex justify-end gap-2 pt-2 border-t border-hairline">
            <Button
              type="button"
              variant="secondary"
              onClick={() => setRedeemOpen(false)}
              disabled={redeemSubmitting}
            >
              Cancel
            </Button>
            <Button type="submit" variant="primary" loading={redeemSubmitting}>
              Send request
            </Button>
          </div>
        </form>
      </Dialog>

      {/* Send discovery contact request dialog */}
      <Dialog
        isOpen={Boolean(discoverTarget)}
        onClose={() => setDiscoverTarget(null)}
        title={`Request contact with ${discoverTarget?.display_name ?? ''}`}
        description="They must accept your request before direct messaging or contact lists connect."
        size="sm"
      >
        <form onSubmit={(e) => void handleSendDiscoveryRequest(e)} className="space-y-4">
          <Input
            id={discoverNoteId}
            label="Introduction note (optional)"
            maxLength={160}
            placeholder="Hi! Would you like to connect?"
            value={discoverNote}
            onChange={(e) => setDiscoverNote(e.target.value)}
          />
          <div className="flex justify-end gap-2 pt-2 border-t border-hairline">
            <Button
              type="button"
              variant="secondary"
              onClick={() => setDiscoverTarget(null)}
              disabled={discoverSubmitting}
            >
              Cancel
            </Button>
            <Button type="submit" variant="primary" loading={discoverSubmitting}>
              Send request
            </Button>
          </div>
        </form>
      </Dialog>

      {/* Private nickname editor dialog */}
      <Dialog
        isOpen={Boolean(nicknameTarget)}
        onClose={() => setNicknameTarget(null)}
        title={`Private nickname for ${nicknameTarget?.display_name ?? ''}`}
        description="Only visible to you. Leave blank to show their original display name."
        size="sm"
      >
        <form onSubmit={(e) => void handleSaveNickname(e)} className="space-y-4">
          <Input
            id={nicknameInputId}
            label="Local nickname"
            maxLength={64}
            placeholder="e.g. Rahul College"
            value={nicknameDraft}
            onChange={(e) => setNicknameDraft(e.target.value)}
          />
          <div className="flex justify-end gap-2 pt-2 border-t border-hairline">
            <Button
              type="button"
              variant="secondary"
              onClick={() => setNicknameTarget(null)}
              disabled={nicknameSaving}
            >
              Cancel
            </Button>
            <Button type="submit" variant="primary" loading={nicknameSaving}>
              Save nickname
            </Button>
          </div>
        </form>
      </Dialog>

      <ConfirmationDialog
        isOpen={Boolean(removeTarget)}
        onClose={() => setRemoveTarget(null)}
        onConfirm={() => void handleConfirmRemoveContact()}
        title={`Remove ${removeTarget?.effective_name ?? 'contact'}?`}
        description="This disconnects both contacts immediately and revokes future direct messaging initiation until re-invited."
        confirmLabel="Remove contact"
        variant="danger"
        loading={confirmBusy}
      />

      <ConfirmationDialog
        isOpen={Boolean(blockTarget)}
        onClose={() => setBlockTarget(null)}
        onConfirm={() => void handleConfirmBlock()}
        title={`Block ${blockTarget?.displayName ?? 'user'}?`}
        description="They will no longer be able to message you, send contact requests, or add you to groups."
        confirmLabel="Block user"
        variant="danger"
        loading={confirmBusy}
      />

      <ReportUserDialog
        isOpen={Boolean(reportTarget)}
        targetDisplayName={reportTarget?.displayName ?? ''}
        targetType={reportTarget?.targetType ?? null}
        targetId={reportTarget?.targetId ?? null}
        onClose={() => setReportTarget(null)}
        onSubmit={handleSubmitReport}
      />
    </div>
  )
}
