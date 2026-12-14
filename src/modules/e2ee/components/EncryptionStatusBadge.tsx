import { KeyRound, Lock, RefreshCw, ShieldAlert, ShieldCheck } from 'lucide-react'
import { Badge } from '../../../components/ui/Badge'
import type { E2eeEncryptionStatus } from '../types'

export interface EncryptionStatusBadgeProps {
  status: E2eeEncryptionStatus | null | undefined
  onClick?: () => void
  compact?: boolean
}

function getStatusMeta(status: E2eeEncryptionStatus | null | undefined): {
  label: string
  variant: 'success' | 'accent' | 'danger' | 'warning' | 'neutral'
  Icon: typeof Lock
} {
  switch (status) {
    case 'encrypted':
      return { label: 'Verified E2EE', variant: 'success', Icon: ShieldCheck }
    case 'encrypted_unverified':
      return { label: 'Encrypted', variant: 'accent', Icon: Lock }
    case 'identity_changed':
      return { label: 'Key Changed', variant: 'danger', Icon: ShieldAlert }
    case 'rekey_required':
      return { label: 'Rekey Required', variant: 'warning', Icon: RefreshCw }
    case 'setup_incomplete':
    default:
      return { label: 'Not Encrypted', variant: 'neutral', Icon: KeyRound }
  }
}

export function EncryptionStatusBadge({
  status,
  onClick,
  compact = false,
}: EncryptionStatusBadgeProps) {
  const { label, variant, Icon } = getStatusMeta(status)
  const content = (
    <Badge variant={variant} className="inline-flex items-center gap-1.5 font-medium">
      <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      {!compact && <span>{label}</span>}
    </Badge>
  )

  if (onClick) {
    return (
      <button
        type="button"
        onClick={onClick}
        className="inline-flex items-center rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
        aria-label={`Encryption status: ${label}. Open security details`}
      >
        {content}
      </button>
    )
  }

  return content
}
