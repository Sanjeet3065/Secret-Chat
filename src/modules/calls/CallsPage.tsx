import { useCallback, useEffect, useState } from 'react'
import {
  Mic,
  Phone,
  PhoneIncoming,
  PhoneMissed,
  PhoneOutgoing,
  ShieldCheck,
  Users,
  Volume2,
} from 'lucide-react'
import {
  Avatar,
  Badge,
  Button,
  EmptyState,
  ErrorState,
  IconButton,
  ListRowSkeleton,
  Tabs,
} from '../../components/ui'
import { backendApi, type AudioCallDto } from '../../lib/apiClient'
import { getApiErrorMessage } from '../chats/utils'
import { useOptionalCall } from './callContextDef'
import {
  formatCallDuration,
  formatCallTimestamp,
  getCallOutcomeMeta,
  type CallsTab,
} from './types'

export interface CallsPageProps {
  api?: typeof backendApi
}

export default function CallsPage({ api = backendApi }: CallsPageProps) {
  const callCtx = useOptionalCall()
  const [activeTab, setActiveTab] = useState<CallsTab>('all')
  const [records, setRecords] = useState<AudioCallDto[]>([])
  const [loading, setLoading] = useState(() => api.isConfigured)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  const loadHistory = useCallback(
    async (cursor: string | null, append: boolean, signal?: AbortSignal) => {
      if (!api.isConfigured) return
      const res = await api.getCallHistory(
        {
          missed: activeTab === 'missed',
          before: cursor ?? undefined,
          limit: 25,
        },
        signal,
      )
      setRecords((prev) => (append ? [...prev, ...res.results] : res.results))
      setNextCursor(res.next_cursor)
    },
    [activeTab, api],
  )

  useEffect(() => {
    if (!api.isConfigured) return
    let active = true
    const controller = new AbortController()
    void api
      .getCallHistory(
        {
          missed: activeTab === 'missed',
          limit: 25,
        },
        controller.signal,
      )
      .then((res) => {
        if (!active || controller.signal.aborted) return
        setRecords(res.results)
        setNextCursor(res.next_cursor)
      })
      .catch((err) => {
        if (!active || controller.signal.aborted) return
        setError(getApiErrorMessage(err, 'Unable to load audio call history.'))
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [activeTab, api, reloadNonce])

  const handleTabChange = (nextId: string) => {
    const nextTab = nextId as CallsTab
    if (nextTab === activeTab) return
    setActiveTab(nextTab)
    setError(null)
    if (api.isConfigured) setLoading(true)
  }

  const handleLoadMore = async () => {
    if (!nextCursor || loadingMore) return
    setLoadingMore(true)
    try {
      await loadHistory(nextCursor, true)
    } catch (err) {
      setError(getApiErrorMessage(err, 'Could not load older call records.'))
    } finally {
      setLoadingMore(false)
    }
  }

  const missedCount = records.filter(
    (r) => r.status === 'missed' || r.status === 'rejected',
  ).length
  const groupCount = records.filter((r) => r.call_scope === 'group').length
  const visibleRecords =
    activeTab === 'groups'
      ? records.filter((r) => r.call_scope === 'group')
      : records

  return (
    <section aria-labelledby="calls-heading" className="flex h-full flex-col bg-surface">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline px-6 py-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 id="calls-heading" className="text-lg font-semibold text-ink-primary">
              Audio Calls
            </h1>
            <Badge variant="success">
              <Mic className="h-3 w-3" aria-hidden="true" />
              <span>Audio-only</span>
            </Badge>
          </div>
          <p className="mt-0.5 text-sm text-ink-secondary">
            One-to-one and group voice calls without camera capture, video streams, or screen sharing.
          </p>
        </div>

        <div className="inline-flex items-center gap-2 rounded-[var(--radius-md)] border border-hairline bg-canvas px-3 py-1.5 text-xs text-ink-secondary">
          <Volume2 className="h-4 w-4 text-accent" aria-hidden="true" />
          <span>
            {callCtx?.canSelectAudioOutput
              ? 'Microphone & speaker selection supported'
              : 'Microphone & system speaker routing'}
          </span>
        </div>
      </header>

      {callCtx?.activeCall && callCtx.hasActiveOrRingingCall && (
        <div className="border-b border-accent/25 bg-accent-subtle px-6 py-2.5 flex items-center justify-between gap-3">
          <div className="text-xs text-ink-primary flex items-center gap-2 min-w-0">
            <Phone className="h-3.5 w-3.5 text-accent shrink-0" aria-hidden="true" />
            <span className="font-medium truncate">
              {callCtx.activeCall.call_scope === 'group'
                ? `Active group audio call: ${callCtx.activeCall.peer_display_name}`
                : `Active audio call with ${callCtx.activeCall.peer_display_name}`}{' '}
              ({formatCallDuration(callCtx.elapsedSeconds)})
            </span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {callCtx.activeCall.call_scope === 'group' ? (
              <>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => void callCtx.leaveGroupAudioCall()}
                >
                  Leave call
                </Button>
                {callCtx.activeCall.can_end_call && (
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => void callCtx.endCurrentCall()}
                  >
                    End for all
                  </Button>
                )}
              </>
            ) : (
              <Button
                size="sm"
                variant="danger"
                onClick={() => void callCtx.endCurrentCall()}
              >
                End call
              </Button>
            )}
          </div>
        </div>
      )}

      <div className="border-b border-hairline px-6 py-3 bg-canvas/60">
        <Tabs
          label="Call history filters"
          activeId={activeTab}
          onChange={handleTabChange}
          items={[
            { id: 'all', label: 'All calls', badge: activeTab === 'all' ? records.length : undefined },
            { id: 'groups', label: 'Group calls', badge: groupCount || 0 },
            { id: 'missed', label: 'Missed', badge: missedCount || 0 },
          ]}
        />
      </div>

      <div className="flex-1 overflow-y-auto p-6">
        <div className="mx-auto max-w-2xl space-y-6">
          {loading ? (
            <div className="space-y-2">
              <ListRowSkeleton />
              <ListRowSkeleton />
              <ListRowSkeleton />
            </div>
          ) : error ? (
            <ErrorState
              title="Call history unavailable"
              message={error}
              onRetry={() => {
                setError(null)
                setLoading(true)
                setReloadNonce((n) => n + 1)
              }}
            />
          ) : visibleRecords.length === 0 ? (
            <EmptyState
              icon={
                activeTab === 'missed' ? (
                  <PhoneMissed className="h-6 w-6" />
                ) : activeTab === 'groups' ? (
                  <Users className="h-6 w-6" />
                ) : (
                  <Phone className="h-6 w-6" />
                )
              }
              title={
                activeTab === 'missed'
                  ? 'No missed audio calls'
                  : activeTab === 'groups'
                    ? 'No group audio calls yet'
                    : 'No audio call history'
              }
              description={
                api.isConfigured
                  ? 'Start a one-to-one or group audio call directly from any personal chat or group.'
                  : 'Connect backend and audio calling configuration to sync audio calls.'
              }
            />
          ) : (
            <div className="space-y-3">
              <ul
                aria-label="Audio call history"
                className="divide-y divide-hairline rounded-[var(--radius-lg)] border border-hairline bg-canvas overflow-hidden"
              >
                {visibleRecords.map((item) => {
                  const outcome = getCallOutcomeMeta(item)
                  const isGroup = item.call_scope === 'group'
                  const isMissedOrDeclined =
                    item.status === 'missed' ||
                    item.status === 'rejected' ||
                    (isGroup && item.my_participant_state === 'missed')
                  const DirectionIcon = isMissedOrDeclined
                    ? PhoneMissed
                    : item.direction === 'incoming'
                      ? PhoneIncoming
                      : PhoneOutgoing

                  return (
                    <li
                      key={item.id}
                      className="flex items-center justify-between gap-3 px-4 py-3 bg-surface hover:bg-subtle/60 transition-colors"
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        {isGroup ? (
                          <div className="h-10 w-10 rounded-full bg-accent-subtle text-accent flex items-center justify-center shrink-0">
                            <Users className="h-5 w-5" aria-hidden="true" />
                          </div>
                        ) : (
                          <Avatar displayName={item.peer_display_name} size="md" />
                        )}
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <p className="text-sm font-semibold text-ink-primary truncate">
                              {item.peer_display_name}
                            </p>
                            {isGroup && (
                              <Badge variant="neutral" size="sm">
                                Group
                              </Badge>
                            )}
                            <Badge variant={outcome.variant} size="sm">
                              {outcome.label}
                            </Badge>
                          </div>
                          <div className="mt-0.5 flex items-center gap-1.5 text-xs text-ink-muted tabular-nums-strict">
                            <DirectionIcon
                              className={`h-3.5 w-3.5 shrink-0 ${
                                isMissedOrDeclined ? 'text-danger' : 'text-ink-muted'
                              }`}
                              aria-hidden="true"
                            />
                            <span>
                              {item.direction === 'incoming' ? 'Incoming' : 'Outgoing'}
                            </span>
                            {isGroup && typeof item.active_participant_count === 'number' && (
                              <>
                                <span>•</span>
                                <span>{item.active_participant_count} joined</span>
                              </>
                            )}
                            <span>•</span>
                            <time dateTime={item.created_at}>
                              {formatCallTimestamp(item.created_at)}
                            </time>
                          </div>
                        </div>
                      </div>

                      <IconButton
                        label={
                          isGroup
                            ? `Start group audio call in ${item.peer_display_name}`
                            : `Audio call ${item.peer_display_name}`
                        }
                        size="md"
                        variant="subtle"
                        disabled={Boolean(callCtx?.hasActiveOrRingingCall)}
                        onClick={() => {
                          if (isGroup && item.group_id) {
                            void callCtx?.startGroupAudioCall(item.group_id)
                          } else {
                            void callCtx?.startAudioCall(item.conversation_id)
                          }
                        }}
                        icon={<Phone className="h-4 w-4 text-accent" aria-hidden="true" />}
                      />
                    </li>
                  )
                })}
              </ul>

              {nextCursor && (
                <div className="flex justify-center">
                  <Button
                    variant="secondary"
                    size="sm"
                    loading={loadingMore}
                    onClick={() => void handleLoadMore()}
                  >
                    Load older calls
                  </Button>
                </div>
              )}
            </div>
          )}

          <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-4 flex items-start gap-3">
            <ShieldCheck className="h-5 w-5 text-accent shrink-0 mt-0.5" aria-hidden="true" />
            <div className="text-xs text-ink-secondary leading-relaxed">
              <p className="font-medium text-ink-primary">
                Audio-only transport & identity protection
              </p>
              <p className="mt-1">
                One-to-one calls use short-lived microphone-only LiveKit tokens with opaque per-call
                identities over WebRTC DTLS-SRTP transport. Phone numbers and internal IDs never
                enter call signaling or history responses. Full client-side audio E2EE arrives in a
                subsequent milestone.
              </p>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
