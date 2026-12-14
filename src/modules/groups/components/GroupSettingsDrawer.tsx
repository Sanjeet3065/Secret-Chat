import { useCallback, useEffect, useId, useState, type FormEvent } from 'react'
import {
  Archive,
  ArchiveRestore,
  Ban,
  Bell,
  BellOff,
  Check,
  Link2,
  LogOut,
  Pin,
  PinOff,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  UserMinus,
  UserPlus,
  X,
} from 'lucide-react'
import {
  Badge,
  Button,
  ConfirmationDialog,
  Drawer,
  Input,
  Tabs,
} from '../../../components/ui'
import { useToast } from '../../../hooks/useAppContexts'
import {
  backendApi,
  type ContactDto,
  type GroupAdminMemberDto,
  type GroupConversationDto,
  type GroupInvitationDto,
  type GroupJoinRequestDto,
  type GroupWhoPolicy,
  type ReportCategory,
  type SafetyTargetType,
} from '../../../lib/apiClient'
import { InviteTokenRevealBox, ReportUserDialog } from '../../contacts/components/SafetyDialogs'
import { GroupPhotoSettingsSection } from '../../media/components/GroupPhotoControl'
import { formatShortDate } from '../../contacts/types'
import { getApiErrorMessage } from '../../chats/utils'

export interface GroupSettingsDrawerProps {
  isOpen: boolean
  group: GroupConversationDto | null
  api: typeof backendApi
  onClose: () => void
  onGroupUpdated: (group: GroupConversationDto) => void
  onGroupLeftOrDeleted: (groupId: string) => void
  onRosterChanged: (groupId: string) => Promise<void>
}

export function GroupSettingsDrawer(props: GroupSettingsDrawerProps) {
  if (!props.isOpen || !props.group) return null
  return (
    <GroupSettingsDrawerContent
      key={`${props.group.id}:${props.group.updated_at}`}
      {...props}
      group={props.group}
    />
  )
}

function GroupSettingsDrawerContent({
  isOpen,
  group,
  api,
  onClose,
  onGroupUpdated,
  onGroupLeftOrDeleted,
  onRosterChanged,
}: Omit<GroupSettingsDrawerProps, 'group'> & { group: GroupConversationDto }) {
  const { showToast } = useToast()

  const isAdmin = group.my_role === 'admin'
  const canEditInfo = Boolean(isAdmin || group.who_can_edit_info === 'all_members')
  const canAddMembers = Boolean(isAdmin || group.who_can_add_members === 'all_members')

  const [sectionTab, setSectionTab] = useState<'overview' | 'members' | 'invites'>('overview')

  // Group edit state
  const [nameDraft, setNameDraft] = useState(group.name)
  const [descDraft, setDescDraft] = useState(group.description)
  const [whoAddDraft, setWhoAddDraft] = useState<GroupWhoPolicy>(group.who_can_add_members)
  const [whoEditDraft, setWhoEditDraft] = useState<GroupWhoPolicy>(group.who_can_edit_info)
  const [approvalDraft, setApprovalDraft] = useState(group.join_approval_required)
  const [inviteLinksDraft, setInviteLinksDraft] = useState(group.invite_links_enabled)
  const [savingDetails, setSavingDetails] = useState(false)

  // Add members from accepted contacts
  const [contacts, setContacts] = useState<ContactDto[]>([])
  const [addPanelOpen, setAddPanelOpen] = useState(false)
  const [selectedContactIds, setSelectedContactIds] = useState<string[]>([])
  const [addingMembers, setAddingMembers] = useState(false)

  // Admin-only data
  const [adminMembers, setAdminMembers] = useState<GroupAdminMemberDto[]>([])
  const [invitations, setInvitations] = useState<GroupInvitationDto[]>([])
  const [joinRequests, setJoinRequests] = useState<GroupJoinRequestDto[]>([])
  const [revealedInvite, setRevealedInvite] = useState<GroupInvitationDto | null>(null)
  const [inviteTypeDraft, setInviteTypeDraft] = useState<'link' | 'qr'>('link')
  const [creatingInvite, setCreatingInvite] = useState(false)

  // Leave / delete / member safety actions
  const [leaveOpen, setLeaveOpen] = useState(false)
  const [successorParticipantId, setSuccessorParticipantId] = useState('')
  const [deleteGroupOpen, setDeleteGroupOpen] = useState(false)
  const [removeMemberTarget, setRemoveMemberTarget] = useState<GroupAdminMemberDto | null>(null)
  const [blockMemberTarget, setBlockMemberTarget] = useState<GroupAdminMemberDto | null>(null)
  const [reportMemberTarget, setReportMemberTarget] = useState<GroupAdminMemberDto | null>(null)
  const [busyAction, setBusyAction] = useState(false)

  const editNameId = useId()
  const editDescId = useId()
  const whoAddId = useId()
  const whoEditId = useId()
  const successorSelectId = useId()

  const fetchAdminData = useCallback(async () => {
    if (group.my_role !== 'admin') return
    const [mRes, iRes, jRes] = await Promise.all([
      api.getAdminGroupMembers(group.id),
      api.listGroupInvitations(group.id),
      api.listGroupJoinRequests(group.id),
    ])
    return { mRes, iRes, jRes }
  }, [api, group.id, group.my_role])

  const loadAdminData = useCallback(async () => {
    try {
      const data = await fetchAdminData()
      if (!data) return
      setAdminMembers(data.mRes.members)
      setInvitations(data.iRes.results)
      setJoinRequests(data.jRes.results)
      const firstOther = data.mRes.members.find((m) => !m.is_self)
      if (firstOther) {
        setSuccessorParticipantId((prev) => prev || firstOther.participant_id)
      }
    } catch {
      // Non-fatal if user lost admin permissions concurrently.
    }
  }, [fetchAdminData])

  useEffect(() => {
    if (!isOpen || group.my_role !== 'admin') return
    let active = true
    fetchAdminData()
      .then((data) => {
        if (!active || !data) return
        setAdminMembers(data.mRes.members)
        setInvitations(data.iRes.results)
        setJoinRequests(data.jRes.results)
        const firstOther = data.mRes.members.find((m) => !m.is_self)
        if (firstOther) {
          setSuccessorParticipantId((prev) => prev || firstOther.participant_id)
        }
      })
      .catch(() => {
        // Non-fatal if user lost admin permissions concurrently.
      })
    return () => {
      active = false
    }
  }, [fetchAdminData, group.my_role, isOpen])

  const openAddMembersPanel = async () => {
    setAddPanelOpen((prev) => !prev)
    if (!addPanelOpen) {
      try {
        const res = await api.listContacts()
        setContacts(res.results)
      } catch {
        setContacts([])
      }
    }
  }

  const otherActiveMembers = adminMembers.filter((m) => !m.is_self)
  const otherAdminExists = otherActiveMembers.some((m) => m.role === 'admin')
  const mustChooseSuccessor =
    isAdmin && !otherAdminExists && otherActiveMembers.length > 0

  const handleSaveDetails = async (e: FormEvent) => {
    e.preventDefault()
    if (!nameDraft.trim()) {
      showToast({ title: 'Group name cannot be empty', variant: 'danger' })
      return
    }
    setSavingDetails(true)
    try {
      const updated = await api.updateGroup(group.id, {
        name: nameDraft.trim(),
        description: descDraft.trim(),
        ...(isAdmin
          ? {
              who_can_add_members: whoAddDraft,
              who_can_edit_info: whoEditDraft,
              join_approval_required: approvalDraft,
              invite_links_enabled: inviteLinksDraft,
            }
          : {}),
      })
      onGroupUpdated(updated)
      showToast({ title: 'Group settings saved', variant: 'success' })
    } catch (err: unknown) {
      showToast({
        title: 'Could not update group',
        description: getApiErrorMessage(err, 'Permission or validation error.'),
        variant: 'danger',
      })
    } finally {
      setSavingDetails(false)
    }
  }

  const handlePreferencePatch = async (patch: {
    is_pinned?: boolean
    is_archived?: boolean
    muted_until?: string | null
    clear_mute?: boolean
  }) => {
    try {
      const updated = await api.updateGroupPreferences(group.id, patch)
      onGroupUpdated(updated)
    } catch (err: unknown) {
      showToast({
        title: 'Failed to update preferences',
        description: getApiErrorMessage(err, 'Try again in a moment.'),
        variant: 'danger',
      })
    }
  }

  const handleAddSelectedContacts = async () => {
    if (selectedContactIds.length === 0) return
    setAddingMembers(true)
    try {
      const res = await api.addGroupMembers(group.id, selectedContactIds)
      setSelectedContactIds([])
      setAddPanelOpen(false)
      await onRosterChanged(group.id)
      if (isAdmin) await loadAdminData()
      showToast({
        title: 'Members updated',
        description: `Added ${res.added_count}, direct invites sent: ${res.invited_count}, skipped: ${res.skipped_count}.`,
        variant: 'success',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Unable to add contacts',
        description: getApiErrorMessage(err, 'Could not add selected contacts.'),
        variant: 'danger',
      })
    } finally {
      setAddingMembers(false)
    }
  }

  const handleCreateGroupInvite = async () => {
    setCreatingInvite(true)
    try {
      const created = await api.createGroupInvitation(group.id, {
        invite_type: inviteTypeDraft,
        max_uses: 10,
        expires_in_hours: 72,
      })
      setInvitations((prev) => [created, ...prev])
      setRevealedInvite(created)
      showToast({
        title: 'Group invitation created',
        description: 'Copy the token or QR payload now; it will not be shown again.',
        variant: 'success',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Could not create group invite',
        description: getApiErrorMessage(err, 'Enable invite links in group permissions first.'),
        variant: 'danger',
      })
    } finally {
      setCreatingInvite(false)
    }
  }

  const handleRevokeInvite = async (invitationId: string) => {
    try {
      await api.revokeGroupInvitation(group.id, invitationId)
      setInvitations((prev) =>
        prev.map((inv) =>
          inv.id === invitationId
            ? { ...inv, is_active: false, revoked_at: new Date().toISOString() }
            : inv,
        ),
      )
      showToast({ title: 'Group invitation revoked', variant: 'info' })
    } catch (err: unknown) {
      showToast({
        title: 'Failed to revoke invite',
        description: getApiErrorMessage(err, 'Please try again.'),
        variant: 'danger',
      })
    }
  }

  const handleReviewJoinRequest = async (
    requestId: string,
    decision: 'approve' | 'reject',
  ) => {
    try {
      await api.reviewGroupJoinRequest(group.id, requestId, decision)
      setJoinRequests((prev) => prev.filter((r) => r.id !== requestId))
      if (decision === 'approve') {
        await onRosterChanged(group.id)
        await loadAdminData()
      }
      showToast({
        title: decision === 'approve' ? 'Join request approved' : 'Join request declined',
        variant: 'info',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Action failed',
        description: getApiErrorMessage(err, 'Could not process join request.'),
        variant: 'danger',
      })
    }
  }

  const handleTransferAdmin = async (target: GroupAdminMemberDto) => {
    setBusyAction(true)
    try {
      await api.transferGroupAdmin(group.id, {
        target_participant_id: target.participant_id,
        demote_self: true,
      })
      const refreshed = await api.getGroupDetail(group.id)
      onGroupUpdated(refreshed)
      showToast({
        title: 'Admin role transferred',
        description: `${target.display_name} is now group admin.`,
        variant: 'success',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Could not transfer admin',
        description: getApiErrorMessage(err, 'Unable to update admin role.'),
        variant: 'danger',
      })
    } finally {
      setBusyAction(false)
    }
  }

  const handleConfirmRemoveMember = async () => {
    if (!removeMemberTarget) return
    setBusyAction(true)
    try {
      await api.removeGroupMember(group.id, removeMemberTarget.participant_id)
      setAdminMembers((prev) =>
        prev.filter((m) => m.participant_id !== removeMemberTarget.participant_id),
      )
      setRemoveMemberTarget(null)
      await onRosterChanged(group.id)
      showToast({ title: 'Member removed from group', variant: 'info' })
    } catch (err: unknown) {
      showToast({
        title: 'Could not remove member',
        description: getApiErrorMessage(err, 'Permission denied.'),
        variant: 'danger',
      })
    } finally {
      setBusyAction(false)
    }
  }

  const handleConfirmBlockMember = async () => {
    if (!blockMemberTarget) return
    setBusyAction(true)
    try {
      await api.blockUser({
        target_type: 'group_participant',
        target_id: blockMemberTarget.participant_id,
        group_id: group.id,
      })
      setBlockMemberTarget(null)
      showToast({
        title: 'User blocked',
        description: 'Blocked from direct messaging, contact requests, and future group adds.',
        variant: 'info',
      })
    } catch (err: unknown) {
      showToast({
        title: 'Failed to block user',
        description: getApiErrorMessage(err, 'Please try again.'),
        variant: 'danger',
      })
    } finally {
      setBusyAction(false)
    }
  }

  const handleSubmitMemberReport = async (payload: {
    target_type: SafetyTargetType
    target_id: string
    group_id?: string
    category: ReportCategory
    description: string
  }) => {
    await api.submitReport(payload)
    showToast({ title: 'Safety report submitted', variant: 'success' })
  }

  const handleConfirmLeaveGroup = async () => {
    setBusyAction(true)
    try {
      await api.leaveGroup(
        group.id,
        mustChooseSuccessor && successorParticipantId ? successorParticipantId : undefined,
      )
      setLeaveOpen(false)
      onClose()
      onGroupLeftOrDeleted(group.id)
      showToast({ title: 'Left group', variant: 'info' })
    } catch (err: unknown) {
      showToast({
        title: 'Unable to leave group',
        description: getApiErrorMessage(err, 'Select a new admin before leaving.'),
        variant: 'danger',
      })
    } finally {
      setBusyAction(false)
    }
  }

  const handleConfirmDeleteGroup = async () => {
    setBusyAction(true)
    try {
      await api.deleteGroup(group.id)
      setDeleteGroupOpen(false)
      onClose()
      onGroupLeftOrDeleted(group.id)
      showToast({ title: 'Group deleted', variant: 'info' })
    } catch (err: unknown) {
      showToast({
        title: 'Could not delete group',
        description: getApiErrorMessage(err, 'Only admins can delete groups.'),
        variant: 'danger',
      })
    } finally {
      setBusyAction(false)
    }
  }

  return (
    <>
      <Drawer
        isOpen={isOpen}
        onClose={onClose}
        title={group.name}
        subtitle={`${group.member_count} members · Created ${formatShortDate(group.created_at)}`}
      >
        <div className="space-y-5">
          {isAdmin && (
            <Tabs
              label="Group management sections"
              activeId={sectionTab}
              onChange={(id) => setSectionTab(id as 'overview' | 'members' | 'invites')}
              items={[
                { id: 'overview', label: 'Overview' },
                { id: 'members', label: 'Manage members', badge: adminMembers.length },
                {
                  id: 'invites',
                  label: 'Invites & Queue',
                  badge: joinRequests.length > 0 ? joinRequests.length : undefined,
                },
              ]}
            />
          )}

          {sectionTab === 'overview' && (
            <div className="space-y-5">
              <GroupPhotoSettingsSection
                groupId={group.id}
                groupName={group.name}
                hasPhoto={Boolean(group.has_photo)}
                photoUpdatedAt={group.photo_updated_at ?? null}
                canEdit={canEditInfo}
                onPhotoChanged={(next) => {
                  onGroupUpdated({
                    ...group,
                    ...next,
                  })
                  showToast({
                    title: next.has_photo ? 'Group photo updated' : 'Group photo removed',
                    variant: 'success',
                  })
                }}
              />

              {/* Quick preferences */}
              <div className="flex flex-wrap gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => void handlePreferencePatch({ is_pinned: !group.is_pinned })}
                  leftIcon={
                    group.is_pinned ? (
                      <PinOff className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : (
                      <Pin className="h-3.5 w-3.5" aria-hidden="true" />
                    )
                  }
                >
                  {group.is_pinned ? 'Unpin' : 'Pin'}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => void handlePreferencePatch({ is_archived: !group.is_archived })}
                  leftIcon={
                    group.is_archived ? (
                      <ArchiveRestore className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : (
                      <Archive className="h-3.5 w-3.5" aria-hidden="true" />
                    )
                  }
                >
                  {group.is_archived ? 'Unarchive' : 'Archive'}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() =>
                    void handlePreferencePatch(
                      group.muted_until
                        ? { clear_mute: true }
                        : { muted_until: new Date(Date.now() + 8 * 3600_000).toISOString() },
                    )
                  }
                  leftIcon={
                    group.muted_until ? (
                      <Bell className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : (
                      <BellOff className="h-3.5 w-3.5" aria-hidden="true" />
                    )
                  }
                >
                  {group.muted_until ? 'Unmute' : 'Mute 8h'}
                </Button>
              </div>

              {/* Group info & permissions */}
              {canEditInfo ? (
                <form onSubmit={(e) => void handleSaveDetails(e)} className="space-y-3">
                  <Input
                    id={editNameId}
                    label="Group name"
                    maxLength={100}
                    value={nameDraft}
                    onChange={(e) => setNameDraft(e.target.value)}
                  />
                  <div className="space-y-1.5">
                    <label htmlFor={editDescId} className="block text-sm font-medium text-ink-primary">
                      Description
                    </label>
                    <textarea
                      id={editDescId}
                      rows={2}
                      maxLength={300}
                      value={descDraft}
                      onChange={(e) => setDescDraft(e.target.value)}
                      className="w-full rounded-[var(--radius-md)] border border-strong bg-surface px-3 py-2 text-sm text-ink-primary"
                    />
                  </div>

                  {isAdmin && (
                    <div className="rounded-[var(--radius-md)] border border-hairline bg-canvas/50 p-3 space-y-2.5">
                      <p className="text-xs font-semibold text-ink-primary">Admin governance</p>
                      <div className="space-y-1">
                        <label htmlFor={whoAddId} className="block text-xs text-ink-secondary">
                          Who can add members
                        </label>
                        <select
                          id={whoAddId}
                          value={whoAddDraft}
                          onChange={(e) => setWhoAddDraft(e.target.value as GroupWhoPolicy)}
                          className="w-full h-9 rounded-[var(--radius-md)] border border-strong bg-surface px-2 text-xs text-ink-primary"
                        >
                          <option value="admins">Admins only</option>
                          <option value="all_members">All members</option>
                        </select>
                      </div>
                      <div className="space-y-1">
                        <label htmlFor={whoEditId} className="block text-xs text-ink-secondary">
                          Who can edit group info
                        </label>
                        <select
                          id={whoEditId}
                          value={whoEditDraft}
                          onChange={(e) => setWhoEditDraft(e.target.value as GroupWhoPolicy)}
                          className="w-full h-9 rounded-[var(--radius-md)] border border-strong bg-surface px-2 text-xs text-ink-primary"
                        >
                          <option value="admins">Admins only</option>
                          <option value="all_members">All members</option>
                        </select>
                      </div>
                      <label className="flex items-center justify-between gap-2 text-xs text-ink-primary cursor-pointer">
                        <span>Admin approval for join links</span>
                        <input
                          type="checkbox"
                          checked={approvalDraft}
                          onChange={(e) => setApprovalDraft(e.target.checked)}
                          className="h-4 w-4 accent-[var(--accent)]"
                        />
                      </label>
                      <label className="flex items-center justify-between gap-2 text-xs text-ink-primary cursor-pointer">
                        <span>Enable group invite links &amp; QR</span>
                        <input
                          type="checkbox"
                          checked={inviteLinksDraft}
                          onChange={(e) => setInviteLinksDraft(e.target.checked)}
                          className="h-4 w-4 accent-[var(--accent)]"
                        />
                      </label>
                    </div>
                  )}

                  <Button type="submit" variant="primary" size="sm" loading={savingDetails}>
                    Save changes
                  </Button>
                </form>
              ) : (
                <div className="rounded-[var(--radius-md)] border border-hairline p-3 space-y-1.5">
                  <p className="text-xs font-semibold text-ink-primary">Description</p>
                  <p className="text-sm text-ink-secondary">
                    {group.description || 'No description provided.'}
                  </p>
                </div>
              )}

              {/* Add contacts if permitted */}
              {canAddMembers && (
                <div className="border-t border-hairline pt-4 space-y-3">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => void openAddMembersPanel()}
                    leftIcon={<UserPlus className="h-4 w-4" aria-hidden="true" />}
                  >
                    {addPanelOpen ? 'Hide add contacts' : 'Add contacts to group'}
                  </Button>

                  {addPanelOpen && (
                    <div className="rounded-[var(--radius-md)] border border-hairline p-3 space-y-3">
                      {contacts.length === 0 ? (
                        <p className="text-xs text-ink-muted">No accepted contacts available.</p>
                      ) : (
                        <div className="max-h-36 overflow-y-auto divide-y divide-hairline">
                          {contacts.map((c) => (
                            <label
                              key={c.id}
                              className="flex items-center justify-between gap-2 py-2 text-sm cursor-pointer"
                            >
                              <span className="truncate text-ink-primary">{c.effective_name}</span>
                              <input
                                type="checkbox"
                                checked={selectedContactIds.includes(c.id)}
                                onChange={() =>
                                  setSelectedContactIds((prev) =>
                                    prev.includes(c.id)
                                      ? prev.filter((id) => id !== c.id)
                                      : [...prev, c.id],
                                  )
                                }
                                className="h-4 w-4 accent-[var(--accent)]"
                              />
                            </label>
                          ))}
                        </div>
                      )}
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={selectedContactIds.length === 0}
                        loading={addingMembers}
                        onClick={() => void handleAddSelectedContacts()}
                      >
                        Add selected ({selectedContactIds.length})
                      </Button>
                    </div>
                  )}
                </div>
              )}

              {/* Leave / Delete group */}
              <div className="border-t border-hairline pt-4 flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => setLeaveOpen(true)}
                  leftIcon={<LogOut className="h-3.5 w-3.5" aria-hidden="true" />}
                >
                  Leave group
                </Button>
                {isAdmin && (
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => setDeleteGroupOpen(true)}
                    leftIcon={<Trash2 className="h-3.5 w-3.5" aria-hidden="true" />}
                  >
                    Delete group
                  </Button>
                )}
              </div>
            </div>
          )}

          {isAdmin && sectionTab === 'members' && (
            <div className="space-y-3" aria-label="Admin member management">
              <p className="text-xs text-ink-secondary">
                Admin-only management view. Ordinary group rosters display display names only.
              </p>
              <ul className="rounded-[var(--radius-md)] border border-hairline divide-y divide-hairline">
                {adminMembers.map((member) => (
                  <li key={member.participant_id} className="p-3 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-sm font-medium text-ink-primary">
                            {member.display_name}
                          </span>
                          <Badge variant={member.role === 'admin' ? 'accent' : 'neutral'}>
                            {member.role === 'admin' ? 'Admin' : 'Member'}
                          </Badge>
                          {member.is_self && <Badge variant="neutral">You</Badge>}
                        </div>
                        <p className="text-xs text-ink-muted">
                          Joined {formatShortDate(member.joined_at)}
                        </p>
                      </div>
                    </div>

                    {!member.is_self && (
                      <div className="flex flex-wrap gap-1.5">
                        {member.role !== 'admin' && (
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={busyAction}
                            onClick={() => void handleTransferAdmin(member)}
                            leftIcon={<ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />}
                          >
                            Transfer admin
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => setRemoveMemberTarget(member)}
                          leftIcon={<UserMinus className="h-3.5 w-3.5" aria-hidden="true" />}
                        >
                          Remove
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setBlockMemberTarget(member)}
                          leftIcon={<Ban className="h-3.5 w-3.5" aria-hidden="true" />}
                        >
                          Block
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => setReportMemberTarget(member)}
                          leftIcon={<ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />}
                        >
                          Report
                        </Button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {isAdmin && sectionTab === 'invites' && (
            <div className="space-y-5" aria-label="Group invitations and join approvals">
              {revealedInvite?.invite_token && (
                <InviteTokenRevealBox
                  title="New group invitation ready"
                  subtitle="Share this token or QR payload securely. It is shown once."
                  token={revealedInvite.invite_token}
                  qrPayload={revealedInvite.qr_payload}
                  onDismiss={() => setRevealedInvite(null)}
                />
              )}

              <div className="rounded-[var(--radius-md)] border border-hairline p-3 space-y-3">
                <p className="text-xs font-semibold text-ink-primary">Create invitation</p>
                {!group.invite_links_enabled ? (
                  <p className="text-xs text-ink-secondary">
                    Invite links are currently disabled. Enable them in Overview &gt; Admin
                    governance to generate link or QR invitations.
                  </p>
                ) : (
                  <div className="flex flex-wrap items-center gap-2">
                    <select
                      aria-label="Invitation type"
                      value={inviteTypeDraft}
                      onChange={(e) => setInviteTypeDraft(e.target.value as 'link' | 'qr')}
                      className="h-9 rounded-[var(--radius-md)] border border-strong bg-surface px-2.5 text-xs text-ink-primary"
                    >
                      <option value="link">Revocable invite link</option>
                      <option value="qr">QR invitation payload</option>
                    </select>
                    <Button
                      size="sm"
                      variant="primary"
                      loading={creatingInvite}
                      onClick={() => void handleCreateGroupInvite()}
                      leftIcon={<Link2 className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      Generate invite
                    </Button>
                  </div>
                )}
              </div>

              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                  Pending join requests ({joinRequests.length})
                </h3>
                {joinRequests.length === 0 ? (
                  <p className="text-xs text-ink-muted">No pending join requests.</p>
                ) : (
                  <ul className="rounded-[var(--radius-md)] border border-hairline divide-y divide-hairline">
                    {joinRequests.map((req) => (
                      <li
                        key={req.id}
                        className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5"
                      >
                        <div className="min-w-0">
                          <p className="text-sm font-medium text-ink-primary">
                            {req.requester_display_name}
                          </p>
                          {req.note && <p className="text-xs text-ink-secondary">{req.note}</p>}
                        </div>
                        <div className="flex items-center gap-1.5">
                          <Button
                            size="sm"
                            variant="primary"
                            onClick={() => void handleReviewJoinRequest(req.id, 'approve')}
                            leftIcon={<Check className="h-3.5 w-3.5" aria-hidden="true" />}
                          >
                            Approve
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => void handleReviewJoinRequest(req.id, 'reject')}
                            leftIcon={<X className="h-3.5 w-3.5" aria-hidden="true" />}
                          >
                            Reject
                          </Button>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                  Group invitations ({invitations.length})
                </h3>
                {invitations.length === 0 ? (
                  <p className="text-xs text-ink-muted">No active group invitations.</p>
                ) : (
                  <ul className="rounded-[var(--radius-md)] border border-hairline divide-y divide-hairline">
                    {invitations.map((inv) => (
                      <li
                        key={inv.id}
                        className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                      >
                        <div className="min-w-0">
                          <span className="font-medium text-ink-primary uppercase">
                            {inv.invite_type}
                          </span>
                          {inv.target_display_name && (
                            <span className="text-ink-secondary"> · {inv.target_display_name}</span>
                          )}
                          <p className="text-ink-muted tabular-nums-strict">
                            Uses: {inv.use_count}
                            {inv.max_uses !== null ? ` / ${inv.max_uses}` : ''}
                          </p>
                        </div>
                        {inv.is_active ? (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => void handleRevokeInvite(inv.id)}
                          >
                            Revoke
                          </Button>
                        ) : (
                          <Badge variant="neutral">Inactive</Badge>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}
        </div>
      </Drawer>

      {/* Leave group confirmation (handles mandatory sole-admin transfer cleanly) */}
      <ConfirmationDialog
        isOpen={leaveOpen && !mustChooseSuccessor}
        onClose={() => setLeaveOpen(false)}
        onConfirm={() => void handleConfirmLeaveGroup()}
        title={`Leave "${group.name}"?`}
        description={
          isAdmin && otherActiveMembers.length === 0
            ? 'You are the only member left. Leaving will permanently delete this group.'
            : 'You will stop receiving future messages from this group unless invited again.'
        }
        confirmLabel="Leave group"
        variant="danger"
        loading={busyAction}
      />

      {leaveOpen && mustChooseSuccessor && (
        <Drawer
          isOpen={leaveOpen}
          onClose={() => setLeaveOpen(false)}
          title="Choose next group admin"
          subtitle="You are the sole admin. Select a member to inherit admin ownership before leaving."
        >
          <div className="space-y-4">
            <div className="space-y-1.5">
              <label
                htmlFor={successorSelectId}
                className="block text-sm font-medium text-ink-primary"
              >
                New group administrator
              </label>
              <select
                id={successorSelectId}
                value={successorParticipantId}
                onChange={(e) => setSuccessorParticipantId(e.target.value)}
                className="w-full h-10 rounded-[var(--radius-md)] border border-strong bg-surface px-3 text-sm text-ink-primary"
              >
                {otherActiveMembers.map((m) => (
                  <option key={m.participant_id} value={m.participant_id}>
                    {m.display_name}
                  </option>
                ))}
              </select>
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setLeaveOpen(false)} disabled={busyAction}>
                Cancel
              </Button>
              <Button
                variant="danger"
                loading={busyAction}
                disabled={!successorParticipantId}
                onClick={() => void handleConfirmLeaveGroup()}
              >
                Transfer admin &amp; leave
              </Button>
            </div>
          </div>
        </Drawer>
      )}

      <ConfirmationDialog
        isOpen={deleteGroupOpen}
        onClose={() => setDeleteGroupOpen(false)}
        onConfirm={() => void handleConfirmDeleteGroup()}
        title={`Delete "${group.name}"?`}
        description="All members will immediately lose access to this group conversation."
        confirmLabel="Delete group"
        variant="danger"
        loading={busyAction}
      />

      <ConfirmationDialog
        isOpen={Boolean(removeMemberTarget)}
        onClose={() => setRemoveMemberTarget(null)}
        onConfirm={() => void handleConfirmRemoveMember()}
        title={`Remove ${removeMemberTarget?.display_name ?? 'member'}?`}
        description="They will lose real-time access and will not receive messages sent after removal."
        confirmLabel="Remove member"
        variant="danger"
        loading={busyAction}
      />

      <ConfirmationDialog
        isOpen={Boolean(blockMemberTarget)}
        onClose={() => setBlockMemberTarget(null)}
        onConfirm={() => void handleConfirmBlockMember()}
        title={`Block ${blockMemberTarget?.display_name ?? 'member'}?`}
        description="They will be blocked from messaging you or inviting/adding you to new groups."
        confirmLabel="Block user"
        variant="danger"
        loading={busyAction}
      />

      <ReportUserDialog
        isOpen={Boolean(reportMemberTarget)}
        targetDisplayName={reportMemberTarget?.display_name ?? ''}
        targetType={reportMemberTarget ? 'group_participant' : null}
        targetId={reportMemberTarget?.participant_id ?? null}
        groupId={group.id}
        onClose={() => setReportMemberTarget(null)}
        onSubmit={handleSubmitMemberReport}
      />
    </>
  )
}
