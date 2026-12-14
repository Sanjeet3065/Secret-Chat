import { useCallback, useEffect, useState } from 'react'
import {
  Eye,
  EyeOff,
  Laptop,
  LogOut,
  Phone,
  RefreshCw,
  ServerOff,
  ShieldCheck,
  Smartphone,
  User,
} from 'lucide-react'
import { useNavigate } from 'react-router'
import {
  Badge,
  Button,
  ConfirmationDialog,
  Input,
  ListRowSkeleton,
} from '../../../components/ui'
import { useAuth, useToast } from '../../../hooks/useAppContexts'
import { useOptionalE2ee } from '../../e2ee/useE2ee'
import {
  ApiClientError,
  backendApi,
  type BackendAccountStatusDto,
  type BackendDeviceDto,
  type BackendSessionDto,
} from '../../../lib/apiClient'

function formatTimestamp(iso: string | null): string {
  if (!iso) return 'Unavailable'
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return 'Unavailable'
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(parsed)
}

export default function AccountSettingsPage() {
  const navigate = useNavigate()
  const { profile, signOut, isSigningOut } = useAuth()
  const { showToast } = useToast()
  const e2ee = useOptionalE2ee()

  const [revealPhone, setRevealPhone] = useState(false)
  const [logoutError, setLogoutError] = useState<string | undefined>()
  const [globalSignOutOpen, setGlobalSignOutOpen] = useState(false)

  const [metadataLoading, setMetadataLoading] = useState(() => backendApi.isConfigured)
  const [metadataError, setMetadataError] = useState<string | null>(null)
  const [accountStatus, setAccountStatus] = useState<BackendAccountStatusDto | null>(null)
  const [devices, setDevices] = useState<BackendDeviceDto[]>([])
  const [sessions, setSessions] = useState<BackendSessionDto[]>([])
  const [reloadNonce, setReloadNonce] = useState(0)
  const [deviceActionBusyId, setDeviceActionBusyId] = useState<string | null>(null)
  const [backupPassphrase, setBackupPassphrase] = useState('')
  const [backupIncludeSessions, setBackupIncludeSessions] = useState(false)
  const [backupBusy, setBackupBusy] = useState(false)
  const [backupMsg, setBackupMsg] = useState<string | null>(null)

  useEffect(() => {
    if (!backendApi.isConfigured) {
      return
    }
    const controller = new AbortController()
    let active = true

    Promise.all([
      backendApi.getAccountStatus(controller.signal),
      backendApi.getDevices(controller.signal),
      backendApi.getSessions(controller.signal),
    ])
      .then(([statusDto, devicesPage, sessionsPage]) => {
        if (!active) return
        setAccountStatus(statusDto)
        setDevices(devicesPage.results)
        setSessions(sessionsPage.results)
        setMetadataError(null)
        setMetadataLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof ApiClientError && err.kind === 'aborted')) {
          return
        }
        setAccountStatus(null)
        setDevices([])
        setSessions([])
        setMetadataError(
          err instanceof ApiClientError
            ? err.message
            : 'Backend account metadata service is currently unavailable.',
        )
        setMetadataLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [reloadNonce])

  const handleRetryMetadata = useCallback(() => {
    if (!backendApi.isConfigured) return
    setMetadataLoading(true)
    setMetadataError(null)
    setReloadNonce((n) => n + 1)
  }, [])

  const handleApproveDevice = useCallback(
    async (deviceId: string) => {
      if (!e2ee) return
      setDeviceActionBusyId(deviceId)
      try {
        await e2ee.approvePendingDevice(deviceId)
        showToast({ title: 'Device approved', description: 'Trusted for E2EE messaging.', variant: 'success' })
        setReloadNonce((p) => p + 1)
      } catch (err) {
        showToast({
          title: 'Approval failed',
          description: err instanceof Error ? err.message : 'Unable to approve device.',
          variant: 'danger',
        })
      } finally {
        setDeviceActionBusyId(null)
      }
    },
    [e2ee, showToast],
  )

  const handleRevokeDevice = useCallback(
    async (deviceId: string) => {
      setDeviceActionBusyId(deviceId)
      try {
        if (e2ee) {
          await e2ee.revokeDevice(deviceId)
        } else {
          await backendApi.revokeE2eeDevice(deviceId)
        }
        showToast({
          title: 'Device revoked',
          description: 'Session keys have been marked for rotation.',
          variant: 'info',
        })
        setReloadNonce((p) => p + 1)
      } catch (err) {
        showToast({
          title: 'Revocation failed',
          description: err instanceof Error ? err.message : 'Unable to revoke device.',
          variant: 'danger',
        })
      } finally {
        setDeviceActionBusyId(null)
      }
    },
    [e2ee, showToast],
  )

  const handleSaveBackup = useCallback(async () => {
    if (!e2ee) return
    setBackupBusy(true)
    setBackupMsg(null)
    try {
      await (backupIncludeSessions
        ? e2ee.uploadEncryptedBackup(backupPassphrase, {
            includeMlsSessions: true,
          })
        : e2ee.uploadEncryptedBackup(backupPassphrase))
      setBackupPassphrase('')
      setBackupMsg(
        backupIncludeSessions
          ? 'Encrypted device identity and conversation keys stored cleanly (PBKDF2-SHA256 >= 600,000 + AES-256-GCM).'
          : 'Encrypted device identity stored cleanly (PBKDF2-SHA256 >= 600,000 + AES-256-GCM). Pre-restore historical messages remain unreadable on fresh devices unless conversation keys are included.',
      )
      showToast({ title: 'Encrypted backup updated', variant: 'success' })
    } catch (err) {
      setBackupMsg(err instanceof Error ? err.message : 'Unable to create encrypted backup.')
    } finally {
      setBackupBusy(false)
    }
  }, [backupIncludeSessions, backupPassphrase, e2ee, showToast])

  const handleRestoreBackup = useCallback(async () => {
    if (!e2ee) return
    setBackupBusy(true)
    setBackupMsg(null)
    try {
      const ok = await e2ee.restoreEncryptedBackup(backupPassphrase)
      if (!ok) {
        setBackupMsg('No encrypted key backup exists for this account.')
      } else {
        setBackupPassphrase('')
        setBackupMsg('Device identity restored from encrypted backup.')
        showToast({ title: 'Device identity restored', variant: 'success' })
        setReloadNonce((p) => p + 1)
      }
    } catch (err) {
      setBackupMsg(err instanceof Error ? err.message : 'Incorrect recovery passphrase or corrupted backup.')
    } finally {
      setBackupBusy(false)
    }
  }, [backupPassphrase, e2ee, showToast])

  const handleSignOut = async (scope: 'local' | 'global') => {
    setLogoutError(undefined)
    const res = await signOut(scope)
    if (!res.ok) {
      setLogoutError(res.error ?? 'Could not sign out.')
      return
    }
    setGlobalSignOutOpen(false)
    showToast({
      title: scope === 'global' ? 'Signed out everywhere' : 'Signed out',
      description: 'Your local session has been cleared.',
      variant: 'info',
    })
    navigate('/auth/sign-in', { replace: true })
  }

  return (
    <section aria-labelledby="account-heading" className="flex h-full flex-col bg-surface">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline px-6 py-4">
        <div>
          <h1 id="account-heading" className="text-lg font-semibold text-ink-primary">
            Account Settings
          </h1>
          <p className="mt-0.5 text-sm text-ink-secondary">
            Self-only authentication details, registered devices, and active session controls.
          </p>
        </div>

        <Button
          variant="secondary"
          size="sm"
          leftIcon={<User className="h-3.5 w-3.5" aria-hidden="true" />}
          onClick={() => navigate('/profile')}
        >
          Edit profile
        </Button>
      </header>

      <div className="flex-1 overflow-y-auto p-6">
        <div className="mx-auto max-w-2xl space-y-6">
          <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <Phone className="h-4 w-4 text-accent" aria-hidden="true" />
                <div>
                  <p className="text-sm font-medium text-ink-primary">Verified account phone</p>
                  <p className="text-xs text-ink-secondary">
                    Private to you — never shared in profiles, groups, or searches.
                  </p>
                </div>
              </div>
              <Badge variant={profile?.isPhoneVerified ? 'success' : 'warning'}>
                {profile?.isPhoneVerified ? 'Verified' : 'Unverified'}
              </Badge>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-md)] border border-hairline bg-surface px-4 py-3">
              <span className="font-mono text-sm text-ink-primary tabular-nums-strict">
                {revealPhone
                  ? (profile?.verifiedPhone ?? 'Not available')
                  : (profile?.maskedPhone ?? 'Not available')}
              </span>

              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-pressed={revealPhone}
                leftIcon={
                  revealPhone ? (
                    <EyeOff className="h-3.5 w-3.5" aria-hidden="true" />
                  ) : (
                    <Eye className="h-3.5 w-3.5" aria-hidden="true" />
                  )
                }
                onClick={() => setRevealPhone((prev) => !prev)}
              >
                {revealPhone ? 'Hide number' : 'Reveal number'}
              </Button>
            </div>
          </div>

          <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
            <div className="p-4 flex items-start justify-between gap-3">
              <div className="flex items-start gap-3">
                <ShieldCheck className="h-4 w-4 text-accent shrink-0 mt-0.5" aria-hidden="true" />
                <div>
                  <p className="text-sm font-medium text-ink-primary">Authentication status</p>
                  <p className="mt-0.5 text-xs text-ink-secondary leading-relaxed">
                    Authenticated directly via Supabase Auth session management with automatic
                    token refresh.
                  </p>
                </div>
              </div>
              {accountStatus && (
                <Badge variant={accountStatus.account_status === 'active' ? 'success' : 'warning'}>
                  {accountStatus.account_status}
                </Badge>
              )}
            </div>

            <div className="p-4 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Laptop className="h-4 w-4 text-accent shrink-0" aria-hidden="true" />
                  <p className="text-sm font-medium text-ink-primary">Registered devices</p>
                </div>
                {backendApi.isConfigured && !metadataLoading && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
                    onClick={handleRetryMetadata}
                  >
                    Refresh
                  </Button>
                )}
              </div>

              {!backendApi.isConfigured ? (
                <p className="text-xs text-ink-secondary">
                  Configure <code className="font-mono">VITE_API_BASE_URL</code> to view
                  backend-synchronized device and session metadata.
                </p>
              ) : metadataLoading ? (
                <div className="space-y-2">
                  <ListRowSkeleton />
                </div>
              ) : metadataError ? (
                <div
                  role="alert"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-md)] border border-warning/35 bg-warning-bg px-3 py-2.5 text-xs text-ink-primary"
                >
                  <span className="inline-flex items-center gap-2">
                    <ServerOff className="h-4 w-4 text-warning shrink-0" aria-hidden="true" />
                    <span>{metadataError}</span>
                  </span>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={handleRetryMetadata}
                  >
                    Retry
                  </Button>
                </div>
              ) : devices.length === 0 ? (
                <p className="text-xs text-ink-secondary">No devices registered yet.</p>
              ) : (
                <ul className="space-y-2" aria-label="Registered devices">
                  {devices.map((device) => {
                    const trustLabel =
                      device.revoked_at || device.e2ee_trust_state === 'revoked'
                        ? 'Revoked'
                        : device.e2ee_trust_state === 'pending_approval'
                          ? 'Pending Approval'
                          : device.e2ee_trust_state === 'active'
                            ? 'Trusted E2EE'
                            : 'Active'
                    const badgeVariant =
                      device.revoked_at || device.e2ee_trust_state === 'revoked'
                        ? 'neutral'
                        : device.e2ee_trust_state === 'pending_approval'
                          ? 'warning'
                          : 'success'
                    const isSelf =
                      Boolean(device.is_current) || e2ee?.deviceIdentity?.deviceId === device.id

                    return (
                      <li
                        key={device.id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-md)] border border-hairline bg-canvas px-3.5 py-2.5 text-xs"
                      >
                        <div>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <p className="font-medium text-ink-primary">{device.device_label}</p>
                            {isSelf && <Badge variant="accent">This device</Badge>}
                          </div>
                          <p className="text-ink-secondary">
                            Platform: {device.platform} &middot; Active{' '}
                            <span className="tabular-nums-strict">
                              {formatTimestamp(device.last_active_at)}
                            </span>
                            {device.e2ee_fingerprint
                              ? ` · FP ${device.e2ee_fingerprint.slice(0, 12)}…`
                              : ''}
                          </p>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant={badgeVariant}>{trustLabel}</Badge>
                          {!device.revoked_at &&
                            device.e2ee_trust_state === 'pending_approval' &&
                            e2ee?.deviceIdentity?.trustState === 'active' &&
                            !isSelf && (
                              <Button
                                type="button"
                                size="sm"
                                variant="primary"
                                loading={deviceActionBusyId === device.id}
                                onClick={() => void handleApproveDevice(device.id)}
                              >
                                Approve
                              </Button>
                            )}
                          {!device.revoked_at && (
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              loading={deviceActionBusyId === device.id}
                              onClick={() => void handleRevokeDevice(device.id)}
                            >
                              Revoke
                            </Button>
                          )}
                        </div>
                      </li>
                    )
                  })}
                </ul>
              )}

              {backendApi.isConfigured && e2ee && (
                <div className="mt-3 rounded-[var(--radius-md)] border border-hairline bg-canvas p-3.5 space-y-2.5">
                  <p className="text-xs font-medium text-ink-primary">
                    Zero-Knowledge Recovery Backup
                  </p>
                  <p className="text-xs text-ink-secondary leading-relaxed">
                    Wrap your private device identity locally with a strong passphrase (min. 12 characters, 600,000 PBKDF2-SHA256 iterations) before uploading. Without conversation keys included, recovering on a new browser preserves identity while prior encrypted message history stays unreadable.
                  </p>
                  <label className="flex items-center gap-2 text-xs text-ink-primary">
                    <input
                      type="checkbox"
                      checked={backupIncludeSessions}
                      onChange={(e) => setBackupIncludeSessions(e.target.checked)}
                      className="rounded border-hairline"
                    />
                    <span>Also include encrypted MLS conversation keys and verified safety pins</span>
                  </label>
                  <div className="flex flex-wrap items-end gap-2">
                    <div className="min-w-[200px] flex-1">
                      <Input
                        type="password"
                        label="Backup passphrase"
                        value={backupPassphrase}
                        onChange={(e) => setBackupPassphrase(e.target.value)}
                        placeholder="Minimum 12 characters"
                      />
                    </div>
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      loading={backupBusy}
                      disabled={backupPassphrase.trim().length < 12}
                      onClick={() => void handleSaveBackup()}
                    >
                      Save Encrypted Backup
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      loading={backupBusy}
                      disabled={backupPassphrase.trim().length < 12}
                      onClick={() => void handleRestoreBackup()}
                    >
                      Restore Backup
                    </Button>
                  </div>
                  {backupMsg && (
                    <p className="text-xs text-ink-secondary" role="status">
                      {backupMsg}
                    </p>
                  )}
                </div>
              )}
            </div>

            <div className="p-4 space-y-3">
              <div className="flex items-start gap-2.5">
                <Smartphone className="h-4 w-4 text-accent shrink-0 mt-0.5" aria-hidden="true" />
                <div>
                  <p className="text-sm font-medium text-ink-primary">Session ledger</p>
                  <p className="mt-0.5 text-xs text-ink-secondary leading-relaxed">
                    Sign out this browser or revoke all active sessions across devices globally.
                  </p>
                </div>
              </div>

              {backendApi.isConfigured && !metadataLoading && !metadataError && (
                sessions.length === 0 ? (
                  <p className="text-xs text-ink-secondary">No recorded sessions yet.</p>
                ) : (
                  <ul className="space-y-2" aria-label="Session records">
                    {sessions.map((sess) => (
                      <li
                        key={sess.id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-md)] border border-hairline bg-canvas px-3.5 py-2.5 text-xs"
                      >
                        <div className="text-ink-secondary tabular-nums-strict">
                          Started {formatTimestamp(sess.created_at)} &middot; Last active{' '}
                          {formatTimestamp(sess.last_active_at)}
                        </div>
                        <div className="flex items-center gap-1.5">
                          {sess.is_current && <Badge variant="accent">Current session</Badge>}
                          <Badge variant={sess.revoked_at ? 'neutral' : 'success'}>
                            {sess.revoked_at ? 'Revoked' : 'Active'}
                          </Badge>
                        </div>
                      </li>
                    ))}
                  </ul>
                )
              )}
            </div>
          </div>

          {logoutError && (
            <div
              role="alert"
              className="rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-3.5 py-2.5 text-xs text-danger"
            >
              {logoutError}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
            <Button
              variant="secondary"
              loading={isSigningOut}
              leftIcon={<LogOut className="h-4 w-4" aria-hidden="true" />}
              onClick={() => handleSignOut('local')}
            >
              Sign out this device
            </Button>

            <Button
              variant="danger"
              disabled={isSigningOut}
              onClick={() => setGlobalSignOutOpen(true)}
            >
              Sign out all devices
            </Button>
          </div>
        </div>
      </div>

      <ConfirmationDialog
        isOpen={globalSignOutOpen}
        onClose={() => setGlobalSignOutOpen(false)}
        onConfirm={() => handleSignOut('global')}
        loading={isSigningOut}
        variant="danger"
        title="Sign out from all devices?"
        description="This revokes your active sessions across every browser and device currently signed into this account."
        confirmLabel="Sign out everywhere"
      />
    </section>
  )
}
