import { useId, useState, type FormEvent } from 'react'
import { Check, KeyRound, X } from 'lucide-react'
import { Badge, Button, Dialog, Input } from '../../../components/ui'
import {
  ApiClientError,
  type GroupInvitationDto,
  type RedeemGroupInvitationResultDto,
} from '../../../lib/apiClient'
import { formatShortDate } from '../../contacts/types'

export interface GroupInvitesModalProps {
  isOpen: boolean
  onClose: () => void
  pendingInvites: GroupInvitationDto[]
  onRedeem: (payload: {
    token?: string
    invitation_id?: string
    note?: string
  }) => Promise<RedeemGroupInvitationResultDto>
  onDeclineDirect: (invitationId: string) => Promise<void>
}

export function GroupInvitesModal(props: GroupInvitesModalProps) {
  if (!props.isOpen) return null
  return <GroupInvitesModalForm {...props} />
}

function GroupInvitesModalForm({
  isOpen,
  onClose,
  pendingInvites,
  onRedeem,
  onDeclineDirect,
}: GroupInvitesModalProps) {
  const tokenId = useId()
  const noteId = useId()

  const [token, setToken] = useState('')
  const [note, setNote] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const handleRedeemToken = async (e: FormEvent) => {
    e.preventDefault()
    const cleaned = token.trim()
    if (!cleaned) {
      setErrorMsg('Paste a group invite token or pmp:// QR link payload.')
      return
    }
    setSubmitting(true)
    setErrorMsg(null)
    try {
      await onRedeem({ token: cleaned, note: note.trim() })
      onClose()
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiClientError ? err.message : 'Unable to redeem group invite.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      title="Group invitations & join"
      description="Respond to direct group invitations or paste a group link / QR token."
      size="md"
    >
      <div className="space-y-5">
        <section className="space-y-2.5">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
            Pending direct invitations ({pendingInvites.length})
          </h3>
          {pendingInvites.length === 0 ? (
            <p className="text-xs text-ink-muted">No pending direct invitations right now.</p>
          ) : (
            <ul className="rounded-[var(--radius-md)] border border-hairline divide-y divide-hairline">
              {pendingInvites.map((inv) => (
                <li
                  key={inv.id}
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-medium text-ink-primary truncate">
                        {inv.group_name}
                      </span>
                      <Badge variant="accent">Direct invite</Badge>
                    </div>
                    {inv.expires_at && (
                      <p className="text-xs text-ink-muted">
                        Expires {formatShortDate(inv.expires_at)}
                      </p>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={busyId === inv.id}
                      onClick={async () => {
                        setBusyId(inv.id)
                        try {
                          await onRedeem({ invitation_id: inv.id })
                        } finally {
                          setBusyId(null)
                        }
                      }}
                      leftIcon={<Check className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      Join
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busyId === inv.id}
                      onClick={async () => {
                        setBusyId(inv.id)
                        try {
                          await onDeclineDirect(inv.id)
                        } finally {
                          setBusyId(null)
                        }
                      }}
                      leftIcon={<X className="h-3.5 w-3.5" aria-hidden="true" />}
                    >
                      Decline
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        <form
          onSubmit={(e) => void handleRedeemToken(e)}
          className="space-y-3 border-t border-hairline pt-4"
        >
          <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
            Join with invite token or QR link
          </h3>
          <Input
            id={tokenId}
            label="Group invite token"
            placeholder="Paste token or pmp://invite/group?token=..."
            value={token}
            onChange={(e) => {
              setToken(e.target.value)
              if (errorMsg) setErrorMsg(null)
            }}
            error={errorMsg ?? undefined}
          />
          <Input
            id={noteId}
            label="Note for admins (optional)"
            placeholder="Used if the group requires join approval"
            maxLength={160}
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={onClose}>
              Close
            </Button>
            <Button
              type="submit"
              variant="primary"
              loading={submitting}
              leftIcon={<KeyRound className="h-4 w-4" aria-hidden="true" />}
            >
              Join group
            </Button>
          </div>
        </form>
      </div>
    </Dialog>
  )
}
