import { useId, useState, type FormEvent } from 'react'
import { Check, Copy, QrCode, ShieldAlert } from 'lucide-react'
import { Button, Dialog } from '../../../components/ui'
import { type ReportCategory, type SafetyTargetType } from '../../../lib/apiClient'
import { REPORT_CATEGORY_OPTIONS } from '../types'

export interface InviteTokenRevealBoxProps {
  title: string
  subtitle: string
  token: string
  qrPayload?: string
  onDismiss?: () => void
}

export function InviteTokenRevealBox({
  title,
  subtitle,
  token,
  qrPayload,
  onDismiss,
}: InviteTokenRevealBoxProps) {
  const [copiedField, setCopiedField] = useState<'token' | 'qr' | null>(null)

  const handleCopy = async (value: string, field: 'token' | 'qr') => {
    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(value)
      }
      setCopiedField(field)
      globalThis.setTimeout(() => setCopiedField(null), 2000)
    } catch {
      // Clipboard API may be unavailable in restricted contexts; token remains selectable.
    }
  }

  return (
    <div
      role="status"
      aria-live="polite"
      className="rounded-[var(--radius-md)] border border-accent/35 bg-accent-subtle/60 p-4 space-y-3"
    >
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-sm font-semibold text-ink-primary">{title}</p>
          <p className="text-xs text-ink-secondary mt-0.5">{subtitle}</p>
        </div>
        {onDismiss && (
          <Button size="sm" variant="ghost" onClick={onDismiss}>
            Hide
          </Button>
        )}
      </div>

      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-sm)] border border-hairline bg-surface px-3 py-2">
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-medium text-ink-muted">Invitation token</p>
            <code className="block truncate text-xs text-ink-primary select-all">{token}</code>
          </div>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void handleCopy(token, 'token')}
            leftIcon={
              copiedField === 'token' ? (
                <Check className="h-3.5 w-3.5" aria-hidden="true" />
              ) : (
                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
              )
            }
          >
            {copiedField === 'token' ? 'Copied' : 'Copy token'}
          </Button>
        </div>

        {qrPayload && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-sm)] border border-hairline bg-surface px-3 py-2">
            <div className="min-w-0 flex-1">
              <p className="text-[11px] font-medium text-ink-muted inline-flex items-center gap-1">
                <QrCode className="h-3 w-3" aria-hidden="true" />
                QR / deep-link payload
              </p>
              <code className="block truncate text-xs text-ink-primary select-all">{qrPayload}</code>
            </div>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => void handleCopy(qrPayload, 'qr')}
              leftIcon={
                copiedField === 'qr' ? (
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                ) : (
                  <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                )
              }
            >
              {copiedField === 'qr' ? 'Copied' : 'Copy payload'}
            </Button>
          </div>
        )}
      </div>
    </div>
  )
}

export interface ReportUserDialogProps {
  isOpen: boolean
  targetDisplayName: string
  targetType: SafetyTargetType | null
  targetId: string | null
  groupId?: string
  onClose: () => void
  onSubmit: (payload: {
    target_type: SafetyTargetType
    target_id: string
    group_id?: string
    category: ReportCategory
    description: string
  }) => Promise<void>
}

export function ReportUserDialog(props: ReportUserDialogProps) {
  if (!props.isOpen || !props.targetId || !props.targetType) return null
  return (
    <ReportUserDialogForm
      key={`${props.targetType}:${props.targetId}`}
      {...props}
      targetType={props.targetType}
      targetId={props.targetId}
    />
  )
}

function ReportUserDialogForm({
  isOpen,
  targetDisplayName,
  targetType,
  targetId,
  groupId,
  onClose,
  onSubmit,
}: ReportUserDialogProps & { targetType: SafetyTargetType; targetId: string }) {
  const categoryId = useId()
  const descId = useId()

  const [category, setCategory] = useState<ReportCategory>('spam')
  const [description, setDescription] = useState('')
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    const trimmed = description.trim()
    if (!trimmed) {
      setErrorMsg('Please describe the safety issue before submitting.')
      return
    }
    setSubmitting(true)
    setErrorMsg(null)
    try {
      await onSubmit({
        target_type: targetType,
        target_id: targetId,
        group_id: groupId,
        category,
        description: trimmed,
      })
      onClose()
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : 'Unable to submit report right now.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      title={`Report ${targetDisplayName || 'user'}`}
      description="Reports are confidentially reviewed by moderators and never expose your report history to other users."
      size="md"
    >
      <form id="safety-report-form" onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
        <div className="space-y-1.5">
          <label htmlFor={categoryId} className="block text-sm font-medium text-ink-primary">
            Reason
          </label>
          <select
            id={categoryId}
            value={category}
            onChange={(e) => setCategory(e.target.value as ReportCategory)}
            disabled={submitting}
            className="w-full h-10 rounded-[var(--radius-md)] border border-strong bg-surface px-3 text-sm text-ink-primary focus:outline-none focus:border-accent focus:ring-2 focus:ring-accent/20"
          >
            {REPORT_CATEGORY_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="space-y-1.5">
          <label htmlFor={descId} className="block text-sm font-medium text-ink-primary">
            Details
          </label>
          <textarea
            id={descId}
            rows={4}
            maxLength={500}
            value={description}
            onChange={(e) => {
              setDescription(e.target.value)
              if (errorMsg) setErrorMsg(null)
            }}
            disabled={submitting}
            placeholder="Describe what happened without including personal phone numbers."
            className="w-full rounded-[var(--radius-md)] border border-strong bg-surface px-3 py-2 text-sm text-ink-primary placeholder:text-ink-muted focus:outline-none focus:border-accent focus:ring-2 focus:ring-accent/20"
          />
          <div className="flex items-center justify-between text-xs text-ink-muted">
            <span>Sensitive tokens and phone patterns are automatically scrubbed.</span>
            <span className="tabular-nums-strict">{description.length}/500</span>
          </div>
        </div>

        {errorMsg && (
          <p role="alert" className="text-xs font-medium text-danger">
            {errorMsg}
          </p>
        )}

        <div className="flex items-center justify-end gap-2 pt-2 border-t border-hairline">
          <Button variant="secondary" type="button" onClick={onClose} disabled={submitting}>
            Cancel
          </Button>
          <Button
            variant="danger"
            type="submit"
            loading={submitting}
            leftIcon={<ShieldAlert className="h-4 w-4" aria-hidden="true" />}
          >
            Submit report
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
