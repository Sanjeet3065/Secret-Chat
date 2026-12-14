import {
  AlertCircle,
  Mic,
  MicOff,
  Phone,
  PhoneOff,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Users,
  Volume2,
  X,
} from 'lucide-react'
import { Avatar, Badge, Button, IconButton } from '../../components/ui'
import { useOptionalCall } from './callContextDef'
import { formatCallDuration } from './types'

export function CallOverlay() {
  const callCtx = useOptionalCall()
  if (!callCtx) return null

  const {
    activeCall,
    incomingWhileBusy,
    incomingGroupCalls,
    liveParticipants,
    uiPhase,
    callEncryptionStatus,
    isMuted,
    connectionQuality,
    audioOutputs,
    selectedOutputId,
    canSelectAudioOutput,
    autoplayBlocked,
    elapsedSeconds,
    callError,
    hasActiveOrRingingCall,
    startGroupAudioCall: _startGroupUnused,
    joinGroupAudioCall,
    declineGroupAudioCall,
    leaveGroupAudioCall,
    acceptIncomingCall,
    rejectIncomingCall,
    cancelOutgoingCall,
    endCurrentCall,
    toggleMute,
    selectAudioOutput,
    unlockAudio,
    clearFinishedCallBanner,
    dismissCallError,
  } = callCtx
  void _startGroupUnused

  const nextIncomingGroup = incomingGroupCalls[0] ?? null

  if (
    !activeCall &&
    !incomingWhileBusy &&
    !nextIncomingGroup &&
    uiPhase === 'idle' &&
    !callError
  ) {
    return null
  }

  const isGroupCall = activeCall?.call_scope === 'group'
  const peerName = activeCall?.peer_display_name ?? 'Member'
  const showQualityWarning =
    uiPhase === 'connected' && (connectionQuality === 'poor' || connectionQuality === 'lost')
  const joinedCount =
    activeCall?.active_participant_count ??
    (activeCall?.participants?.filter((p) => p.state === 'joined').length || 1)
  const maxParticipants = activeCall?.max_participants ?? 12

  const encryptionMode = callEncryptionStatus?.mode ?? 'dtls_srtp_transport'
  const encryptionBanner = (() => {
    switch (encryptionMode) {
      case 'sframe_e2ee_v1':
        return {
          label: callEncryptionStatus?.detail || 'E2EE Audio (SFrame)',
          toneClass: 'text-success',
          Icon: ShieldCheck,
        }
      case 'setting_up':
        return {
          label: 'Securing SFrame audio...',
          toneClass: 'text-accent',
          Icon: RefreshCw,
        }
      case 'unsupported_browser':
        return {
          label: 'Transport only (SFrame unsupported)',
          toneClass: 'text-warning',
          Icon: ShieldAlert,
        }
      case 'dtls_srtp_transport':
      default:
        return {
          label: 'WebRTC DTLS-SRTP',
          toneClass: 'text-accent',
          Icon: ShieldCheck,
        }
    }
  })()
  const EncryptionIcon = encryptionBanner.Icon

  const statusText = (() => {
    switch (uiPhase) {
      case 'requesting_mic':
        return 'Requesting microphone permission...'
      case 'initiating':
        return isGroupCall ? 'Preparing group audio call...' : 'Preparing audio call...'
      case 'outgoing_ringing':
        return isGroupCall
          ? `Calling group · ${joinedCount} in call`
          : 'Ringing...'
      case 'incoming_ringing':
        return isGroupCall ? 'Incoming group audio call' : 'Incoming audio call'
      case 'connecting_audio':
        return 'Connecting audio...'
      case 'connected':
        if (showQualityWarning) return 'Poor connection'
        return isGroupCall
          ? `${joinedCount} in call · Audio-only`
          : 'Connected · Audio-only'
      case 'reconnecting':
        return 'Reconnecting audio...'
      case 'ended':
        return 'Call ended'
      case 'failed':
        return 'Call failed'
      default:
        return ''
    }
  })()

  return (
    <div
      className="fixed bottom-16 right-3 left-3 sm:left-auto sm:bottom-5 sm:right-5 z-50 sm:w-[392px] space-y-2 pointer-events-none"
      aria-live="polite"
    >
      {nextIncomingGroup && nextIncomingGroup.group_id && (
        <section
          role="region"
          aria-label="Incoming group audio call"
          className="pointer-events-auto rounded-[var(--radius-lg)] border border-accent/40 bg-surface p-3.5 shadow-[var(--shadow-lg)] space-y-2.5"
        >
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 min-w-0">
              <div className="h-9 w-9 rounded-full bg-accent-subtle text-accent flex items-center justify-center shrink-0">
                <Users className="h-4 w-4" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <p className="text-sm font-semibold text-ink-primary truncate">
                  {nextIncomingGroup.group_name || nextIncomingGroup.peer_display_name}
                </p>
                <p className="text-xs text-ink-secondary truncate">
                  {nextIncomingGroup.initiator_display_name
                    ? `${nextIncomingGroup.initiator_display_name} started a group audio call`
                    : 'Incoming group audio call'}{' '}
                  · {nextIncomingGroup.active_participant_count ?? 1} in call
                </p>
              </div>
            </div>
            <Badge variant="success" size="sm">
              Audio-only
            </Badge>
          </div>
          <div className="flex items-center gap-2">
            <Button
              size="sm"
              variant="danger"
              className="flex-1"
              onClick={() =>
                void declineGroupAudioCall(
                  nextIncomingGroup.group_id as string,
                  nextIncomingGroup.id,
                )
              }
            >
              Decline
            </Button>
            <Button
              size="sm"
              variant="primary"
              className="flex-1"
              onClick={() =>
                void joinGroupAudioCall(
                  nextIncomingGroup.group_id as string,
                  nextIncomingGroup.id,
                )
              }
            >
              {hasActiveOrRingingCall ? 'Switch & Join' : 'Join call'}
            </Button>
          </div>
        </section>
      )}
      {incomingWhileBusy && (
        <section
          role="region"
          aria-label="Second incoming audio call"
          className="pointer-events-auto rounded-[var(--radius-lg)] border border-accent/40 bg-surface p-3.5 shadow-[var(--shadow-lg)]"
        >
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 min-w-0">
              <Avatar displayName={incomingWhileBusy.peer_display_name} size="sm" />
              <div className="min-w-0">
                <p className="text-sm font-semibold text-ink-primary truncate">
                  {incomingWhileBusy.peer_display_name}
                </p>
                <p className="text-xs text-ink-secondary">Incoming audio call</p>
              </div>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <Button
                size="sm"
                variant="danger"
                onClick={() => void rejectIncomingCall(incomingWhileBusy.id)}
              >
                Decline
              </Button>
              <Button
                size="sm"
                variant="primary"
                onClick={() => void acceptIncomingCall(incomingWhileBusy.id)}
              >
                Switch & Accept
              </Button>
            </div>
          </div>
        </section>
      )}

      {activeCall || uiPhase !== 'idle' || callError ? (
        <section
          role="region"
          aria-label="Audio call panel"
          className="pointer-events-auto rounded-[var(--radius-lg)] border border-hairline bg-surface p-4 shadow-[var(--shadow-lg)] space-y-3"
        >
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-center gap-3 min-w-0">
              {isGroupCall ? (
                <div className="h-10 w-10 rounded-full bg-accent-subtle text-accent flex items-center justify-center shrink-0">
                  <Users className="h-5 w-5" aria-hidden="true" />
                </div>
              ) : (
                <Avatar displayName={peerName} size="md" />
              )}
              <div className="min-w-0">
                <div className="flex items-center gap-1.5 flex-wrap">
                  <p className="text-sm font-semibold text-ink-primary truncate">{peerName}</p>
                  {isGroupCall && (
                    <Badge variant="neutral" size="sm">
                      Group
                    </Badge>
                  )}
                  <Badge variant="success" size="sm">
                    <Mic className="h-3 w-3" aria-hidden="true" />
                    <span>Audio-only</span>
                  </Badge>
                  <Badge
                    variant={encryptionMode === 'sframe_e2ee_v1' ? 'success' : 'neutral'}
                    size="sm"
                    data-testid="call-encryption-status"
                  >
                    <EncryptionIcon
                      className={`h-3 w-3 ${encryptionBanner.toneClass}`}
                      aria-hidden="true"
                    />
                    <span>{encryptionBanner.label}</span>
                  </Badge>
                </div>
                <p className="text-xs text-ink-secondary flex items-center gap-1.5 mt-0.5">
                  {uiPhase === 'reconnecting' && (
                    <RefreshCw className="h-3 w-3 animate-spin text-warning" aria-hidden="true" />
                  )}
                  <span>{statusText}</span>
                </p>
              </div>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              {(uiPhase === 'connected' || uiPhase === 'reconnecting') && (
                <span
                  data-testid="call-duration-timer"
                  className="rounded-[var(--radius-sm)] bg-subtle px-2 py-1 text-xs font-semibold text-ink-primary tabular-nums-strict"
                >
                  {formatCallDuration(elapsedSeconds)}
                </span>
              )}
              {(uiPhase === 'ended' || uiPhase === 'failed' || (!activeCall && callError)) && (
                <IconButton
                  label="Dismiss call notice"
                  size="sm"
                  onClick={activeCall ? clearFinishedCallBanner : dismissCallError}
                  icon={<X className="h-4 w-4" aria-hidden="true" />}
                />
              )}
            </div>
          </div>

          {callError && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-3 py-2 text-xs text-danger"
            >
              <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
              <span>{callError}</span>
            </div>
          )}

          {isGroupCall &&
            activeCall?.participants &&
            activeCall.participants.length > 0 &&
            (uiPhase === 'outgoing_ringing' ||
              uiPhase === 'connecting_audio' ||
              uiPhase === 'connected' ||
              uiPhase === 'reconnecting') && (
              <div className="rounded-[var(--radius-md)] border border-hairline bg-canvas p-2.5 space-y-1.5">
                <div className="flex items-center justify-between text-[11px] font-medium text-ink-muted">
                  <span>Participants</span>
                  <span className="tabular-nums-strict">
                    {joinedCount} / {maxParticipants}
                  </span>
                </div>
                <ul
                  aria-label="Group audio call participants"
                  className="max-h-32 overflow-y-auto space-y-1"
                >
                  {activeCall.participants.map((p, idx) => {
                    const sdkMatch = liveParticipants.find((s) =>
                      p.is_self
                        ? s.isSelf
                        : !s.isSelf && s.displayName === p.display_name,
                    )
                    const participantMuted = p.is_self
                      ? isMuted
                      : sdkMatch?.isMuted ?? false
                    const participantSpeaking = Boolean(sdkMatch?.isSpeaking && !participantMuted)
                    return (
                      <li
                        key={`${p.display_name}-${idx}`}
                        className="flex items-center justify-between gap-2 text-xs text-ink-primary"
                      >
                        <span className="truncate">
                          {p.display_name}
                          {p.is_self ? ' (You)' : ''}
                        </span>
                        <span className="inline-flex items-center gap-1.5 shrink-0 text-[11px] text-ink-secondary">
                          <span>
                            {p.state === 'joined'
                              ? participantSpeaking
                                ? 'Speaking'
                                : 'In call'
                              : p.state === 'disconnected'
                                ? 'Reconnecting'
                                : 'Ringing'}
                          </span>
                          {p.state === 'joined' &&
                            (participantMuted ? (
                              <MicOff className="h-3 w-3 text-danger" aria-hidden="true" />
                            ) : (
                              <Mic
                                className={`h-3 w-3 ${participantSpeaking ? 'text-success' : 'text-accent'}`}
                                aria-hidden="true"
                              />
                            ))}
                        </span>
                      </li>
                    )
                  })}
                </ul>
              </div>
            )}

          {autoplayBlocked && (
            <div className="flex items-center justify-between gap-2 rounded-[var(--radius-md)] border border-warning/40 bg-warning-bg px-3 py-2 text-xs text-warning">
              <span>Browser paused remote audio playback.</span>
              <Button size="sm" variant="secondary" onClick={() => void unlockAudio()}>
                Enable audio
              </Button>
            </div>
          )}

          {uiPhase === 'incoming_ringing' && (
            <div className="flex items-center gap-2 pt-1">
              <Button
                variant="danger"
                size="md"
                className="flex-1"
                onClick={() => void rejectIncomingCall()}
                leftIcon={<PhoneOff className="h-4 w-4" aria-hidden="true" />}
              >
                Decline
              </Button>
              <Button
                variant="primary"
                size="md"
                className="flex-1"
                onClick={() => void acceptIncomingCall()}
                leftIcon={<Phone className="h-4 w-4" aria-hidden="true" />}
              >
                Accept
              </Button>
            </div>
          )}

          {(uiPhase === 'requesting_mic' ||
            uiPhase === 'initiating' ||
            (uiPhase === 'outgoing_ringing' && !isGroupCall)) && (
            <div className="flex items-center justify-between gap-2 pt-1">
              <span className="text-[11px] text-ink-muted inline-flex items-center gap-1">
                <EncryptionIcon
                  className={`h-3.5 w-3.5 ${encryptionBanner.toneClass}`}
                  aria-hidden="true"
                />
                <span>{encryptionBanner.label}</span>
              </span>
              <Button
                variant="danger"
                size="sm"
                onClick={() => void cancelOutgoingCall()}
                leftIcon={<PhoneOff className="h-3.5 w-3.5" aria-hidden="true" />}
              >
                Cancel call
              </Button>
            </div>
          )}

          {((uiPhase === 'outgoing_ringing' && isGroupCall) ||
            uiPhase === 'connecting_audio' ||
            uiPhase === 'connected' ||
            uiPhase === 'reconnecting') && (
            <div className="space-y-2.5 pt-1">
              <div className="flex items-center gap-2">
                <Button
                  variant={isMuted ? 'secondary' : 'ghost'}
                  size="sm"
                  aria-pressed={isMuted}
                  onClick={() => void toggleMute()}
                  className="flex-1 border border-hairline"
                  leftIcon={
                    isMuted ? (
                      <MicOff className="h-4 w-4 text-danger" aria-hidden="true" />
                    ) : (
                      <Mic className="h-4 w-4 text-accent" aria-hidden="true" />
                    )
                  }
                >
                  {isMuted ? 'Unmute mic' : 'Mute mic'}
                </Button>
                {isGroupCall ? (
                  <>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => void leaveGroupAudioCall()}
                      leftIcon={<PhoneOff className="h-4 w-4" aria-hidden="true" />}
                    >
                      Leave
                    </Button>
                    {activeCall?.can_end_call && (
                      <Button
                        variant="danger"
                        size="sm"
                        onClick={() => void endCurrentCall()}
                      >
                        End all
                      </Button>
                    )}
                  </>
                ) : (
                  <Button
                    variant="danger"
                    size="sm"
                    onClick={() => void endCurrentCall()}
                    leftIcon={<PhoneOff className="h-4 w-4" aria-hidden="true" />}
                  >
                    End call
                  </Button>
                )}
              </div>

              {canSelectAudioOutput && audioOutputs.length > 0 ? (
                <div className="flex items-center gap-2">
                  <Volume2 className="h-4 w-4 text-ink-muted shrink-0" aria-hidden="true" />
                  <label htmlFor="call-audio-output-select" className="sr-only">
                    Speaker output device
                  </label>
                  <select
                    id="call-audio-output-select"
                    value={selectedOutputId}
                    onChange={(ev) => void selectAudioOutput(ev.target.value)}
                    className="h-8 flex-1 rounded-[var(--radius-sm)] border border-hairline bg-canvas px-2 text-xs text-ink-primary focus:border-accent focus:outline-none"
                  >
                    {audioOutputs.map((dev) => (
                      <option key={dev.deviceId} value={dev.deviceId}>
                        {dev.label}
                      </option>
                    ))}
                  </select>
                </div>
              ) : (
                <p className="text-[11px] text-ink-muted flex items-center gap-1.5">
                  <Volume2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <span>Audio output follows system speaker routing</span>
                </p>
              )}
            </div>
          )}
        </section>
      ) : null}
    </div>
  )
}
