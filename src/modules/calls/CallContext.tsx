import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { useAuth, useToast } from '../../hooks/useAppContexts'
import {
  ApiClientError,
  backendApi,
  type AudioCallDto,
  type LiveKitCredentialsDto,
} from '../../lib/apiClient'
import { readApiEnvConfig } from '../../lib/env'
import { supabase } from '../../lib/supabase'
import type { ServerWsEvent } from '../chats/types'
import { getApiErrorMessage } from '../chats/utils'
import { ChatWebSocketClient, type WebSocketLike } from '../chats/wsClient'
import type { CallMediaEncryptionUiStatus } from '../e2ee/types'
import { useOptionalE2ee } from '../e2ee/useE2ee'
import { CallContext, type CallContextValue } from './callContextDef'
import {
  createBrowserLiveKitAdapter,
  type LiveKitAudioAdapter,
} from './livekitAudioAdapter'
import type {
  AudioOutputDeviceOption,
  CallConnectionQualityLevel,
  CallUiPhase,
  SdkLiveParticipantAudioState,
} from './types'

function isCallStatusActive(status: AudioCallDto['status']): boolean {
  return (
    status === 'initiated' ||
    status === 'ringing' ||
    status === 'accepted' ||
    status === 'active' ||
    status === 'reconnecting'
  )
}

function isCallStatusTerminal(status: AudioCallDto['status']): boolean {
  return (
    status === 'ended' ||
    status === 'rejected' ||
    status === 'cancelled' ||
    status === 'missed' ||
    status === 'failed'
  )
}

export interface CallProviderProps {
  children: ReactNode
  api?: typeof backendApi
  adapter?: LiveKitAudioAdapter
  wsBaseUrl?: string
  createWebSocket?: (url: string) => WebSocketLike
}

export function CallProvider({
  children,
  api = backendApi,
  adapter: adapterProp,
  wsBaseUrl,
  createWebSocket,
}: CallProviderProps) {
  const { status: authStatus } = useAuth()
  const { showToast } = useToast()

  const adapter = useMemo(
    () => adapterProp ?? createBrowserLiveKitAdapter(),
    [adapterProp],
  )
  const resolvedApiBase = wsBaseUrl ?? readApiEnvConfig().baseUrl
  const canConnect =
    authStatus === 'authenticated' && (api.isConfigured || Boolean(wsBaseUrl))

  const [activeCall, _setActiveCall] = useState<AudioCallDto | null>(null)
  const [incomingWhileBusy, _setIncomingWhileBusy] = useState<AudioCallDto | null>(null)
  const [incomingGroupCalls, setIncomingGroupCalls] = useState<AudioCallDto[]>([])
  const [activeGroupCallsByGroupId, setActiveGroupCallsByGroupId] = useState<
    Record<string, AudioCallDto>
  >({})
  const [liveParticipants, setLiveParticipants] = useState<SdkLiveParticipantAudioState[]>([])
  const [uiPhase, _setUiPhase] = useState<CallUiPhase>('idle')
  const [isMuted, setIsMuted] = useState(false)
  const [connectionQuality, setConnectionQuality] =
    useState<CallConnectionQualityLevel>('unknown')
  const [audioOutputs, setAudioOutputs] = useState<AudioOutputDeviceOption[]>([])
  const [selectedOutputId, setSelectedOutputId] = useState('')
  const [autoplayBlocked, setAutoplayBlocked] = useState(false)
  const [elapsedSeconds, setElapsedSeconds] = useState(0)
  const [callError, setCallError] = useState<string | null>(null)

  const activeCallRef = useRef<AudioCallDto | null>(null)
  const incomingWhileBusyRef = useRef<AudioCallDto | null>(null)
  const declinedGroupCallIdsRef = useRef<Set<string>>(new Set())
  const uiPhaseRef = useRef<CallUiPhase>('idle')

  const setActiveCall = useCallback(
    (next: AudioCallDto | null | ((prev: AudioCallDto | null) => AudioCallDto | null)) => {
      if (typeof next === 'function') {
        _setActiveCall((prev) => {
          const resolved = next(prev)
          activeCallRef.current = resolved
          return resolved
        })
      } else {
        activeCallRef.current = next
        _setActiveCall(next)
      }
    },
    [],
  )

  const setIncomingWhileBusy = useCallback(
    (next: AudioCallDto | null | ((prev: AudioCallDto | null) => AudioCallDto | null)) => {
      if (typeof next === 'function') {
        _setIncomingWhileBusy((prev) => {
          const resolved = next(prev)
          incomingWhileBusyRef.current = resolved
          return resolved
        })
      } else {
        incomingWhileBusyRef.current = next
        _setIncomingWhileBusy(next)
      }
    },
    [],
  )

  const setUiPhase = useCallback(
    (next: CallUiPhase | ((prev: CallUiPhase) => CallUiPhase)) => {
      if (typeof next === 'function') {
        _setUiPhase((prev) => {
          const resolved = next(prev)
          uiPhaseRef.current = resolved
          return resolved
        })
      } else {
        uiPhaseRef.current = next
        _setUiPhase(next)
      }
    },
    [],
  )
  const livekitCredsRef = useRef<LiveKitCredentialsDto | null>(null)
  const joinedCallIdRef = useRef<string | null>(null)
  const localTerminatingRef = useRef(false)
  const reconnectAttemptsRef = useRef(0)
  const tokenRefreshTimerRef = useRef<number | null>(null)
  const ringWatchdogTimerRef = useRef<number | null>(null)
  const finishedBannerTimerRef = useRef<number | null>(null)
  const wsClientRef = useRef<ChatWebSocketClient | null>(null)
  const sessionTokenRef = useRef<string | null>(null)

  const e2ee = useOptionalE2ee()
  const [callEncryptionStatus, setCallEncryptionStatus] = useState<CallMediaEncryptionUiStatus>({
    mode: 'dtls_srtp_transport',
    sframeKeyEpoch: 0,
    e2eeVerified: false,
    detail: 'WebRTC DTLS-SRTP',
  })
  const callKeyEpochRef = useRef<Record<string, number>>({})
  const callKeyAppliedRef = useRef<Set<string>>(new Set())

  useEffect(() => {
    activeCallRef.current = activeCall
  }, [activeCall])

  useEffect(() => {
    incomingWhileBusyRef.current = incomingWhileBusy
  }, [incomingWhileBusy])

  useEffect(() => {
    uiPhaseRef.current = uiPhase
  }, [uiPhase])

  useEffect(() => {
    if (authStatus !== 'authenticated' || !supabase) {
      sessionTokenRef.current = null
      return
    }
    let cancelled = false
    void supabase.auth.getSession().then(({ data }) => {
      if (!cancelled) {
        sessionTokenRef.current = data.session?.access_token ?? null
      }
    })
    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      sessionTokenRef.current = nextSession?.access_token ?? null
    })
    return () => {
      cancelled = true
      subscription.unsubscribe()
    }
  }, [authStatus])

  const clearTimers = useCallback(() => {
    if (tokenRefreshTimerRef.current !== null) {
      globalThis.clearTimeout(tokenRefreshTimerRef.current)
      tokenRefreshTimerRef.current = null
    }
    if (ringWatchdogTimerRef.current !== null) {
      globalThis.clearTimeout(ringWatchdogTimerRef.current)
      ringWatchdogTimerRef.current = null
    }
    if (finishedBannerTimerRef.current !== null) {
      globalThis.clearTimeout(finishedBannerTimerRef.current)
      finishedBannerTimerRef.current = null
    }
  }, [])

  const scheduleFinishedBannerAutoClear = useCallback(() => {
    if (finishedBannerTimerRef.current !== null) {
      globalThis.clearTimeout(finishedBannerTimerRef.current)
    }
    finishedBannerTimerRef.current = globalThis.setTimeout(() => {
      setActiveCall((curr) =>
        curr &&
        (curr.status === 'ended' ||
          curr.status === 'rejected' ||
          curr.status === 'cancelled' ||
          curr.status === 'missed' ||
          curr.status === 'failed')
          ? null
          : curr,
      )
      setUiPhase((phase) => (phase === 'ended' || phase === 'failed' ? 'idle' : phase))
    }, 3500)
  }, [setActiveCall, setUiPhase])

  const teardownMediaSession = useCallback(async () => {
    joinedCallIdRef.current = null
    livekitCredsRef.current = null
    callKeyAppliedRef.current.clear()
    if (tokenRefreshTimerRef.current !== null) {
      globalThis.clearTimeout(tokenRefreshTimerRef.current)
      tokenRefreshTimerRef.current = null
    }
    await adapter.disconnect()
    setLiveParticipants([])
    setIsMuted(false)
    setAutoplayBlocked(false)
    setConnectionQuality('unknown')
    setCallEncryptionStatus({
      mode: 'dtls_srtp_transport',
      sframeKeyEpoch: 0,
      e2eeVerified: false,
      detail: 'WebRTC DTLS-SRTP',
    })
  }, [adapter])

  const installAndApplyCallSframeKey = useCallback(
    async (callId: string, rawKey: Uint8Array, keyEpoch: number) => {
      try {
        const applied = (await adapter.setSframeEncryptionKey?.(rawKey)) ?? false
        if (applied) {
          const nextEpoch = Math.max(callKeyEpochRef.current[callId] ?? 0, keyEpoch)
          callKeyEpochRef.current[callId] = nextEpoch
          callKeyAppliedRef.current.add(callId)
          setCallEncryptionStatus({
            mode: 'sframe_e2ee_v1',
            sframeKeyEpoch: nextEpoch,
            e2eeVerified: true,
            detail: `E2EE Audio (SFrame epoch ${nextEpoch})`,
          })
        }
      } finally {
        rawKey.fill(0)
      }
    },
    [adapter],
  )

  const isCallE2eeEnforced = (call: AudioCallDto): boolean =>
    Boolean(
      call.e2ee_enabled ||
        call.sframe_required ||
        call.encryption_mode === 'sframe_e2ee_v1',
    )

  const obtainOrRotateCallSframeKey = useCallback(
    async (
      call: AudioCallDto,
      forceRotate = false,
    ): Promise<{ rawKey: Uint8Array; keyEpoch: number } | null> => {
      const enforced = isCallE2eeEnforced(call)
      const sframeSupported = (await adapter.isSframeSupported?.()) ?? false
      if (!sframeSupported) {
        setCallEncryptionStatus({
          mode: 'unsupported_browser',
          sframeKeyEpoch: 0,
          e2eeVerified: false,
          detail: enforced
            ? 'Blocked (SFrame E2EE required by chat)'
            : 'Transport only (SFrame unsupported)',
        })
        if (enforced) {
          throw new Error(
            'This encrypted chat requires browser SFrame/Encoded Streams support for audio calls.',
          )
        }
        return null
      }
      if (!e2ee?.isReady || e2ee.deviceIdentity?.trustState !== 'active') {
        setCallEncryptionStatus({
          mode: 'dtls_srtp_transport',
          sframeKeyEpoch: 0,
          e2eeVerified: false,
          detail: 'WebRTC DTLS-SRTP',
        })
        if (enforced) {
          throw new Error(
            'An active approved E2EE device is required to join end-to-end encrypted audio calls.',
          )
        }
        return null
      }

      setCallEncryptionStatus({
        mode: 'setting_up',
        sframeKeyEpoch: callKeyEpochRef.current[call.id] ?? 0,
        e2eeVerified: false,
        detail: 'Securing SFrame audio...',
      })

      if (!forceRotate) {
        const existing = await e2ee.fetchAndUnwrapCallSframeKey(call.id).catch(() => null)
        if (existing) {
          return existing
        }
      }

      const isInitiatorOrLeader =
        call.direction === 'outgoing' ||
        Boolean(call.is_initiator) ||
        call.my_role === 'caller' ||
        call.my_role === 'initiator' ||
        call.my_role === 'admin' ||
        forceRotate

      if (isInitiatorOrLeader) {
        const expectedEpoch = callKeyEpochRef.current[call.id] ?? call.sframe_key_epoch ?? 0
        const nextEpoch = Math.max(1, expectedEpoch + 1)
        const rawKey = new Uint8Array(32)
        globalThis.crypto.getRandomValues(rawKey)
        try {
          const confirmedEpoch = await e2ee.distributeCallSframeKey({
            callId: call.id,
            callScope: call.call_scope === 'group' ? 'group' : 'individual',
            conversationOrGroupId:
              call.call_scope === 'group'
                ? (call.group_id ?? call.conversation_id)
                : call.conversation_id,
            rawMediaKey: rawKey,
            keyEpoch: nextEpoch,
            expectedSframeKeyEpoch: expectedEpoch,
          })
          return { rawKey, keyEpoch: confirmedEpoch || nextEpoch }
        } catch (err) {
          rawKey.fill(0)
          if (err instanceof ApiClientError && err.status === 409) {
            const winner = await e2ee.fetchAndUnwrapCallSframeKey(call.id).catch(() => null)
            if (winner) {
              return winner
            }
          }
          if (enforced) {
            throw err instanceof Error
              ? err
              : new Error('Unable to distribute SFrame E2EE audio key.')
          }
          setCallEncryptionStatus({
            mode: 'dtls_srtp_transport',
            sframeKeyEpoch: 0,
            e2eeVerified: false,
            detail: 'WebRTC DTLS-SRTP',
          })
          return null
        }
      }

      if (enforced) {
        for (let attempt = 0; attempt < 3; attempt += 1) {
          await new Promise<void>((res) => globalThis.setTimeout(res, 200))
          const waited = await e2ee.fetchAndUnwrapCallSframeKey(call.id).catch(() => null)
          if (waited) {
            return waited
          }
        }
        throw new Error('Encrypted audio media key from initiator is not ready yet.')
      }
      return null
    },
    [adapter, e2ee],
  )

  const provisionOrFetchCallSframeKey = useCallback(
    async (call: AudioCallDto, forceRotate = false) => {
      try {
        const keyResult = await obtainOrRotateCallSframeKey(call, forceRotate)
        if (keyResult) {
          await installAndApplyCallSframeKey(call.id, keyResult.rawKey, keyResult.keyEpoch)
        }
      } catch (err) {
        if (isCallE2eeEnforced(call)) {
          const msg =
            err instanceof Error ? err.message : 'SFrame audio E2EE rotation failed.'
          setCallError(msg)
        }
      }
    },
    [installAndApplyCallSframeKey, obtainOrRotateCallSframeKey],
  )

  const fetchCallToken = useCallback(
    (call: AudioCallDto) =>
      call.call_scope === 'group' && call.group_id
        ? api.getGroupAudioCallToken(call.group_id, call.id)
        : api.getAudioCallToken(call.id),
    [api],
  )

  const sendConnectionState = useCallback(
    (call: AudioCallDto, connected: boolean) =>
      call.call_scope === 'group' && call.group_id
        ? api.updateGroupAudioCallConnection(call.group_id, call.id, connected)
        : api.updateAudioCallConnection(call.id, connected),
    [api],
  )

  const closeOrLeaveCallOnBackend = useCallback(
    async (call: AudioCallDto, reason: string, forceEndAll = false) => {
      if (call.call_scope === 'group' && call.group_id) {
        if (forceEndAll && call.can_end_call) {
          return api.endGroupAudioCall(call.group_id, call.id, reason)
        }
        return api.leaveGroupAudioCall(call.group_id, call.id)
      }
      return api.endAudioCall(call.id, reason)
    },
    [api],
  )

  const finishCallUi = useCallback(
    async (finalCall: AudioCallDto, targetPhase: 'ended' | 'failed', errMsg?: string) => {
      localTerminatingRef.current = true
      await teardownMediaSession()
      setActiveCall(finalCall)
      setUiPhase(targetPhase)
      if (errMsg) setCallError(errMsg)
      scheduleFinishedBannerAutoClear()
      localTerminatingRef.current = false
    },
    [scheduleFinishedBannerAutoClear, setActiveCall, setUiPhase, teardownMediaSession],
  )

  const connectRoomForCallRef = useRef<
    ((call: AudioCallDto, initialCreds: LiveKitCredentialsDto | null) => Promise<void>) | null
  >(null)

  const connectRoomForCall = useCallback(
    async (call: AudioCallDto, initialCreds: LiveKitCredentialsDto | null) => {
      if (joinedCallIdRef.current === call.id) return
      if (finishedBannerTimerRef.current !== null) {
        globalThis.clearTimeout(finishedBannerTimerRef.current)
        finishedBannerTimerRef.current = null
      }
      joinedCallIdRef.current = call.id
      reconnectAttemptsRef.current = 0
      setUiPhase(call.call_scope === 'group' && call.status === 'ringing' ? 'outgoing_ringing' : 'connecting_audio')

      try {
        let creds = initialCreds
        if (!creds || !creds.token || !creds.url) {
          const refreshed = await fetchCallToken(call)
          creds = refreshed.livekit
        }
        if (!creds || !creds.token || !creds.url) {
          throw new Error('Audio transport credentials unavailable.')
        }
        livekitCredsRef.current = creds

        const scheduleRefresh = (expiresIn: number) => {
          if (tokenRefreshTimerRef.current !== null) {
            globalThis.clearTimeout(tokenRefreshTimerRef.current)
          }
          const delayMs = Math.max(15_000, (expiresIn - 20) * 1000)
          tokenRefreshTimerRef.current = globalThis.setTimeout(async () => {
            const current = activeCallRef.current
            if (!current || !isCallStatusActive(current.status)) {
              return
            }
            try {
              const nextTok = await fetchCallToken(current)
              livekitCredsRef.current = nextTok.livekit
              if (nextTok.livekit?.expires_in) {
                scheduleRefresh(nextTok.livekit.expires_in)
              }
            } catch {
              // Refresh failure will be caught on reconnect if network drops cleanly.
            }
          }, delayMs)
        }
        scheduleRefresh(creds.expires_in)

        const enforced = isCallE2eeEnforced(call)
        let preKey: { rawKey: Uint8Array; keyEpoch: number } | null = null
        if (enforced || (typeof adapter.isSframeSupported === 'function' && e2ee?.isReady)) {
          preKey = await obtainOrRotateCallSframeKey(call, false)
        }
        try {
          const connectCallbacks: Parameters<LiveKitAudioAdapter['connectAudioOnly']>[2] = {
            onConnected: () => {
              if (joinedCallIdRef.current !== call.id) return
              const latest = activeCallRef.current ?? call
              if (latest.call_scope === 'group' && latest.status === 'ringing') {
                setUiPhase('outgoing_ringing')
              } else {
                setUiPhase('connected')
              }
              setElapsedSeconds((prev) => (prev > 0 ? prev : 0))
              if (latest.call_scope !== 'group' || latest.status !== 'ringing') {
                void sendConnectionState(latest, true).catch(() => {})
              }
            },
            onReconnecting: () => {
              if (joinedCallIdRef.current !== call.id) return
              setUiPhase('reconnecting')
              const latest = activeCallRef.current ?? call
              void sendConnectionState(latest, false).catch(() => {})
            },
            onReconnected: () => {
              if (joinedCallIdRef.current !== call.id) return
              reconnectAttemptsRef.current = 0
              const latest = activeCallRef.current ?? call
              setUiPhase(
                latest.call_scope === 'group' && latest.status === 'ringing'
                  ? 'outgoing_ringing'
                  : 'connected',
              )
              void sendConnectionState(latest, true).catch(() => {})
            },
            onDisconnected: () => {
              const current = activeCallRef.current
              if (
                localTerminatingRef.current ||
                !current ||
                current.id !== call.id ||
                !isCallStatusActive(current.status)
              ) {
                return
              }
              if (reconnectAttemptsRef.current < 2) {
                reconnectAttemptsRef.current += 1
                setUiPhase('reconnecting')
                void fetchCallToken(current)
                  .then(async (fresh) => {
                    const recoverable =
                      fresh.livekit &&
                      (fresh.call.status === 'accepted' ||
                        fresh.call.status === 'active' ||
                        fresh.call.status === 'reconnecting' ||
                        (fresh.call.call_scope === 'group' && fresh.call.status === 'ringing'))
                    if (!recoverable) {
                      await finishCallUi(fresh.call, 'ended')
                      return
                    }
                    joinedCallIdRef.current = null
                    await connectRoomForCallRef.current?.(fresh.call, fresh.livekit)
                  })
                  .catch(async () => {
                    await closeOrLeaveCallOnBackend(current, 'connection_failed').catch(() => {})
                    setUiPhase('failed')
                    setCallError('Audio connection dropped and could not recover.')
                    await teardownMediaSession()
                  })
              } else {
                void closeOrLeaveCallOnBackend(current, 'connection_failed')
                  .then((res) =>
                    finishCallUi(res.call, 'failed', 'Connection lost during audio call.'),
                  )
                  .catch(async () => {
                    await teardownMediaSession()
                    setUiPhase('failed')
                    setCallError('Connection lost during audio call.')
                  })
              }
            },
            onConnectionQualityChanged: (q) => setConnectionQuality(q),
            onMicrophoneStateChanged: (muted) => setIsMuted(muted),
            onAutoplayBlockedChanged: (blocked) => setAutoplayBlocked(blocked),
            onAudioError: (msg) => setCallError(msg),
            onDevicesChanged: (devs) => setAudioOutputs(devs),
            onParticipantsChanged: (parts) => setLiveParticipants(parts),
            onEncryptionStatusChanged: (enabled) => {
              if (enabled) {
                const ep = callKeyEpochRef.current[call.id] ?? 1
                setCallEncryptionStatus({
                  mode: 'sframe_e2ee_v1',
                  sframeKeyEpoch: ep,
                  e2eeVerified: true,
                  detail: `E2EE Audio (SFrame epoch ${ep})`,
                })
              } else if (callKeyAppliedRef.current.has(call.id)) {
                setCallEncryptionStatus({
                  mode: 'setting_up',
                  sframeKeyEpoch: callKeyEpochRef.current[call.id] ?? 0,
                  e2eeVerified: false,
                  detail: 'Securing SFrame audio...',
                })
              }
            },
            onEncryptionError: (msg) => {
              setCallError(msg)
            },
          }
          if (preKey) {
            await adapter.connectAudioOnly(creds.url, creds.token, connectCallbacks, {
              initialSframeKey: preKey.rawKey,
              requireSframe: enforced,
            })
          } else if (enforced) {
            await adapter.connectAudioOnly(creds.url, creds.token, connectCallbacks, {
              requireSframe: true,
            })
          } else {
            await adapter.connectAudioOnly(creds.url, creds.token, connectCallbacks)
          }
          if (preKey) {
            const nextEpoch = Math.max(callKeyEpochRef.current[call.id] ?? 0, preKey.keyEpoch)
            callKeyEpochRef.current[call.id] = nextEpoch
            callKeyAppliedRef.current.add(call.id)
            setCallEncryptionStatus({
              mode: 'sframe_e2ee_v1',
              sframeKeyEpoch: nextEpoch,
              e2eeVerified: true,
              detail: `E2EE Audio (SFrame epoch ${nextEpoch})`,
            })
          }
        } finally {
          preKey?.rawKey.fill(0)
        }
      } catch (err) {
        joinedCallIdRef.current = null
        const message =
          err instanceof Error
            ? err.message
            : getApiErrorMessage(err, 'Unable to connect audio room.')
        setCallError(message)
        try {
          const endRes = await closeOrLeaveCallOnBackend(call, 'media_failed')
          await finishCallUi(endRes.call, 'failed', message)
        } catch {
          await teardownMediaSession()
          setUiPhase('failed')
        }
      }
    },
    [
      adapter,
      closeOrLeaveCallOnBackend,
      e2ee?.isReady,
      fetchCallToken,
      finishCallUi,
      obtainOrRotateCallSframeKey,
      sendConnectionState,
      setUiPhase,
      teardownMediaSession,
    ],
  )

  useEffect(() => {
    connectRoomForCallRef.current = connectRoomForCall
  }, [connectRoomForCall])

  const upsertGroupCallBanner = useCallback((call: AudioCallDto) => {
    const gid = call.group_id
    if (!gid) return
    setActiveGroupCallsByGroupId((prev) => {
      if (isCallStatusTerminal(call.status)) {
        if (!(gid in prev)) return prev
        const next = { ...prev }
        delete next[gid]
        return next
      }
      return { ...prev, [gid]: call }
    })
  }, [])

  const removeGroupCallBanner = useCallback((groupId: string, callId?: string) => {
    setActiveGroupCallsByGroupId((prev) => {
      if (!(groupId in prev)) return prev
      if (callId && prev[groupId]?.id !== callId) return prev
      const next = { ...prev }
      delete next[groupId]
      return next
    })
    if (callId) {
      setIncomingGroupCalls((prev) => prev.filter((c) => c.id !== callId))
    } else {
      setIncomingGroupCalls((prev) => prev.filter((c) => c.group_id !== groupId))
    }
  }, [])

  const handleServerCallEvent = useCallback(
    (event: ServerWsEvent) => {
      switch (event.type) {
        case 'auth.ready': {
          const callIdBeforeSnapshot = activeCallRef.current?.id ?? null
          void api
            .getActiveAudioCall()
            .then((res) => {
              const grpList = res.active_group_calls ?? []
              setActiveGroupCallsByGroupId(() => {
                const next: Record<string, AudioCallDto> = {}
                for (const gc of grpList) {
                  if (gc.group_id) next[gc.group_id] = gc
                }
                return next
              })
              const recovered = res.active_call
              if (!recovered) {
                const curr = activeCallRef.current
                if (curr && curr.id === callIdBeforeSnapshot && isCallStatusActive(curr.status)) {
                  void finishCallUi({ ...curr, status: 'ended' }, 'ended')
                }
                return
              }
              if (recovered.call_scope === 'group') {
                // Multi-device safety: populate active banner on new tabs without auto-grabbing mic.
                if (joinedCallIdRef.current === recovered.id) {
                  setActiveCall(recovered)
                }
                return
              }
              setActiveCall(recovered)
              if (recovered.status === 'ringing' || recovered.status === 'initiated') {
                setUiPhase(
                  recovered.direction === 'incoming' ? 'incoming_ringing' : 'outgoing_ringing',
                )
              } else if (
                (recovered.status === 'accepted' || recovered.status === 'reconnecting') &&
                joinedCallIdRef.current !== recovered.id
              ) {
                void connectRoomForCall(recovered, livekitCredsRef.current)
              }
            })
            .catch(() => {})
          return
        }

        case 'call.incoming': {
          const incoming = event.call
          const current = activeCallRef.current
          if (finishedBannerTimerRef.current !== null) {
            globalThis.clearTimeout(finishedBannerTimerRef.current)
            finishedBannerTimerRef.current = null
          }
          if (
            current &&
            current.id !== incoming.id &&
            (uiPhaseRef.current === 'outgoing_ringing' ||
              uiPhaseRef.current === 'connecting_audio' ||
              uiPhaseRef.current === 'connected' ||
              uiPhaseRef.current === 'reconnecting')
          ) {
            setIncomingWhileBusy(incoming)
            return
          }
          setCallError(null)
          setElapsedSeconds(0)
          setActiveCall(incoming)
          setUiPhase('incoming_ringing')
          return
        }

        case 'call.ringing': {
          if (event.livekit) {
            livekitCredsRef.current = event.livekit
          }
          setActiveCall(event.call)
          if (uiPhaseRef.current === 'initiating' || uiPhaseRef.current === 'idle') {
            setUiPhase('outgoing_ringing')
          }
          return
        }

        case 'call.accepted': {
          if (incomingWhileBusyRef.current?.id === event.call.id) {
            setIncomingWhileBusy(null)
          }
          if (event.livekit) {
            livekitCredsRef.current = event.livekit
          }
          const curr = activeCallRef.current
          // If incoming call was answered on another session/device while this tab had no token,
          // dismiss ringing UI gracefully instead of grabbing the microphone unexpectedly.
          if (
            curr?.id === event.call.id &&
            uiPhaseRef.current === 'incoming_ringing' &&
            !event.livekit
          ) {
            setActiveCall(null)
            setUiPhase('idle')
            showToast({ title: 'Call answered on another device', variant: 'info' })
            return
          }
          setActiveCall(event.call)
          if (
            joinedCallIdRef.current !== event.call.id &&
            (event.call.status === 'accepted' || event.call.status === 'reconnecting')
          ) {
            void connectRoomForCall(event.call, event.livekit ?? livekitCredsRef.current)
          }
          return
        }

        case 'call.rejected': {
          if (incomingWhileBusyRef.current?.id === event.call.id) {
            setIncomingWhileBusy(null)
            return
          }
          void finishCallUi(
            event.call,
            'ended',
            event.call.direction === 'outgoing' ? 'Call was declined.' : undefined,
          )
          return
        }

        case 'call.cancelled':
        case 'call.missed': {
          if (incomingWhileBusyRef.current?.id === event.call.id) {
            setIncomingWhileBusy(null)
            return
          }
          void finishCallUi(event.call, 'ended')
          return
        }

        case 'call.ended': {
          if (incomingWhileBusyRef.current?.id === event.call.id) {
            setIncomingWhileBusy(null)
            return
          }
          const endNotice =
            event.reason === 'blocked'
              ? 'Call ended due to privacy block settings.'
              : event.reason === 'unavailable'
                ? 'Call could not continue.'
                : undefined
          void finishCallUi(event.call, 'ended', endNotice)
          return
        }

        case 'call.failed': {
          void finishCallUi(
            event.call,
            'failed',
            event.reason || 'Audio call failed due to network interruption.',
          )
          return
        }

        case 'call.reconnecting': {
          setActiveCall(event.call)
          if (uiPhaseRef.current === 'connected') {
            setUiPhase('reconnecting')
          }
          return
        }

        case 'call.state.sync': {
          if (Array.isArray(event.active_group_calls)) {
            setActiveGroupCallsByGroupId(() => {
              const next: Record<string, AudioCallDto> = {}
              for (const gc of event.active_group_calls ?? []) {
                if (gc.group_id) next[gc.group_id] = gc
              }
              return next
            })
          }
          const synced = event.call
          if (!synced) {
            const curr = activeCallRef.current
            if (curr) {
              void finishCallUi({ ...curr, status: 'ended' }, 'ended')
            }
            return
          }
          if (isCallStatusTerminal(synced.status)) {
            if (incomingWhileBusyRef.current?.id === synced.id) {
              setIncomingWhileBusy(null)
              return
            }
            if (activeCallRef.current?.id === synced.id) {
              void finishCallUi(synced, synced.status === 'failed' ? 'failed' : 'ended')
            }
            return
          }
          if (synced.call_scope === 'group' && joinedCallIdRef.current !== synced.id) {
            return
          }
          setActiveCall(synced)
          return
        }

        case 'group_call.incoming': {
          const gc = event.call
          upsertGroupCallBanner(gc)
          if (
            declinedGroupCallIdsRef.current.has(gc.id) ||
            joinedCallIdRef.current === gc.id ||
            gc.my_participant_state === 'joined'
          ) {
            return
          }
          if (finishedBannerTimerRef.current !== null) {
            globalThis.clearTimeout(finishedBannerTimerRef.current)
            finishedBannerTimerRef.current = null
          }
          setIncomingGroupCalls((prev) =>
            prev.some((c) => c.id === gc.id)
              ? prev.map((c) => (c.id === gc.id ? gc : c))
              : [gc, ...prev],
          )
          return
        }

        case 'group_call.ringing': {
          const gc = event.call
          upsertGroupCallBanner(gc)
          if (event.livekit && joinedCallIdRef.current !== gc.id) {
            livekitCredsRef.current = event.livekit
            setActiveCall(gc)
            void connectRoomForCall(gc, event.livekit)
          }
          return
        }

        case 'group_call.joined': {
          const gc = event.call
          upsertGroupCallBanner(gc)
          setIncomingGroupCalls((prev) => prev.filter((c) => c.id !== gc.id))
          if (!event.livekit && joinedCallIdRef.current !== gc.id) {
            showToast({ title: 'Group call joined on another device', variant: 'info' })
            return
          }
          if (event.livekit && joinedCallIdRef.current !== gc.id) {
            livekitCredsRef.current = event.livekit
            setActiveCall(gc)
            void connectRoomForCall(gc, event.livekit)
          }
          return
        }

        case 'group_call.participant_joined':
        case 'group_call.participant_left':
        case 'group_call.participant_updated': {
          const gc = event.call
          upsertGroupCallBanner(gc)
          if (
            event.type === 'group_call.participant_left' &&
            gc.my_participant_state === 'left' &&
            joinedCallIdRef.current === gc.id
          ) {
            void teardownMediaSession().then(() => {
              setActiveCall(null)
              setUiPhase('idle')
            })
            return
          }
          if (
            event.type === 'group_call.participant_left' &&
            event.call_e2ee_rotate_required &&
            activeCallRef.current?.id === gc.id
          ) {
            void provisionOrFetchCallSframeKey(gc, true)
          }
          if (
            event.type === 'group_call.participant_joined' &&
            isCallE2eeEnforced(gc) &&
            activeCallRef.current?.id === gc.id &&
            joinedCallIdRef.current === gc.id &&
            (gc.active_participant_count ?? 0) >= 2
          ) {
            const isPrimaryLeader = gc.is_initiator || gc.direction === 'outgoing'
            const alreadyHadMediaKey = (callKeyEpochRef.current[gc.id] ?? 0) >= 1
            if (isPrimaryLeader) {
              void provisionOrFetchCallSframeKey(gc, true)
            } else if (alreadyHadMediaKey && event.call_e2ee_rotate_required) {
              // F-13 fallback: if original initiator left earlier, an already-connected
              // participant rotates after a brief defer window using CAS on expected epoch.
              const prevEpoch = gc.sframe_key_epoch ?? callKeyEpochRef.current[gc.id] ?? 0
              globalThis.setTimeout(() => {
                const cur = activeCallRef.current
                if (
                  cur &&
                  cur.id === gc.id &&
                  joinedCallIdRef.current === gc.id &&
                  (callKeyEpochRef.current[gc.id] ?? 0) <= prevEpoch
                ) {
                  void provisionOrFetchCallSframeKey(cur, true)
                }
              }, 250)
            }
          }
          if (gc.my_participant_state === 'joined' && joinedCallIdRef.current !== gc.id) {
            setIncomingGroupCalls((prev) => prev.filter((c) => c.id !== gc.id))
          } else {
            setIncomingGroupCalls((prev) => prev.map((c) => (c.id === gc.id ? gc : c)))
          }
          if (activeCallRef.current?.id === gc.id) {
            setActiveCall(gc)
            if (
              uiPhaseRef.current === 'outgoing_ringing' &&
              (gc.status === 'active' || (gc.active_participant_count ?? 0) >= 2)
            ) {
              setUiPhase('connected')
            }
          }
          return
        }

        case 'group_call.reconnecting': {
          const gc = event.call
          upsertGroupCallBanner(gc)
          if (activeCallRef.current?.id === gc.id && uiPhaseRef.current === 'connected') {
            setActiveCall(gc)
            setUiPhase('reconnecting')
          }
          return
        }

        case 'group_call.declined': {
          declinedGroupCallIdsRef.current.add(event.call.id)
          setIncomingGroupCalls((prev) => prev.filter((c) => c.id !== event.call.id))
          return
        }

        case 'group_call.participant_removed': {
          if (event.self_removed) {
            removeGroupCallBanner(event.group_id, event.call.id)
            if (activeCallRef.current?.id === event.call.id) {
              void finishCallUi(
                { ...event.call, status: 'ended' },
                'ended',
                'Group call is no longer accessible.',
              )
            }
          } else {
            upsertGroupCallBanner(event.call)
            if (
              event.call_e2ee_rotate_required &&
              activeCallRef.current?.id === event.call.id
            ) {
              void provisionOrFetchCallSframeKey(event.call, true)
            }
          }
          return
        }

        case 'group.member.removed': {
          if (event.self_removed) {
            removeGroupCallBanner(event.group_id)
            const curr = activeCallRef.current
            if (curr && curr.call_scope === 'group' && curr.group_id === event.group_id) {
              void finishCallUi(
                { ...curr, status: 'ended' },
                'ended',
                'Group call ended because group membership changed.',
              )
            }
          }
          return
        }

        case 'group_call.ended':
        case 'group_call.missed':
        case 'group_call.failed': {
          const gc = event.call
          removeGroupCallBanner(event.group_id, gc.id)
          if (activeCallRef.current?.id === gc.id) {
            const eventReason = event.type === 'group_call.missed' ? undefined : event.reason
            const notice =
              event.type === 'group_call.failed'
                ? 'Group audio call failed due to network interruption.'
                : eventReason === 'blocked'
                  ? 'Call ended due to privacy block settings.'
                  : eventReason === 'unavailable'
                    ? 'Group call could not continue.'
                    : eventReason === 'group_deleted'
                      ? 'Group was removed.'
                      : undefined
            void finishCallUi(
              gc,
              event.type === 'group_call.failed' ? 'failed' : 'ended',
              notice,
            )
          }
          return
        }

        case 'group_call.state.sync': {
          if (event.call && !isCallStatusTerminal(event.call.status)) {
            upsertGroupCallBanner(event.call)
          } else {
            removeGroupCallBanner(event.group_id)
          }
          return
        }

        case 'call.e2ee_key': {
          if (e2ee && activeCallRef.current?.id === event.call_id) {
            void e2ee.unwrapIncomingCallKeyEvent(event).then((res) => {
              if (res) {
                return installAndApplyCallSframeKey(event.call_id, res.rawKey, res.keyEpoch)
              }
              return undefined
            })
          }
          return
        }

        case 'call.e2ee_rotate_required': {
          const curr = activeCallRef.current
          if (curr && curr.id === event.call_id && isCallStatusActive(curr.status)) {
            void provisionOrFetchCallSframeKey(curr, true)
          }
          return
        }

        case 'e2ee.device.approved':
        case 'e2ee.device.pending_approval':
        case 'e2ee.device.revoked':
        case 'e2ee.welcome.created':
        case 'e2ee.commit.created':
        case 'e2ee.rekey_required': {
          void e2ee?.handleWsE2eeEvent(event)
          return
        }
      }
    },
    [
      api,
      connectRoomForCall,
      e2ee,
      finishCallUi,
      installAndApplyCallSframeKey,
      provisionOrFetchCallSframeKey,
      removeGroupCallBanner,
      setActiveCall,
      setIncomingWhileBusy,
      setUiPhase,
      showToast,
      teardownMediaSession,
      upsertGroupCallBanner,
    ],
  )

  useEffect(() => {
    if (!canConnect || !resolvedApiBase) {
      wsClientRef.current?.disconnect()
      wsClientRef.current = null
      return
    }
    const client = new ChatWebSocketClient({
      apiBaseUrl: resolvedApiBase,
      mintTicket: () => api.getWsTicket(),
      onEvent: handleServerCallEvent,
      onStatusChange: () => {},
      createWebSocket,
    })
    wsClientRef.current = client
    client.connect()

    return () => {
      client.disconnect()
      wsClientRef.current = null
    }
  }, [api, canConnect, createWebSocket, handleServerCallEvent, resolvedApiBase])

  // Clean shutdown when user signs out
  useEffect(() => {
    if (authStatus === 'authenticated') return
    clearTimers()
    joinedCallIdRef.current = null
    livekitCredsRef.current = null
    const current = activeCallRef.current
    if (current && isCallStatusActive(current.status)) {
      void closeOrLeaveCallOnBackend(current, 'logout').catch(() => {})
    }
    void adapter.disconnect().finally(() => {
      setActiveCall(null)
      setIncomingWhileBusy(null)
      setIncomingGroupCalls([])
      setActiveGroupCallsByGroupId({})
      setLiveParticipants([])
      setUiPhase('idle')
      setIsMuted(false)
      setAutoplayBlocked(false)
      setConnectionQuality('unknown')
    })
  }, [
    adapter,
    authStatus,
    clearTimers,
    closeOrLeaveCallOnBackend,
    setActiveCall,
    setIncomingWhileBusy,
    setUiPhase,
  ])

  // Elapsed duration clock: runs STRICTLY ONLY once audio room is connected / reconnecting
  useEffect(() => {
    if (uiPhase !== 'connected' && uiPhase !== 'reconnecting') return
    const timer = globalThis.setInterval(() => {
      setElapsedSeconds((prev) => prev + 1)
    }, 1000)
    return () => globalThis.clearInterval(timer)
  }, [uiPhase])

  // Server ring-timeout reconciliation watchdog (in case WS frame missed)
  useEffect(() => {
    if (uiPhase !== 'outgoing_ringing' && uiPhase !== 'incoming_ringing') return
    const expiresAt = activeCall?.ring_expires_at
    if (!expiresAt) return
    const remainingMs = Math.min(
      2_147_000_000,
      Math.max(500, new Date(expiresAt).getTime() - Date.now() + 1000),
    )
    const id = globalThis.setTimeout(() => {
      void api
        .getActiveAudioCall()
        .then((res) => {
          if (!res.active_call && activeCallRef.current?.id === activeCall.id) {
            void finishCallUi({ ...activeCall, status: 'missed' }, 'ended')
          }
        })
        .catch(() => {})
    }, remainingMs)
    ringWatchdogTimerRef.current = id
    return () => globalThis.clearTimeout(id)
  }, [activeCall, api, finishCallUi, uiPhase])

  // Cleanup on browser tab close / pagehide cleanly
  useEffect(() => {
    const handlePageHide = () => {
      const current = activeCallRef.current
      const tok = sessionTokenRef.current
      if (!current || !resolvedApiBase || !tok || !isCallStatusActive(current.status)) {
        return
      }
      if (current.call_scope === 'group' && current.group_id) {
        try {
          void fetch(`${resolvedApiBase}/api/v1/groups/${current.group_id}/calls/${current.id}/leave/`, {
            method: 'POST',
            headers: {
              Authorization: `Bearer ${tok}`,
              'Content-Type': 'application/json',
            },
            keepalive: true,
          })
        } catch {
          // LiveKit departure cleanup handles sudden tab exit cleanly.
        }
        return
      }
      const actionPath =
        current.status === 'ringing' && current.direction === 'outgoing' ? 'cancel' : 'end'
      try {
        void fetch(`${resolvedApiBase}/api/v1/calls/${current.id}/${actionPath}/`, {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${tok}`,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({ reason: 'tab_closed' }),
          keepalive: true,
        })
      } catch {
        // LiveKit room empty_timeout + webhook handles missed cleanup if fetch skipped.
      }
    }
    window.addEventListener('pagehide', handlePageHide)
    return () => window.removeEventListener('pagehide', handlePageHide)
  }, [resolvedApiBase])

  const startAudioCall = useCallback(
    async (conversationId: string) => {
      if (!canConnect) {
        showToast({
          title: 'Calling unavailable',
          description: 'Backend API configuration is required for audio calls.',
          variant: 'warning',
        })
        return
      }
      const curr = activeCallRef.current
      if (curr && isCallStatusActive(curr.status)) {
        setCallError('End or leave your current call before starting a new call.')
        return
      }

      setCallError(null)
      setElapsedSeconds(0)
      setUiPhase('requesting_mic')
      try {
        // Explicit user-initiated audio-only microphone permission check + SDK warm load
        await adapter.requestMicrophonePermission()
        void import('livekit-client').catch(() => {})
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Microphone access is required for calling.'
        setCallError(msg)
        setUiPhase('idle')
        showToast({ title: 'Microphone access needed', description: msg, variant: 'danger' })
        return
      }

      setUiPhase('initiating')
      const cid =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `call-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
      try {
        const res = await api.initiateAudioCall({
          conversation_id: conversationId,
          client_call_id: cid,
        })
        livekitCredsRef.current = res.livekit
        setActiveCall(res.call)
        setUiPhase('outgoing_ringing')
      } catch (err) {
        const msg = getApiErrorMessage(err, 'Could not start audio call.')
        setCallError(msg)
        setUiPhase('idle')
        showToast({ title: 'Call failed to start', description: msg, variant: 'danger' })
      }
    },
    [adapter, api, canConnect, setActiveCall, setUiPhase, showToast],
  )

  const endCurrentCall = useCallback(async () => {
    const curr = activeCallRef.current
    if (!curr) return
    localTerminatingRef.current = true
    await teardownMediaSession()
    try {
      const res =
        curr.call_scope === 'group' && curr.group_id
          ? curr.can_end_call
            ? await api.endGroupAudioCall(curr.group_id, curr.id, 'hangup')
            : await api.leaveGroupAudioCall(curr.group_id, curr.id)
          : await api.endAudioCall(curr.id, 'hangup')
      if (res.call.group_id && isCallStatusTerminal(res.call.status)) {
        removeGroupCallBanner(res.call.group_id, res.call.id)
      }
      await finishCallUi(res.call, 'ended')
    } catch {
      await finishCallUi({ ...curr, status: 'ended' }, 'ended')
    }
  }, [api, finishCallUi, removeGroupCallBanner, teardownMediaSession])

  const leaveGroupAudioCall = useCallback(async () => {
    const curr = activeCallRef.current
    if (!curr || curr.call_scope !== 'group' || !curr.group_id) return
    localTerminatingRef.current = true
    await teardownMediaSession()
    try {
      const res = await api.leaveGroupAudioCall(curr.group_id, curr.id)
      if (isCallStatusTerminal(res.call.status)) {
        removeGroupCallBanner(curr.group_id, res.call.id)
        await finishCallUi(res.call, 'ended')
      } else {
        upsertGroupCallBanner(res.call)
        setActiveCall(null)
        setUiPhase('idle')
        showToast({ title: 'Left group audio call', variant: 'info' })
        localTerminatingRef.current = false
      }
    } catch {
      setActiveCall(null)
      setUiPhase('idle')
      localTerminatingRef.current = false
    }
  }, [
    api,
    finishCallUi,
    removeGroupCallBanner,
    setActiveCall,
    setUiPhase,
    showToast,
    teardownMediaSession,
    upsertGroupCallBanner,
  ])

  const startGroupAudioCall = useCallback(
    async (groupId: string) => {
      if (!canConnect) {
        showToast({
          title: 'Calling unavailable',
          description: 'Backend API configuration is required for group audio calls.',
          variant: 'warning',
        })
        return
      }
      const curr = activeCallRef.current
      if (curr && isCallStatusActive(curr.status)) {
        setCallError('End or leave your current call before starting a group call.')
        return
      }

      setCallError(null)
      setElapsedSeconds(0)
      setUiPhase('requesting_mic')
      try {
        await adapter.requestMicrophonePermission()
        void import('livekit-client').catch(() => {})
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Microphone access is required for calling.'
        setCallError(msg)
        setUiPhase('idle')
        showToast({ title: 'Microphone access needed', description: msg, variant: 'danger' })
        return
      }

      setUiPhase('initiating')
      const cid =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `grp-call-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
      try {
        const res = await api.initiateGroupAudioCall(groupId, { client_call_id: cid })
        livekitCredsRef.current = res.livekit
        upsertGroupCallBanner(res.call)
        setActiveCall(res.call)
        await connectRoomForCall(res.call, res.livekit)
      } catch (err) {
        const msg = getApiErrorMessage(err, 'Could not start group audio call.')
        setCallError(msg)
        setUiPhase('idle')
        showToast({ title: 'Group call failed to start', description: msg, variant: 'danger' })
      }
    },
    [
      adapter,
      api,
      canConnect,
      connectRoomForCall,
      setActiveCall,
      setUiPhase,
      showToast,
      upsertGroupCallBanner,
    ],
  )

  const joinGroupAudioCall = useCallback(
    async (groupId: string, callId: string) => {
      if (!canConnect) return
      setCallError(null)
      try {
        await adapter.requestMicrophonePermission()
        void import('livekit-client').catch(() => {})
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Microphone permission denied.'
        setCallError(msg)
        showToast({ title: 'Microphone access needed', description: msg, variant: 'danger' })
        return
      }

      const curr = activeCallRef.current
      if (curr && curr.id !== callId && isCallStatusActive(curr.status)) {
        if (curr.call_scope === 'group') {
          await leaveGroupAudioCall()
        } else {
          await endCurrentCall()
        }
      }

      setIncomingGroupCalls((prev) => prev.filter((c) => c.id !== callId))
      declinedGroupCallIdsRef.current.delete(callId)
      setUiPhase('connecting_audio')
      try {
        const res = await api.joinGroupAudioCall(groupId, callId)
        livekitCredsRef.current = res.livekit
        upsertGroupCallBanner(res.call)
        setActiveCall(res.call)
        setElapsedSeconds(0)
        await connectRoomForCall(res.call, res.livekit)
      } catch (err) {
        const msg = getApiErrorMessage(err, 'Could not join group audio call.')
        setCallError(msg)
        await finishCallUi(
          {
            ...(activeGroupCallsByGroupId[groupId] ?? {
              id: callId,
              conversation_id: groupId,
              group_id: groupId,
              call_scope: 'group',
              media_mode: 'audio_only',
              encryption_mode: 'dtls_srtp_transport',
              direction: 'incoming',
              my_role: 'member',
              peer_display_name: 'Group',
              status: 'ended',
              my_participant_state: '',
              peer_participant_state: '',
              initiated_at: new Date().toISOString(),
              ringing_at: null,
              ring_expires_at: new Date().toISOString(),
              accepted_at: null,
              connected_at: null,
              ended_at: null,
              duration_seconds: null,
              ended_by_me: false,
              end_reason: '',
              created_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
            }),
            status: 'ended',
          },
          'failed',
          msg,
        )
      }
    },
    [
      activeGroupCallsByGroupId,
      adapter,
      api,
      canConnect,
      connectRoomForCall,
      endCurrentCall,
      finishCallUi,
      leaveGroupAudioCall,
      setActiveCall,
      setUiPhase,
      showToast,
      upsertGroupCallBanner,
    ],
  )

  const declineGroupAudioCall = useCallback(
    async (groupId: string, callId: string) => {
      declinedGroupCallIdsRef.current.add(callId)
      setIncomingGroupCalls((prev) => prev.filter((c) => c.id !== callId))
      await api.declineGroupAudioCall(groupId, callId).catch(() => {})
    },
    [api],
  )

  const acceptIncomingCall = useCallback(
    async (callId?: string) => {
      const targetCall =
        callId && incomingWhileBusy?.id === callId
          ? incomingWhileBusy
          : activeCallRef.current
      if (!targetCall) return

      setCallError(null)
      try {
        await adapter.requestMicrophonePermission()
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Microphone permission denied.'
        setCallError(msg)
        showToast({ title: 'Microphone access needed', description: msg, variant: 'danger' })
        return
      }

      if (incomingWhileBusy && incomingWhileBusy.id === targetCall.id && activeCallRef.current) {
        await endCurrentCall()
        setIncomingWhileBusy(null)
      }

      setUiPhase('connecting_audio')
      try {
        const res = await api.acceptAudioCall(targetCall.id)
        livekitCredsRef.current = res.livekit
        setActiveCall(res.call)
        setElapsedSeconds(0)
        await connectRoomForCall(res.call, res.livekit)
      } catch (err) {
        const msg = getApiErrorMessage(err, 'Could not accept incoming call.')
        setCallError(msg)
        await finishCallUi({ ...targetCall, status: 'failed' }, 'failed', msg)
      }
    },
    [
      adapter,
      api,
      connectRoomForCall,
      endCurrentCall,
      finishCallUi,
      incomingWhileBusy,
      setActiveCall,
      setIncomingWhileBusy,
      setUiPhase,
      showToast,
    ],
  )

  const rejectIncomingCall = useCallback(
    async (callId?: string) => {
      if (callId && incomingWhileBusy?.id === callId) {
        setIncomingWhileBusy(null)
        await api.rejectAudioCall(callId).catch(() => {})
        return
      }
      const curr = activeCallRef.current
      if (!curr) return
      try {
        const res = await api.rejectAudioCall(curr.id)
        await finishCallUi(res.call, 'ended')
      } catch {
        await finishCallUi({ ...curr, status: 'rejected' }, 'ended')
      }
    },
    [api, finishCallUi, incomingWhileBusy, setIncomingWhileBusy],
  )

  const cancelOutgoingCall = useCallback(async () => {
    const curr = activeCallRef.current
    if (!curr) return
    localTerminatingRef.current = true
    await teardownMediaSession()
    try {
      const res = await api.cancelAudioCall(curr.id)
      await finishCallUi(res.call, 'ended')
    } catch {
      await finishCallUi({ ...curr, status: 'cancelled' }, 'ended')
    }
  }, [api, finishCallUi, teardownMediaSession])

  const toggleMute = useCallback(async () => {
    try {
      const nextMuted = await adapter.setMuted(!isMuted)
      setIsMuted(nextMuted)
    } catch (err) {
      setCallError(err instanceof Error ? err.message : 'Unable to toggle microphone mute.')
    }
  }, [adapter, isMuted])

  const selectAudioOutput = useCallback(
    async (deviceId: string) => {
      try {
        await adapter.selectAudioOutputDevice(deviceId)
        setSelectedOutputId(deviceId)
      } catch {
        setCallError('Unable to switch speaker output on this browser.')
      }
    },
    [adapter],
  )

  const unlockAudio = useCallback(async () => {
    try {
      await adapter.unlockAudioPlayback()
      setAutoplayBlocked(false)
    } catch {
      setCallError('Click again or check browser audio output permissions.')
    }
  }, [adapter])

  const value = useMemo<CallContextValue>(
    () => ({
      activeCall,
      incomingWhileBusy,
      incomingGroupCalls,
      activeGroupCallsByGroupId,
      liveParticipants,
      uiPhase,
      callEncryptionStatus,
      isMuted,
      connectionQuality,
      audioOutputs,
      selectedOutputId,
      canSelectAudioOutput: adapter.canSelectAudioOutput,
      autoplayBlocked,
      elapsedSeconds,
      callError,
      hasActiveOrRingingCall:
        uiPhase === 'requesting_mic' ||
        uiPhase === 'initiating' ||
        uiPhase === 'outgoing_ringing' ||
        uiPhase === 'incoming_ringing' ||
        uiPhase === 'connecting_audio' ||
        uiPhase === 'connected' ||
        uiPhase === 'reconnecting',
      startAudioCall,
      startGroupAudioCall,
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
      dismissCallError: () => setCallError(null),
      clearFinishedCallBanner: () => {
        setActiveCall(null)
        setUiPhase('idle')
        setCallError(null)
      },
    }),
    [
      acceptIncomingCall,
      activeCall,
      activeGroupCallsByGroupId,
      adapter.canSelectAudioOutput,
      audioOutputs,
      autoplayBlocked,
      callEncryptionStatus,
      callError,
      cancelOutgoingCall,
      connectionQuality,
      declineGroupAudioCall,
      elapsedSeconds,
      endCurrentCall,
      incomingGroupCalls,
      incomingWhileBusy,
      isMuted,
      joinGroupAudioCall,
      leaveGroupAudioCall,
      liveParticipants,
      rejectIncomingCall,
      selectAudioOutput,
      selectedOutputId,
      setActiveCall,
      setUiPhase,
      startAudioCall,
      startGroupAudioCall,
      toggleMute,
      uiPhase,
      unlockAudio,
    ],
  )

  return <CallContext.Provider value={value}>{children}</CallContext.Provider>
}
