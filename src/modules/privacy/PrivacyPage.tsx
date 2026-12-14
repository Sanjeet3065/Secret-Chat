import { useCallback, useEffect, useState } from 'react'
import { EyeOff, KeyRound, Lock } from 'lucide-react'
import {
  Badge,
  Button,
  ConfirmationDialog,
  ErrorState,
  ListRowSkeleton,
  Tabs,
} from '../../components/ui'
import { useToast } from '../../hooks/useAppContexts'
import { useOptionalE2ee } from '../e2ee/useE2ee'
import {
  ApiClientError,
  backendApi,
  type BackendPrivacySettingsDto,
} from '../../lib/apiClient'
import type {
  GroupAddPermission,
  NotificationContentVisibility,
  PrivacyDraftState,
  VisibilityScope,
} from './types'

const SAMPLE_SAFETY_FORMAT = [
  '48291',
  '09314',
  '77420',
  '15803',
  '62940',
  '31088',
  '94512',
  '20763',
  '58194',
  '83627',
  '19405',
  '67210',
]

function dtoToState(dto: BackendPrivacySettingsDto): PrivacyDraftState {
  return {
    lastSeen: dto.last_seen_visibility,
    allowSearchByName: dto.contact_discovery_enabled,
    readReceipts: dto.read_receipts_enabled,
    groupAddPermission: dto.group_add_permission,
    notificationContentVisibility: dto.notification_content_visibility,
  }
}

export default function PrivacyPage() {
  const { showToast } = useToast()
  const e2ee = useOptionalE2ee()
  const [activeTab, setActiveTab] = useState<'controls' | 'safety'>('controls')
  const [confirmSaveOpen, setConfirmSaveOpen] = useState(false)
  const [isLoading, setIsLoading] = useState(() => backendApi.isConfigured)
  const [isSaving, setIsSaving] = useState(false)
  const [backendError, setBackendError] = useState<string | null>(null)
  const [backendSynced, setBackendSynced] = useState(false)
  const [reloadNonce, setReloadNonce] = useState(0)

  const [draft, setDraft] = useState<PrivacyDraftState>({
    lastSeen: 'nobody',
    allowSearchByName: false,
    readReceipts: false,
    groupAddPermission: 'invite_approval_only',
    notificationContentVisibility: 'hidden',
  })

  useEffect(() => {
    if (!backendApi.isConfigured) {
      return
    }
    const controller = new AbortController()
    let active = true

    backendApi
      .getPrivacySettings(controller.signal)
      .then((dto) => {
        if (!active) return
        setDraft(dtoToState(dto))
        setBackendSynced(true)
        setBackendError(null)
        setIsLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof ApiClientError && err.kind === 'aborted')) {
          return
        }
        setBackendSynced(false)
        setBackendError(
          err instanceof ApiClientError
            ? err.message
            : 'Privacy settings service is currently unavailable.',
        )
        setIsLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [reloadNonce])

  const handleRetryPrivacy = useCallback(() => {
    if (!backendApi.isConfigured) return
    setIsLoading(true)
    setBackendError(null)
    setReloadNonce((n) => n + 1)
  }, [])

  const handleSavePrivacy = async () => {
    if (isSaving) return
    if (!backendApi.isConfigured) {
      setConfirmSaveOpen(false)
      showToast({
        title: 'Privacy UI draft updated',
        description:
          'Preferences remain local until VITE_API_BASE_URL is configured to sync with Django.',
        variant: 'info',
      })
      return
    }

    setIsSaving(true)
    try {
      const updated = await backendApi.updatePrivacySettings({
        group_add_permission: draft.groupAddPermission,
        last_seen_visibility: draft.lastSeen,
        read_receipts_enabled: draft.readReceipts,
        contact_discovery_enabled: draft.allowSearchByName,
        notification_content_visibility: draft.notificationContentVisibility,
      })
      setDraft(dtoToState(updated))
      setBackendSynced(true)
      setConfirmSaveOpen(false)
      showToast({
        title: 'Privacy settings saved',
        description: 'Your privacy preferences have been enforced and persisted.',
        variant: 'success',
      })
    } catch (err) {
      setConfirmSaveOpen(false)
      showToast({
        title: 'Could not save privacy settings',
        description:
          err instanceof ApiClientError
            ? err.message
            : 'Unable to reach privacy settings service.',
        variant: 'danger',
      })
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <section aria-labelledby="privacy-heading" className="flex h-full flex-col bg-surface">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline px-6 py-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 id="privacy-heading" className="text-lg font-semibold text-ink-primary">
              Privacy & Safety Controls
            </h1>
            <Badge variant={backendSynced ? 'success' : 'accent'}>
              {backendSynced
                ? 'Synced'
                : backendApi.isConfigured
                  ? 'Backend pending'
                  : 'Local Draft Preview'}
            </Badge>
          </div>
          <p className="mt-0.5 text-sm text-ink-secondary">
            Configure who can discover your display name, add you to groups, or view presence.
          </p>
        </div>

        <Button
          variant="primary"
          size="sm"
          disabled={isLoading || Boolean(backendError)}
          onClick={() => setConfirmSaveOpen(true)}
        >
          {backendApi.isConfigured ? 'Save privacy settings' : 'Apply UI draft'}
        </Button>
      </header>

      <div className="border-b border-hairline px-6 py-3 bg-canvas/60">
        <Tabs
          label="Privacy categories"
          activeId={activeTab}
          onChange={(id) => setActiveTab(id as 'controls' | 'safety')}
          items={[
            { id: 'controls', label: 'Visibility & Anti-Harassment' },
            { id: 'safety', label: 'Verification & Encryption' },
          ]}
        />
      </div>

      <div className="flex-1 overflow-y-auto p-6">
        {activeTab === 'controls' ? (
          isLoading ? (
            <div
              role="status"
              aria-busy="true"
              className="mx-auto max-w-2xl space-y-3"
              aria-label="Loading privacy settings"
            >
              <ListRowSkeleton />
              <ListRowSkeleton />
              <ListRowSkeleton />
            </div>
          ) : backendError ? (
            <div className="mx-auto max-w-2xl py-6">
              <ErrorState
                title="Privacy settings service unavailable"
                message={`${backendError} Your existing server preferences are unchanged.`}
                onRetry={handleRetryPrivacy}
              />
            </div>
          ) : (
            <div className="mx-auto max-w-2xl space-y-5">
              <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-4 flex items-start gap-3">
                <EyeOff className="h-5 w-5 text-accent shrink-0 mt-0.5" aria-hidden="true" />
                <div className="text-xs text-ink-secondary leading-relaxed">
                  <p className="font-medium text-ink-primary">
                    Phone numbers are never shared with peers
                  </p>
                  <p className="mt-1">
                    {backendSynced
                      ? 'Preferences below are stored safely in PostgreSQL behind per-user authorization.'
                      : 'Configure VITE_API_BASE_URL to persist these controls with the Django backend.'}
                  </p>
                </div>
              </div>

              <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
                <div className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div>
                    <p className="text-sm font-medium text-ink-primary">
                      Who can add you directly to groups
                    </p>
                    <p className="text-xs text-ink-secondary mt-0.5">
                      Protects against unwanted group additions.
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {(
                      [
                        ['contacts', 'Contacts only'],
                        ['invite_approval_only', 'Require invite'],
                        ['nobody', 'Nobody'],
                      ] as Array<[GroupAddPermission, string]>
                    ).map(([val, label]) => (
                      <Button
                        key={val}
                        size="sm"
                        variant={draft.groupAddPermission === val ? 'primary' : 'secondary'}
                        aria-pressed={draft.groupAddPermission === val}
                        onClick={() => setDraft((prev) => ({ ...prev, groupAddPermission: val }))}
                      >
                        {label}
                      </Button>
                    ))}
                  </div>
                </div>

                <div className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div>
                    <p className="text-sm font-medium text-ink-primary">Last seen visibility</p>
                    <p className="text-xs text-ink-secondary mt-0.5">
                      Limit online and last-active timestamps to trusted contacts.
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {(['everyone', 'contacts', 'nobody'] as VisibilityScope[]).map((scope) => (
                      <Button
                        key={scope}
                        size="sm"
                        variant={draft.lastSeen === scope ? 'primary' : 'secondary'}
                        aria-pressed={draft.lastSeen === scope}
                        onClick={() => setDraft((prev) => ({ ...prev, lastSeen: scope }))}
                      >
                        {scope[0]!.toUpperCase() + scope.slice(1)}
                      </Button>
                    ))}
                  </div>
                </div>

                <div className="p-4 flex items-center justify-between gap-4">
                  <div>
                    <p className="text-sm font-medium text-ink-primary">
                      Allow display-name discovery
                    </p>
                    <p className="text-xs text-ink-secondary mt-0.5">
                      Disable to accept connections strictly via invite links or QR codes.
                    </p>
                  </div>
                  <Button
                    size="sm"
                    variant={draft.allowSearchByName ? 'primary' : 'secondary'}
                    aria-pressed={draft.allowSearchByName}
                    onClick={() =>
                      setDraft((prev) => ({
                        ...prev,
                        allowSearchByName: !prev.allowSearchByName,
                      }))
                    }
                  >
                    {draft.allowSearchByName ? 'Opted in' : 'Invite only'}
                  </Button>
                </div>

                <div className="p-4 flex items-center justify-between gap-4">
                  <div>
                    <p className="text-sm font-medium text-ink-primary">Read receipts</p>
                    <p className="text-xs text-ink-secondary mt-0.5">
                      Share seen indicators in 1:1 conversations.
                    </p>
                  </div>
                  <Button
                    size="sm"
                    variant={draft.readReceipts ? 'primary' : 'secondary'}
                    aria-pressed={draft.readReceipts}
                    onClick={() =>
                      setDraft((prev) => ({ ...prev, readReceipts: !prev.readReceipts }))
                    }
                  >
                    {draft.readReceipts ? 'Enabled' : 'Disabled'}
                  </Button>
                </div>

                <div className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div>
                    <p className="text-sm font-medium text-ink-primary">
                      Notification preview visibility
                    </p>
                    <p className="text-xs text-ink-secondary mt-0.5">
                      Default hides message text and sender hints from notifications.
                    </p>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {(
                      [
                        ['hidden', 'Content hidden'],
                        ['sender_only', 'Sender name only'],
                      ] as Array<[NotificationContentVisibility, string]>
                    ).map(([val, label]) => (
                      <Button
                        key={val}
                        size="sm"
                        variant={
                          draft.notificationContentVisibility === val ? 'primary' : 'secondary'
                        }
                        aria-pressed={draft.notificationContentVisibility === val}
                        onClick={() =>
                          setDraft((prev) => ({ ...prev, notificationContentVisibility: val }))
                        }
                      >
                        {label}
                      </Button>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          )
        ) : (
          <div className="mx-auto max-w-2xl space-y-5">
            <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-sm font-semibold text-ink-primary">
                  <Lock className="h-4 w-4 text-accent" aria-hidden="true" />
                  <span>Safety Number Verification &amp; Device Key Identity</span>
                </div>
                {e2ee?.deviceIdentity && (
                  <Badge
                    variant={
                      e2ee.deviceIdentity.trustState === 'active'
                        ? 'success'
                        : e2ee.deviceIdentity.trustState === 'pending_approval'
                          ? 'warning'
                          : 'neutral'
                    }
                  >
                    {e2ee.deviceIdentity.trustState === 'active'
                      ? 'Device E2EE Active'
                      : e2ee.deviceIdentity.trustState === 'pending_approval'
                        ? 'Awaiting Approval'
                        : 'Pending'}
                  </Badge>
                )}
              </div>
              <p className="mt-1.5 text-xs text-ink-secondary leading-relaxed">
                Conversations compare a deterministic 60-digit safety number derived from both
                participants&rsquo; pinned device public keys to detect key changes out of band.
              </p>

              {e2ee?.deviceIdentity && (
                <div className="mt-3 rounded-[var(--radius-sm)] border border-hairline bg-surface p-3 text-xs">
                  <p className="font-medium text-ink-primary">This browser&rsquo;s E2EE fingerprint</p>
                  <p className="mt-1 break-all font-mono text-[11px] text-ink-secondary tabular-nums-strict">
                    {e2ee.deviceIdentity.fingerprintSha256 || 'Initializing…'}
                  </p>
                </div>
              )}

              <div
                aria-label="Illustrative safety number grid layout"
                className="mt-4 grid grid-cols-3 sm:grid-cols-4 gap-2 rounded-[var(--radius-md)] border border-hairline bg-surface p-4 font-mono text-sm text-ink-primary tabular-nums-strict text-center"
              >
                {SAMPLE_SAFETY_FORMAT.map((group, idx) => (
                  <span key={`${group}-${idx}`} className="py-1 rounded bg-subtle">
                    {group}
                  </span>
                ))}
              </div>
            </div>

            <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-4 flex items-start gap-3">
              <KeyRound className="h-5 w-5 text-accent shrink-0 mt-0.5" aria-hidden="true" />
              <div className="text-xs text-ink-secondary leading-relaxed">
                <p className="font-medium text-ink-primary">Key rotation &amp; device verification</p>
                <p className="mt-1">
                  MLS TreeKEM epochs rotate automatically when group members leave, are removed, or
                  when devices are added or revoked. Any peer device key change surfaces a warning
                  until re-verified.
                </p>
              </div>
            </div>
          </div>
        )}
      </div>

      <ConfirmationDialog
        isOpen={confirmSaveOpen}
        onClose={() => setConfirmSaveOpen(false)}
        onConfirm={handleSavePrivacy}
        loading={isSaving}
        title={backendApi.isConfigured ? 'Save privacy settings?' : 'Confirm local privacy draft'}
        description={
          backendApi.isConfigured
            ? 'Your updated visibility and anti-harassment preferences will be saved on the backend.'
            : 'This saves your UI preference selections locally until backend API URL is configured.'
        }
        confirmLabel={backendApi.isConfigured ? 'Save settings' : 'Confirm draft'}
      />
    </section>
  )
}
