import { createContext, useContext } from 'react'
import type { AudioCallDto } from '../../lib/apiClient'
import type { CallMediaEncryptionUiStatus } from '../e2ee/types'
import type {
  AudioOutputDeviceOption,
  CallConnectionQualityLevel,
  CallUiPhase,
  SdkLiveParticipantAudioState,
} from './types'

export interface CallContextValue {
  activeCall: AudioCallDto | null
  incomingWhileBusy: AudioCallDto | null
  incomingGroupCalls: AudioCallDto[]
  activeGroupCallsByGroupId: Record<string, AudioCallDto>
  liveParticipants: SdkLiveParticipantAudioState[]
  uiPhase: CallUiPhase
  callEncryptionStatus?: CallMediaEncryptionUiStatus
  isMuted: boolean
  connectionQuality: CallConnectionQualityLevel
  audioOutputs: AudioOutputDeviceOption[]
  selectedOutputId: string
  canSelectAudioOutput: boolean
  autoplayBlocked: boolean
  elapsedSeconds: number
  callError: string | null
  hasActiveOrRingingCall: boolean
  startAudioCall: (conversationId: string) => Promise<void>
  startGroupAudioCall: (groupId: string) => Promise<void>
  joinGroupAudioCall: (groupId: string, callId: string) => Promise<void>
  declineGroupAudioCall: (groupId: string, callId: string) => Promise<void>
  leaveGroupAudioCall: () => Promise<void>
  acceptIncomingCall: (callId?: string) => Promise<void>
  rejectIncomingCall: (callId?: string) => Promise<void>
  cancelOutgoingCall: () => Promise<void>
  endCurrentCall: () => Promise<void>
  toggleMute: () => Promise<void>
  selectAudioOutput: (deviceId: string) => Promise<void>
  unlockAudio: () => Promise<void>
  dismissCallError: () => void
  clearFinishedCallBanner: () => void
}

export const CallContext = createContext<CallContextValue | undefined>(undefined)

export function useOptionalCall(): CallContextValue | undefined {
  return useContext(CallContext)
}

export function useCall(): CallContextValue {
  const ctx = useContext(CallContext)
  if (!ctx) {
    throw new Error('useCall must be used inside a CallProvider')
  }
  return ctx
}
