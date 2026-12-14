import { useState, type ReactNode } from 'react'
import { Monitor, Moon, RotateCcw, Sun, User } from 'lucide-react'
import { useNavigate } from 'react-router'
import { Avatar, Badge, Button, ConfirmationDialog } from '../../components/ui'
import { useAuth, useTheme, useToast } from '../../hooks/useAppContexts'
import type { ThemePreference } from '../../context/themeContextDef'

export default function SettingsPage() {
  const navigate = useNavigate()
  const { profile } = useAuth()
  const {
    preference,
    resolvedTheme,
    density,
    reducedMotion,
    setPreference,
    setDensity,
    setReducedMotion,
    resetPreferences,
  } = useTheme()
  const { showToast } = useToast()

  const [resetDialogOpen, setResetDialogOpen] = useState(false)
  const displayName = profile?.displayName ?? 'Member'

  return (
    <section aria-labelledby="settings-heading" className="flex h-full flex-col bg-surface">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline px-6 py-4">
        <div>
          <h1 id="settings-heading" className="text-lg font-semibold text-ink-primary">
            Settings & Appearance
          </h1>
          <p className="mt-0.5 text-sm text-ink-secondary">
            Customize theme, reading density, motion sensitivity, and workspace preferences.
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          leftIcon={<RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />}
          onClick={() => setResetDialogOpen(true)}
        >
          Reset preferences
        </Button>
      </header>

      <div className="flex-1 overflow-y-auto p-6">
        <div className="mx-auto max-w-2xl space-y-6">
          <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-5 flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-3.5 min-w-0">
              <Avatar displayName={displayName} size="lg" />
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <p className="text-sm font-semibold text-ink-primary truncate">{displayName}</p>
                  <Badge variant={profile?.isPhoneVerified ? 'success' : 'neutral'}>
                    {profile?.isPhoneVerified ? 'Verified' : 'Profile'}
                  </Badge>
                </div>
                <p className="text-xs text-ink-secondary mt-0.5">
                  Public messaging identity uses display name only — never phone numbers.
                </p>
              </div>
            </div>

            <Button
              variant="secondary"
              size="sm"
              leftIcon={<User className="h-3.5 w-3.5" aria-hidden="true" />}
              onClick={() => navigate('/profile')}
            >
              Manage profile
            </Button>
          </div>

          <div className="rounded-[var(--radius-lg)] border border-hairline bg-surface divide-y divide-hairline">
            <div className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium text-ink-primary">Color theme</p>
                <p className="text-xs text-ink-secondary mt-0.5">
                  Active theme: {resolvedTheme === 'dark' ? 'Dark slate' : 'Light paper'}
                </p>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {(
                  [
                    ['light', 'Light', <Sun key="sun" className="h-3.5 w-3.5" aria-hidden="true" />],
                    ['dark', 'Dark', <Moon key="moon" className="h-3.5 w-3.5" aria-hidden="true" />],
                    [
                      'system',
                      'System',
                      <Monitor key="sys" className="h-3.5 w-3.5" aria-hidden="true" />,
                    ],
                  ] as Array<[ThemePreference, string, ReactNode]>
                ).map(([value, label, icon]) => (
                  <Button
                    key={value}
                    size="sm"
                    variant={preference === value ? 'primary' : 'secondary'}
                    aria-pressed={preference === value}
                    leftIcon={icon}
                    onClick={() => setPreference(value)}
                  >
                    {label}
                  </Button>
                ))}
              </div>
            </div>

            <div className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div>
                <p className="text-sm font-medium text-ink-primary">Interface density</p>
                <p className="text-xs text-ink-secondary mt-0.5">
                  Adjust spacing rhythm across conversation and directory lists.
                </p>
              </div>
              <div className="flex gap-1.5">
                <Button
                  size="sm"
                  variant={density === 'comfortable' ? 'primary' : 'secondary'}
                  aria-pressed={density === 'comfortable'}
                  onClick={() => setDensity('comfortable')}
                >
                  Comfortable
                </Button>
                <Button
                  size="sm"
                  variant={density === 'compact' ? 'primary' : 'secondary'}
                  aria-pressed={density === 'compact'}
                  onClick={() => setDensity('compact')}
                >
                  Compact
                </Button>
              </div>
            </div>

            <div className="p-4 flex items-center justify-between gap-4">
              <div>
                <p className="text-sm font-medium text-ink-primary">Reduced motion</p>
                <p className="text-xs text-ink-secondary mt-0.5">
                  Minimize UI transitions and pulse animations across the workspace.
                </p>
              </div>
              <Button
                size="sm"
                variant={reducedMotion ? 'primary' : 'secondary'}
                aria-pressed={reducedMotion}
                onClick={() => setReducedMotion(!reducedMotion)}
              >
                {reducedMotion ? 'Reduced' : 'Standard'}
              </Button>
            </div>
          </div>
        </div>
      </div>

      <ConfirmationDialog
        isOpen={resetDialogOpen}
        onClose={() => setResetDialogOpen(false)}
        onConfirm={() => {
          resetPreferences()
          setResetDialogOpen(false)
          showToast({
            title: 'Preferences restored',
            description: 'Theme, density, and motion settings reverted to defaults.',
            variant: 'info',
          })
        }}
        title="Reset appearance preferences?"
        description="This restores Light/Dark mode to System default and resets density and motion overrides stored in this browser."
        confirmLabel="Reset settings"
        variant="danger"
      />
    </section>
  )
}
