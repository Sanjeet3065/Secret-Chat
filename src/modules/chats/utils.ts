import { RefreshCw, Wifi, WifiOff } from 'lucide-react'
import { ApiClientError } from '../../lib/apiClient'
import { formatMessageTimestamp, type WsConnectionStatus } from './types'

export interface MergeableMessage {
  id: string
  client_message_id: string
  seq_num: number
  created_at: string
}

export function mergeSortedMessages<T extends MergeableMessage>(
  existing: T[],
  incoming: T[],
): T[] {
  const byId = new Map<string, T>()
  const clientIdToKey = new Map<string, string>()

  const upsert = (msg: T) => {
    const existingByClient = clientIdToKey.get(msg.client_message_id)
    if (existingByClient && existingByClient !== msg.id) {
      byId.delete(existingByClient)
    }
    const prev = byId.get(msg.id)
    if (prev && msg.seq_num === 0 && prev.seq_num > 0) {
      return
    }
    byId.set(msg.id, msg)
    clientIdToKey.set(msg.client_message_id, msg.id)
  }

  for (const m of existing) upsert(m)
  for (const m of incoming) upsert(m)

  return Array.from(byId.values()).sort((a, b) => {
    if (a.seq_num > 0 && b.seq_num > 0) return a.seq_num - b.seq_num
    if (a.seq_num === 0 && b.seq_num > 0) return 1
    if (b.seq_num === 0 && a.seq_num > 0) return -1
    return a.created_at.localeCompare(b.created_at)
  })
}

export function getApiErrorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiClientError ? err.message : fallback
}

export function formatConversationDate(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  if (d.toDateString() === now.toDateString()) {
    return formatMessageTimestamp(iso)
  }
  return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' }).format(d)
}

export function connectionStatusBadge(status: WsConnectionStatus) {
  switch (status) {
    case 'connected':
      return { label: 'Connected', variant: 'success' as const, icon: Wifi }
    case 'reconnecting':
    case 'connecting':
    case 'authenticating':
      return { label: 'Reconnecting', variant: 'warning' as const, icon: RefreshCw }
    case 'auth_failed':
      return { label: 'Sign-in required', variant: 'danger' as const, icon: WifiOff }
    default:
      return { label: 'Offline', variant: 'neutral' as const, icon: WifiOff }
  }
}
