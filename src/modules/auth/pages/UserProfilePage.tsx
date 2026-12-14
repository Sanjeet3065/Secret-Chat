import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Calendar, CheckCircle2, KeyRound, RefreshCw, ServerOff, ShieldCheck } from 'lucide-react'
import { useNavigate } from 'react-router'
import { Avatar, Badge, Button, Input } from '../../../components/ui'
import { useAuth, useToast } from '../../../hooks/useAppContexts'
import {
  ApiClientError,
  backendApi,
  type BackendProfileDto,
} from '../../../lib/apiClient'
import { validateDisplayName } from '../utils/validation'

function formatCreatedAt(isoDate: string | null): string {
  if (!isoDate) return 'Unavailable'
  const parsed = new Date(isoDate)
  if (Number.isNaN(parsed.getTime())) return 'Unavailable'
  return new Intl.DateTimeFormat(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  }).format(parsed)
}

export default function UserProfilePage() {
  const navigate = useNavigate()
  const { profile, updateDisplayName } = useAuth()
  const { showToast } = useToast()

  const [draftName, setDraftName] = useState<string | null>(null)
  const [nameError, setNameError] = useState<string | undefined>()
  const [saveError, setSaveError] = useState<string | undefined>()
  const [isSaving, setIsSaving] = useState(false)

  const [serverProfile, setServerProfile] = useState<BackendProfileDto | null>(null)
  const [backendLoading, setBackendLoading] = useState(() => backendApi.isConfigured)
  const [backendError, setBackendError] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  useEffect(() => {
    if (!backendApi.isConfigured) {
      return
    }
    const controller = new AbortController()
    let active = true

    backendApi
      .getProfile(controller.signal)
      .then((dto) => {
        if (!active) return
        setServerProfile(dto)
        setBackendError(null)
        setBackendLoading(false)
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof ApiClientError && err.kind === 'aborted')) {
          return
        }
        setServerProfile(null)
        setBackendError(
          err instanceof ApiClientError
            ? err.message
            : 'Backend profile service is currently unavailable.',
        )
        setBackendLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [reloadNonce])

  const handleRetryBackendProfile = useCallback(() => {
    if (!backendApi.isConfigured) return
    setBackendLoading(true)
    setBackendError(null)
    setReloadNonce((n) => n + 1)
  }, [])

  const effectiveDisplayName =
    serverProfile?.display_name ?? profile?.displayName ?? 'Member'
  const displayNameInput = draftName ?? (serverProfile?.display_name ?? profile?.displayName ?? '')

  const handleSave = async (event: FormEvent) => {
    event.preventDefault()
    if (isSaving) return

    setSaveError(undefined)
    const check = validateDisplayName(displayNameInput)
    setNameError(check.error)
    if (!check.valid) return

    setIsSaving(true)
    try {
      if (backendApi.isConfigured) {
        try {
          const updatedDto = await backendApi.updateDisplayName(check.normalized)
          setServerProfile(updatedDto)
        } catch (err) {
          setSaveError(
            err instanceof ApiClientError
              ? err.message
              : 'Unable to update backend profile right now.',
          )
          return
        }
      }

      const res = await updateDisplayName(check.normalized)
      if (!res.ok) {
        setSaveError(res.error ?? 'Failed to save profile.')
        return
      }
      setDraftName(null)
      showToast({
        title: 'Profile updated',
        description: `Your display name is now "${check.normalized}".`,
        variant: 'success',
      })
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <section aria-labelledby="profile-heading" className="flex h-full flex-col bg-surface">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline px-6 py-4">
        <div>
          <h1 id="profile-heading" className="text-lg font-semibold text-ink-primary">
            User Profile
          </h1>
          <p className="mt-0.5 text-sm text-ink-secondary">
            Manage how your display name appears to contacts and groups.
          </p>
        </div>

        <Button
          variant="secondary"
          size="sm"
          leftIcon={<KeyRound className="h-3.5 w-3.5" aria-hidden="true" />}
          onClick={() => navigate('/account')}
        >
          Account settings
        </Button>
      </header>

      <div className="flex-1 overflow-y-auto p-6">
        <div className="mx-auto max-w-2xl space-y-6">
          {backendApi.isConfigured && backendError && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-lg)] border border-warning/35 bg-warning-bg px-4 py-3 text-xs text-ink-primary"
            >
              <div className="flex items-start gap-2.5 min-w-0">
                <ServerOff className="h-4 w-4 text-warning shrink-0 mt-0.5" aria-hidden="true" />
                <div>
                  <p className="font-medium">Backend profile synchronization unavailable</p>
                  <p className="mt-0.5 text-ink-secondary">{backendError}</p>
                </div>
              </div>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                leftIcon={<RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />}
                onClick={handleRetryBackendProfile}
              >
                Retry
              </Button>
            </div>
          )}

          <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-5 flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-3.5 min-w-0">
              <Avatar displayName={effectiveDisplayName} size="lg" />
              <div className="min-w-0">
                <p className="text-base font-semibold text-ink-primary truncate">
                  {effectiveDisplayName}
                </p>
                <p className="mt-0.5 text-xs text-ink-secondary">
                  Public identity uses display name only — no @handles or public phone listings.
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {serverProfile && (
                <Badge variant={serverProfile.account_status === 'active' ? 'accent' : 'warning'}>
                  <span>Backend synced</span>
                </Badge>
              )}
              <Badge variant={profile?.isPhoneVerified ? 'success' : 'warning'}>
                <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                <span>{profile?.isPhoneVerified ? 'Verified session' : 'Verification pending'}</span>
              </Badge>
            </div>
          </div>

          <form
            onSubmit={handleSave}
            noValidate
            className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-5 space-y-4"
          >
            <Input
              label="Display name"
              value={displayNameInput}
              error={nameError}
              disabled={isSaving || backendLoading}
              helperText="1 to 64 characters. Visible to approved contacts and inside group rosters."
              onChange={(e) => {
                setDraftName(e.target.value)
                if (nameError) setNameError(undefined)
              }}
            />

            {saveError && (
              <div
                role="alert"
                className="rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-3.5 py-2.5 text-xs text-danger"
              >
                {saveError}
              </div>
            )}

            <div className="flex items-center justify-end">
              <Button
                type="submit"
                variant="primary"
                loading={isSaving}
                disabled={backendLoading}
              >
                Save profile
              </Button>
            </div>
          </form>

          <div className="grid gap-4 sm:grid-cols-2">
            <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-4">
              <div className="flex items-center gap-2 text-xs font-medium text-ink-secondary">
                <Calendar className="h-4 w-4 text-accent" aria-hidden="true" />
                <span>Account created</span>
              </div>
              <p className="mt-1.5 text-sm font-medium text-ink-primary tabular-nums-strict">
                {formatCreatedAt(serverProfile?.created_at ?? profile?.createdAt ?? null)}
              </p>
            </div>

            <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-4">
              <div className="flex items-center gap-2 text-xs font-medium text-ink-secondary">
                <ShieldCheck className="h-4 w-4 text-accent" aria-hidden="true" />
                <span>Verified phone privacy</span>
              </div>
              <p className="mt-1.5 text-xs text-ink-secondary leading-relaxed">
                Your phone number is visible strictly to you inside{' '}
                <button
                  type="button"
                  onClick={() => navigate('/account')}
                  className="font-medium text-accent hover:underline"
                >
                  Account settings
                </button>
                .
              </p>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
