import type {
  AudioOutputDeviceOption,
  CallConnectionQualityLevel,
  SdkLiveParticipantAudioState,
} from './types'

export interface LiveKitAudioCallbacks {
  onConnected: () => void
  onReconnecting: () => void
  onReconnected: () => void
  onDisconnected: (reason?: string) => void
  onConnectionQualityChanged: (quality: CallConnectionQualityLevel) => void
  onMicrophoneStateChanged: (isMuted: boolean) => void
  onAutoplayBlockedChanged: (blocked: boolean) => void
  onAudioError: (message: string) => void
  onDevicesChanged: (devices: AudioOutputDeviceOption[]) => void
  onParticipantsChanged?: (participants: SdkLiveParticipantAudioState[]) => void
  onEncryptionStatusChanged?: (enabled: boolean) => void
  onEncryptionError?: (message: string) => void
}

export interface LiveKitConnectOptions {
  initialSframeKey?: Uint8Array
  requireSframe?: boolean
}

export interface LiveKitAudioAdapter {
  readonly canSelectAudioOutput: boolean
  isSframeSupported?: () => Promise<boolean>
  setSframeEncryptionKey?: (rawKey: Uint8Array) => Promise<boolean>
  isSframeActive?: () => boolean
  requestMicrophonePermission: () => Promise<void>
  connectAudioOnly: (
    url: string,
    token: string,
    callbacks: LiveKitAudioCallbacks,
    options?: LiveKitConnectOptions,
  ) => Promise<void>
  setMuted: (muted: boolean) => Promise<boolean>
  listAudioOutputDevices: () => Promise<AudioOutputDeviceOption[]>
  selectAudioOutputDevice: (deviceId: string) => Promise<void>
  unlockAudioPlayback: () => Promise<void>
  disconnect: () => Promise<void>
}

export function supportsAudioOutputSelection(): boolean {
  return (
    typeof HTMLMediaElement !== 'undefined' &&
    'setSinkId' in HTMLMediaElement.prototype
  )
}

export function mapMicrophoneError(err: unknown): string {
  if (err instanceof DOMException) {
    if (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError') {
      return 'Microphone permission was denied. Allow microphone access in browser settings to make audio calls.'
    }
    if (err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError') {
      return 'No microphone was found on this device.'
    }
    if (err.name === 'NotReadableError' || err.name === 'TrackStartError') {
      return 'Your microphone is currently in use by another application.'
    }
    if (err.name === 'SecurityError') {
      return 'Audio calling requires a secure HTTPS connection.'
    }
  }
  return 'Could not access microphone for audio calling.'
}

export async function verifyAudioOnlyMicAccess(): Promise<void> {
  if (
    typeof navigator === 'undefined' ||
    !navigator.mediaDevices ||
    typeof navigator.mediaDevices.getUserMedia !== 'function'
  ) {
    throw new Error('This browser does not support WebRTC microphone audio calling.')
  }
  let stream: MediaStream
  try {
    // Strictly request audio only — NEVER camera/video!
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
      video: false,
    })
  } catch (err) {
    throw new Error(mapMicrophoneError(err), { cause: err })
  }
  for (const track of stream.getTracks()) {
    track.stop()
  }
}

export function createBrowserLiveKitAdapter(): LiveKitAudioAdapter {
  let activeRoom: import('livekit-client').Room | null = null
  let keyProvider: import('livekit-client').ExternalE2EEKeyProvider | null = null
  let e2eeWorker: Worker | null = null
  let sframeActive = false
  const attachedElements = new Map<string, HTMLMediaElement>()
  let selectedSinkId = ''

  const canSelectOutput = supportsAudioOutputSelection()

  const detachElement = (sid: string) => {
    const el = attachedElements.get(sid)
    if (el) {
      el.pause()
      el.srcObject = null
      el.remove()
      attachedElements.delete(sid)
    }
  }

  const cleanupAllAudioElements = () => {
    for (const sid of Array.from(attachedElements.keys())) {
      detachElement(sid)
    }
  }

  const listOutputs = async (): Promise<AudioOutputDeviceOption[]> => {
    if (!canSelectOutput || typeof navigator === 'undefined' || !navigator.mediaDevices?.enumerateDevices) {
      return []
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices()
      return devices
        .filter((d) => d.kind === 'audiooutput')
        .map((d, idx) => ({
          deviceId: d.deviceId,
          label: d.label?.trim() || `Speaker ${idx + 1}`,
        }))
    } catch {
      return []
    }
  }

  return {
    canSelectAudioOutput: canSelectOutput,

    async isSframeSupported() {
      if (typeof Worker === 'undefined') return false
      try {
        const lk = await import('livekit-client')
        return typeof lk.isE2EESupported === 'function' ? lk.isE2EESupported() : false
      } catch {
        return false
      }
    },

    async setSframeEncryptionKey(rawKey: Uint8Array) {
      if (!keyProvider || !activeRoom) {
        return false
      }
      const keyBuf = new Uint8Array(rawKey).buffer
      try {
        await keyProvider.setKey(keyBuf)
        await activeRoom.setE2EEEnabled(true)
        sframeActive = true
        return true
      } finally {
        new Uint8Array(keyBuf).fill(0)
      }
    },

    isSframeActive() {
      return sframeActive
    },

    requestMicrophonePermission: verifyAudioOnlyMicAccess,

    async connectAudioOnly(url, token, callbacks, options) {
      const lk = await import('livekit-client')
      const {
        Room,
        RoomEvent,
        Track,
        AudioPresets,
        ConnectionQuality,
        ExternalE2EEKeyProvider,
        isE2EESupported,
      } = lk

      if (activeRoom) {
        await this.disconnect()
      }

      const sframeSupported =
        typeof Worker !== 'undefined' &&
        typeof isE2EESupported === 'function' &&
        isE2EESupported()

      if (options?.requireSframe && (!sframeSupported || !options.initialSframeKey)) {
        throw new Error(
          'End-to-end encrypted audio requires SFrame browser support and an initialized media key.',
        )
      }

      let encryptionOption: import('livekit-client').RoomOptions['encryption']
      if (sframeSupported) {
        keyProvider = new ExternalE2EEKeyProvider({ keySize: 256 })
        e2eeWorker = new Worker(new URL('livekit-client/e2ee-worker', import.meta.url), {
          type: 'module',
        })
        encryptionOption = {
          keyProvider,
          worker: e2eeWorker,
        }
      }

      const room = new Room({
        adaptiveStream: false,
        dynacast: false,
        encryption: encryptionOption,
        audioCaptureDefaults: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
        publishDefaults: {
          audioPreset: AudioPresets.speech,
          dtx: true,
        },
      })
      activeRoom = room

      const mapQuality = (q: import('livekit-client').ConnectionQuality): CallConnectionQualityLevel => {
        if (q === ConnectionQuality.Excellent) return 'excellent'
        if (q === ConnectionQuality.Good) return 'good'
        if (q === ConnectionQuality.Poor) return 'poor'
        if (q === ConnectionQuality.Lost) return 'lost'
        return 'unknown'
      }

      const emitParticipants = () => {
        if (!callbacks.onParticipantsChanged) return
        // Privacy guardrail: expose displayName + audio state only — NEVER LiveKit identity or internal IDs.
        const list: SdkLiveParticipantAudioState[] = [
          {
            displayName: room.localParticipant.name || 'You',
            isMuted: !room.localParticipant.isMicrophoneEnabled,
            isSpeaking: room.localParticipant.isSpeaking,
            isSelf: true,
          },
          ...Array.from(room.remoteParticipants.values()).map((remote) => ({
            displayName: remote.name || 'Member',
            isMuted: !remote.isMicrophoneEnabled,
            isSpeaking: remote.isSpeaking,
            isSelf: false,
          })),
        ]
        callbacks.onParticipantsChanged(list)
      }

      room.on(RoomEvent.Connected, () => {
        emitParticipants()
        callbacks.onConnected()
      })
      room.on(RoomEvent.ParticipantConnected, () => emitParticipants())
      room.on(RoomEvent.ParticipantDisconnected, () => emitParticipants())
      room.on(RoomEvent.ActiveSpeakersChanged, () => emitParticipants())
      room.on(RoomEvent.Reconnecting, () => {
        callbacks.onReconnecting()
      })
      room.on(RoomEvent.Reconnected, () => {
        emitParticipants()
        callbacks.onReconnected()
      })
      room.on(RoomEvent.Disconnected, (reason) => {
        cleanupAllAudioElements()
        callbacks.onDisconnected(reason ? String(reason) : undefined)
      })
      room.on(RoomEvent.ConnectionQualityChanged, (quality, participant) => {
        if (participant.isLocal || room.remoteParticipants.has(participant.identity)) {
          callbacks.onConnectionQualityChanged(mapQuality(quality))
        }
      })
      room.on(RoomEvent.AudioPlaybackStatusChanged, () => {
        callbacks.onAutoplayBlockedChanged(!room.canPlaybackAudio)
      })
      room.on(RoomEvent.MediaDevicesChanged, () => {
        void listOutputs().then((devs) => callbacks.onDevicesChanged(devs))
      })
      room.on(RoomEvent.MediaDevicesError, (err: Error) => {
        callbacks.onAudioError(mapMicrophoneError(err))
      })
      room.on(RoomEvent.ParticipantEncryptionStatusChanged, (enabled, participant) => {
        if (!participant || participant.isLocal) {
          sframeActive = enabled
          callbacks.onEncryptionStatusChanged?.(enabled)
        }
      })
      room.on(RoomEvent.EncryptionError, (err: Error) => {
        sframeActive = false
        callbacks.onEncryptionStatusChanged?.(false)
        callbacks.onEncryptionError?.(
          err?.message || 'End-to-end media frame encryption reported an error.',
        )
      })
      room.on(RoomEvent.LocalTrackPublished, (pub) => {
        if (pub.source === Track.Source.Microphone) {
          callbacks.onMicrophoneStateChanged(!room.localParticipant.isMicrophoneEnabled)
          emitParticipants()
        }
      })
      room.on(RoomEvent.LocalTrackUnpublished, (pub) => {
        if (pub.source === Track.Source.Microphone) {
          callbacks.onMicrophoneStateChanged(true)
          emitParticipants()
        }
      })
      room.on(RoomEvent.TrackMuted, (pub, participant) => {
        if (participant.isLocal && pub.source === Track.Source.Microphone) {
          callbacks.onMicrophoneStateChanged(true)
        }
        emitParticipants()
      })
      room.on(RoomEvent.TrackUnmuted, (pub, participant) => {
        if (participant.isLocal && pub.source === Track.Source.Microphone) {
          callbacks.onMicrophoneStateChanged(false)
        }
        emitParticipants()
      })
      room.on(RoomEvent.TrackSubscribed, (track, publication) => {
        // Strict runtime audio-only safeguard: ignore non-audio tracks unconditionally.
        if (track.kind !== Track.Kind.Audio) return
        const sid = publication.trackSid || track.sid || `${Date.now()}`
        detachElement(sid)
        const audioEl = track.attach() as HTMLMediaElement
        audioEl.setAttribute('data-pmp-remote-audio', sid)
        audioEl.style.display = 'none'
        document.body.appendChild(audioEl)
        attachedElements.set(sid, audioEl)
        if (selectedSinkId && canSelectOutput && typeof (audioEl as unknown as { setSinkId?: (id: string) => Promise<void> }).setSinkId === 'function') {
          void (audioEl as unknown as { setSinkId: (id: string) => Promise<void> })
            .setSinkId(selectedSinkId)
            .catch(() => {})
        }
        void audioEl.play().catch(() => {
          callbacks.onAutoplayBlockedChanged(true)
        })
      })
      room.on(RoomEvent.TrackUnsubscribed, (track, publication) => {
        const sid = publication.trackSid || track.sid || ''
        if (sid) detachElement(sid)
      })

      if (options?.initialSframeKey && keyProvider) {
        const initBuf = new Uint8Array(options.initialSframeKey).buffer
        try {
          await keyProvider.setKey(initBuf)
        } finally {
          new Uint8Array(initBuf).fill(0)
        }
      }

      await room.connect(url, token)
      if (options?.initialSframeKey && keyProvider) {
        await room.setE2EEEnabled(true)
        sframeActive = true
        callbacks.onEncryptionStatusChanged?.(true)
      } else if (options?.requireSframe) {
        await this.disconnect()
        throw new Error('Failed to activate SFrame E2EE before enabling microphone.')
      }

      try {
        await room.localParticipant.setMicrophoneEnabled(true)
        callbacks.onMicrophoneStateChanged(!room.localParticipant.isMicrophoneEnabled)
      } catch (err) {
        await this.disconnect()
        throw new Error(mapMicrophoneError(err), { cause: err })
      }

      const outputs = await listOutputs()
      callbacks.onDevicesChanged(outputs)
      callbacks.onAutoplayBlockedChanged(!room.canPlaybackAudio)
      callbacks.onConnected()
    },

    async setMuted(muted: boolean) {
      if (!activeRoom) return muted
      await activeRoom.localParticipant.setMicrophoneEnabled(!muted)
      return !activeRoom.localParticipant.isMicrophoneEnabled
    },

    listAudioOutputDevices: listOutputs,

    async selectAudioOutputDevice(deviceId: string) {
      selectedSinkId = deviceId
      if (!activeRoom) return
      await activeRoom.switchActiveDevice('audiooutput', deviceId)
      for (const audioEl of attachedElements.values()) {
        if (
          typeof (audioEl as unknown as { setSinkId?: (id: string) => Promise<void> }).setSinkId ===
          'function'
        ) {
          await (audioEl as unknown as { setSinkId: (id: string) => Promise<void> }).setSinkId(
            deviceId,
          )
        }
      }
    },

    async unlockAudioPlayback() {
      if (!activeRoom) return
      await activeRoom.startAudio()
    },

    async disconnect() {
      cleanupAllAudioElements()
      const target = activeRoom
      activeRoom = null
      keyProvider = null
      sframeActive = false
      if (e2eeWorker) {
        e2eeWorker.terminate()
        e2eeWorker = null
      }
      if (!target) return
      try {
        for (const pub of target.localParticipant.audioTrackPublications.values()) {
          pub.track?.stop()
        }
        await target.disconnect(true)
      } catch {
        // Ignore teardown exceptions after hangup
      }
    },
  }
}
