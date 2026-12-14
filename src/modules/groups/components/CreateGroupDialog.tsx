import { useEffect, useId, useState, type FormEvent } from 'react'
import { Users } from 'lucide-react'
import { Button, Dialog, Input } from '../../../components/ui'
import {
  ApiClientError,
  type ContactDto,
  type GroupConversationDto,
  type GroupWhoPolicy,
} from '../../../lib/apiClient'

export interface CreateGroupDialogProps {
  isOpen: boolean
  onClose: () => void
  loadContacts: () => Promise<ContactDto[]>
  onCreateGroup: (payload: {
    name: string
    description?: string
    member_contact_ids?: string[]
    who_can_add_members?: GroupWhoPolicy
    who_can_edit_info?: GroupWhoPolicy
    join_approval_required?: boolean
    invite_links_enabled?: boolean
  }) => Promise<{
    group: GroupConversationDto
    added_count: number
    invited_count: number
    skipped_count: number
  }>
}

export function CreateGroupDialog(props: CreateGroupDialogProps) {
  if (!props.isOpen) return null
  return <CreateGroupDialogForm {...props} />
}

function CreateGroupDialogForm({
  isOpen,
  onClose,
  loadContacts,
  onCreateGroup,
}: CreateGroupDialogProps) {
  const nameId = useId()
  const descId = useId()
  const addPolicyId = useId()
  const approvalId = useId()
  const inviteLinksId = useId()

  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [contacts, setContacts] = useState<ContactDto[]>([])
  const [contactsLoading, setContactsLoading] = useState(true)
  const [selectedContactIds, setSelectedContactIds] = useState<string[]>([])
  const [whoCanAdd, setWhoCanAdd] = useState<GroupWhoPolicy>('admins')
  const [joinApproval, setJoinApproval] = useState(true)
  const [inviteLinksEnabled, setInviteLinksEnabled] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    let active = true
    loadContacts()
      .then((items) => {
        if (active) setContacts(items)
      })
      .catch(() => {
        if (active) setContacts([])
      })
      .finally(() => {
        if (active) setContactsLoading(false)
      })
    return () => {
      active = false
    }
  }, [loadContacts])

  const toggleContact = (contactId: string) => {
    setSelectedContactIds((prev) =>
      prev.includes(contactId) ? prev.filter((id) => id !== contactId) : [...prev, contactId],
    )
  }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    const cleanName = name.trim()
    if (!cleanName) {
      setErrorMsg('Group name is required.')
      return
    }
    setSubmitting(true)
    setErrorMsg(null)
    try {
      await onCreateGroup({
        name: cleanName,
        description: description.trim(),
        member_contact_ids: selectedContactIds,
        who_can_add_members: whoCanAdd,
        who_can_edit_info: 'admins',
        join_approval_required: joinApproval,
        invite_links_enabled: inviteLinksEnabled,
      })
      onClose()
    } catch (err: unknown) {
      setErrorMsg(
        err instanceof ApiClientError ? err.message : 'Could not create group right now.',
      )
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      title="Create new group"
      description="Only accepted contacts can be selected as initial members, subject to their group-add privacy settings."
      size="md"
    >
      <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
        <Input
          id={nameId}
          label="Group name"
          maxLength={100}
          placeholder="e.g. Architecture Review"
          value={name}
          onChange={(e) => {
            setName(e.target.value)
            if (errorMsg) setErrorMsg(null)
          }}
        />

        <div className="space-y-1.5">
          <label htmlFor={descId} className="block text-sm font-medium text-ink-primary">
            Description (optional)
          </label>
          <textarea
            id={descId}
            rows={2}
            maxLength={300}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Purpose or guidelines for members"
            className="w-full rounded-[var(--radius-md)] border border-strong bg-surface px-3 py-2 text-sm text-ink-primary placeholder:text-ink-muted focus:outline-none focus:border-accent focus:ring-2 focus:ring-accent/20"
          />
        </div>

        <fieldset className="space-y-2">
          <legend className="text-sm font-medium text-ink-primary">
            Select initial contacts ({selectedContactIds.length})
          </legend>
          {contactsLoading ? (
            <p className="text-xs text-ink-muted">Loading accepted contacts...</p>
          ) : contacts.length === 0 ? (
            <p className="text-xs text-ink-muted">
              No accepted contacts yet. You can create the group now and invite members later.
            </p>
          ) : (
            <div className="max-h-40 overflow-y-auto rounded-[var(--radius-md)] border border-hairline divide-y divide-hairline">
              {contacts.map((contact) => {
                const checked = selectedContactIds.includes(contact.id)
                return (
                  <label
                    key={contact.id}
                    className="flex items-center justify-between gap-3 px-3 py-2 text-sm cursor-pointer hover:bg-subtle"
                  >
                    <span className="truncate font-medium text-ink-primary">
                      {contact.effective_name}
                    </span>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleContact(contact.id)}
                      className="h-4 w-4 accent-[var(--accent)]"
                    />
                  </label>
                )
              })}
            </div>
          )}
        </fieldset>

        <div className="rounded-[var(--radius-md)] border border-hairline bg-canvas/60 p-3 space-y-2.5">
          <p className="text-xs font-semibold text-ink-primary">Default privacy controls</p>
          <div className="space-y-1">
            <label htmlFor={addPolicyId} className="block text-xs text-ink-secondary">
              Who can add members
            </label>
            <select
              id={addPolicyId}
              value={whoCanAdd}
              onChange={(e) => setWhoCanAdd(e.target.value as GroupWhoPolicy)}
              className="w-full h-9 rounded-[var(--radius-md)] border border-strong bg-surface px-2.5 text-xs text-ink-primary"
            >
              <option value="admins">Admins only (recommended)</option>
              <option value="all_members">All members</option>
            </select>
          </div>
          <label
            htmlFor={approvalId}
            className="flex items-center justify-between gap-2 text-xs text-ink-primary cursor-pointer"
          >
            <span>Require admin approval for invite link requests</span>
            <input
              id={approvalId}
              type="checkbox"
              checked={joinApproval}
              onChange={(e) => setJoinApproval(e.target.checked)}
              className="h-4 w-4 accent-[var(--accent)]"
            />
          </label>
          <label
            htmlFor={inviteLinksId}
            className="flex items-center justify-between gap-2 text-xs text-ink-primary cursor-pointer"
          >
            <span>Enable revocable invite links &amp; QR payloads</span>
            <input
              id={inviteLinksId}
              type="checkbox"
              checked={inviteLinksEnabled}
              onChange={(e) => setInviteLinksEnabled(e.target.checked)}
              className="h-4 w-4 accent-[var(--accent)]"
            />
          </label>
        </div>

        {errorMsg && (
          <p role="alert" className="text-xs font-medium text-danger">
            {errorMsg}
          </p>
        )}

        <div className="flex justify-end gap-2 pt-2 border-t border-hairline">
          <Button type="button" variant="secondary" onClick={onClose} disabled={submitting}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            loading={submitting}
            leftIcon={<Users className="h-4 w-4" aria-hidden="true" />}
          >
            Create group
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
