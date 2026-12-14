import type { AudioCallDto } from '../../lib/apiClient'

export type CallsTab = 'all' | 'groups' | 'missed'

export type CallUiPhase =
  | 'idle'
  | 'requesting_mic'
  | 'initiating'
  | 'outgoing_ringing'
  | 'incoming_ringing'
  | 'connecting_audio'
  | 'connected'
  | 'reconnecting'
  | 'ended'
  | 'failed'

export type CallConnectionQualityLevel = 'excellent' | 'good' | 'poor' | 'lost' | 'unknown'

export interface AudioOutputDeviceOption {
  deviceId: string
  label: string
}

export interface SdkLiveParticipantAudioState {
  displayName: string
  isMuted: boolean
  isSpeaking: boolean
  isSelf: boolean
}

export function formatCallDuration(totalSeconds: number | null | undefined): string {
  if (typeof totalSeconds !== 'number' || !Number.isFinite(totalSeconds) || totalSeconds < 0) {
    return '00:00'
  }
  const whole = Math.floor(totalSeconds)
  const hrs = Math.floor(whole / 3600)
  const mins = Math.floor((whole % 3600) / 60)
  const secs = whole % 60
  if (hrs > 0) {
    return `${hrs}:${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`
  }
  return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`
}

export function formatCallTimestamp(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date)
}

export function getCallOutcomeMeta(call: AudioCallDto): {
  label: string
  variant: 'neutral' | 'success' | 'warning' | 'danger' | 'accent'
} {
  switch (call.status) {
    case 'ended':
      return {
        label:
          typeof call.duration_seconds === 'number' && call.duration_seconds > 0
            ? formatCallDuration(call.duration_seconds)
            : 'Ended',
        variant: 'neutral',
      }
    case 'missed':
      return {
        label: call.direction === 'incoming' ? 'Missed' : 'No answer',
        variant: 'danger',
      }
    case 'rejected':
      return { label: 'Declined', variant: 'danger' }
    case 'cancelled':
      return { label: 'Cancelled', variant: 'neutral' }
    case 'failed':
      return { label: 'Failed', variant: 'warning' }
    case 'accepted':
    case 'active':
      return { label: 'Connected', variant: 'success' }
    case 'reconnecting':
      return { label: 'Reconnecting', variant: 'warning' }
    case 'ringing':
    case 'initiated':
      return { label: 'Ringing', variant: 'accent' }
    default:
      return { label: call.status, variant: 'neutral' }
  }
}
