import type { ReportCategory } from '../../lib/apiClient'

export type ContactsTabId = 'contacts' | 'requests' | 'invitations' | 'discover' | 'blocked'

export const REPORT_CATEGORY_OPTIONS: Array<{ value: ReportCategory; label: string }> = [
  { value: 'spam', label: 'Spam or unsolicited contact' },
  { value: 'harassment', label: 'Harassment or intimidation' },
  { value: 'impersonation', label: 'Impersonation' },
  { value: 'abusive_behavior', label: 'Abusive behavior' },
  { value: 'suspicious_activity', label: 'Suspicious activity' },
  { value: 'other', label: 'Other safety concern' },
]

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return ''
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return ''
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  }).format(parsed)
}
