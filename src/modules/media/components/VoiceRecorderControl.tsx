import { useEffect, useRef, useState } from 'react'
import { Mic, Square, Trash2, Check } from 'lucide-react'
import { IconButton } from '../../../components/ui/IconButton'
import { Button } from '../../../components/ui/Button'
import { formatMediaDuration } from '../types'

export interface VoiceRecorderControlProps {
  disabled?: boolean
  onAttachVoice: (file: File, durationMs: number) => void
  onError?: (message: string) => void
}

function chooseSupportedVoiceMime(): string {
  if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
    return 'audio/webm'
  }
  const candidates = [
    'audio/webm;codecs=opus',
    'audio/webm',
    'audio/ogg;codecs=opus',
    'audio/ogg',
    'audio/mp4',
  ]
  for (const mime of candidates) {
    if (MediaRecorder.isTypeSupported(mime)) {
      return mime
    }
  }
  return 'audio/webm'
}

function extensionForMime(mime: string): string {
  const base = (mime.split(';')[0] ?? '').trim().toLowerCase()
  if (base === 'audio/ogg') return 'ogg'
  if (base === 'audio/mp4') return 'm4a'
  if (base === 'audio/wav' || base === 'audio/x-wav') return 'wav'
  return 'webm'
}

export function VoiceRecorderControl({
  disabled = false,
  onAttachVoice,
  onError,
}: VoiceRecorderControlProps) {
  const [phase, setPhase] = useState<'idle' | 'recording' | 'preview'>('idle')
  const [elapsedMs, setElapsedMs] = useState(0)
  const [recordedBlob, setRecordedBlob] = useState<{
    file: File
    previewUrl: string
    durationMs: number
  } | null>(null)
  const [localError, setLocalError] = useState<string | null>(null)

  const recorderRef = useRef<MediaRecorder | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const chunksRef = useRef<Blob[]>([])
  const startedAtRef = useRef<number>(0)
  const timerRef = useRef<number | null>(null)
  const cancelledRef = useRef<boolean>(false)

  const cleanupHardware = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current)
      timerRef.current = null
    }
    if (streamRef.current) {
      for (const track of streamRef.current.getTracks()) {
        track.stop()
      }
      streamRef.current = null
    }
    recorderRef.current = null
  }

  useEffect(() => {
    return () => {
      cancelledRef.current = true
      if (recorderRef.current && recorderRef.current.state !== 'inactive') {
        try {
          recorderRef.current.stop()
        } catch {
          // Ignore recorder stop errors during unmount cleanup
        }
      }
      cleanupHardware()
    }
  }, [])

  useEffect(() => {
    return () => {
      if (recordedBlob?.previewUrl) {
        URL.revokeObjectURL(recordedBlob.previewUrl)
      }
    }
  }, [recordedBlob])

  const reportError = (msg: string) => {
    setLocalError(msg)
    onError?.(msg)
  }

  const handleStart = async () => {
    setLocalError(null)
    if (
      typeof navigator === 'undefined' ||
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== 'function' ||
      typeof MediaRecorder === 'undefined'
    ) {
      reportError('Voice recording is not supported in this browser.')
      return
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      streamRef.current = stream
      chunksRef.current = []
      cancelledRef.current = false

      const preferredMime = chooseSupportedVoiceMime()
      const recorder = new MediaRecorder(stream, { mimeType: preferredMime })
      recorderRef.current = recorder
      startedAtRef.current = Date.now()
      setElapsedMs(0)

      recorder.ondataavailable = (ev: BlobEvent) => {
        if (ev.data && ev.data.size > 0) {
          chunksRef.current.push(ev.data)
        }
      }

      recorder.onerror = () => {
        cleanupHardware()
        setPhase('idle')
        reportError('Voice recording encountered a microphone error.')
      }

      recorder.onstop = () => {
        const wasCancelled = cancelledRef.current
        const duration = Math.max(0, Date.now() - startedAtRef.current)
        const recordedMime = ((recorder.mimeType || preferredMime).split(';')[0] ?? 'audio/webm').trim()
        const blob = new Blob(chunksRef.current, { type: recordedMime || 'audio/webm' })
        cleanupHardware()

        if (wasCancelled) {
          setPhase('idle')
          setElapsedMs(0)
          return
        }

        if (blob.size <= 0 || duration < 400) {
          setPhase('idle')
          setElapsedMs(0)
          reportError('Recording was empty or too short. Hold and speak before stopping.')
          return
        }

        const ext = extensionForMime(recordedMime)
        const file = new File([blob], `voice-${Date.now()}.${ext}`, {
          type: recordedMime || 'audio/webm',
        })
        const previewUrl = URL.createObjectURL(blob)
        setRecordedBlob({ file, previewUrl, durationMs: duration })
        setPhase('preview')
      }

      recorder.start(250)
      setPhase('recording')
      timerRef.current = window.setInterval(() => {
        setElapsedMs(Date.now() - startedAtRef.current)
      }, 200)
    } catch (err) {
      cleanupHardware()
      setPhase('idle')
      const domName = err instanceof DOMException ? err.name : ''
      if (domName === 'NotAllowedError' || domName === 'PermissionDeniedError') {
        reportError('Microphone permission denied. Allow microphone access to record voice notes.')
      } else if (domName === 'NotFoundError') {
        reportError('No microphone device was detected.')
      } else {
        reportError('Unable to start microphone recording.')
      }
    }
  }

  const handleStop = () => {
    if (recorderRef.current && recorderRef.current.state !== 'inactive') {
      cancelledRef.current = false
      recorderRef.current.stop()
    }
  }

  const handleCancelRecording = () => {
    cancelledRef.current = true
    if (recorderRef.current && recorderRef.current.state !== 'inactive') {
      recorderRef.current.stop()
    } else {
      cleanupHardware()
      setPhase('idle')
      setElapsedMs(0)
    }
  }

  const handleDiscardPreview = () => {
    setRecordedBlob(null)
    setPhase('idle')
    setElapsedMs(0)
  }

  const handleConfirmSend = () => {
    if (!recordedBlob) return
    onAttachVoice(recordedBlob.file, recordedBlob.durationMs)
    setRecordedBlob(null)
    setPhase('idle')
    setElapsedMs(0)
  }

  if (phase === 'recording') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex flex-wrap items-center gap-2 rounded-[var(--radius-md)] border border-danger/40 bg-danger-bg px-3 py-1.5"
      >
        <span className="h-2.5 w-2.5 rounded-full bg-danger animate-pulse" aria-hidden="true" />
        <span className="text-xs font-medium text-danger tabular-nums-strict">
          Recording {formatMediaDuration(elapsedMs)}
        </span>
        <Button size="sm" variant="danger" onClick={handleStop} aria-label="Stop recording">
          <Square className="h-3.5 w-3.5" aria-hidden="true" />
          Stop
        </Button>
        <Button size="sm" variant="ghost" onClick={handleCancelRecording}>
          Cancel
        </Button>
      </div>
    )
  }

  if (phase === 'preview' && recordedBlob) {
    return (
      <div className="flex flex-wrap items-center gap-2 rounded-[var(--radius-md)] border border-hairline bg-subtle px-2.5 py-1.5">
        <audio
          controls
          preload="metadata"
          src={recordedBlob.previewUrl}
          aria-label="Voice message preview"
          className="h-8 max-w-[200px]"
        />
        <span className="text-xs text-ink-muted tabular-nums-strict">
          {formatMediaDuration(recordedBlob.durationMs)}
        </span>
        <Button
          size="sm"
          variant="primary"
          onClick={handleConfirmSend}
          leftIcon={<Check className="h-3.5 w-3.5" aria-hidden="true" />}
        >
          Attach voice
        </Button>
        <IconButton
          label="Discard voice recording"
          size="sm"
          onClick={handleDiscardPreview}
          icon={<Trash2 className="h-4 w-4 text-danger" aria-hidden="true" />}
        />
      </div>
    )
  }

  return (
    <div className="inline-flex items-center gap-1">
      <IconButton
        label="Record voice message"
        size="md"
        disabled={disabled}
        onClick={() => {
          void handleStart()
        }}
        icon={<Mic className="h-4 w-4" aria-hidden="true" />}
      />
      {localError && (
        <span role="alert" className="text-xs text-danger max-w-[220px] leading-tight">
          {localError}
        </span>
      )}
    </div>
  )
}
