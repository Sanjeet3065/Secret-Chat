import type { ReactNode } from 'react'
import { AlertCircle, Moon, ShieldCheck, Sun, X } from 'lucide-react'
import { IconButton } from '../../../components/ui'
import { SkipLink } from '../../../components/feedback/SkipLink'
import { useAuth, useTheme } from '../../../hooks/useAppContexts'

export interface AuthLayoutProps {
  title: string
  subtitle: string
  children: ReactNode
  footer?: ReactNode
}

export function AuthLayout({ title, subtitle, children, footer }: AuthLayoutProps) {
  const { resolvedTheme, setPreference } = useTheme()
  const { isConfigured, configError, authError, clearAuthError } = useAuth()

  const toggleTheme = () => {
    setPreference(resolvedTheme === 'dark' ? 'light' : 'dark')
  }

  return (
    <div className="min-h-dvh w-full flex flex-col bg-canvas text-ink-primary">
      <SkipLink />

      <header className="flex items-center justify-between border-b border-hairline bg-surface px-4 sm:px-6 h-14 shrink-0">
        <div className="flex items-center gap-2.5 min-w-0">
          <span
            aria-hidden="true"
            className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-md)] bg-accent text-accent-ink shrink-0"
          >
            <svg viewBox="0 0 24 24" className="h-4 w-4 fill-none stroke-current" strokeWidth={2}>
              <path d="M6.5 8.5A3.5 3.5 0 0 1 10 5h4a3.5 3.5 0 0 1 3.5 3.5v4A5.5 5.5 0 0 1 12 18a5.5 5.5 0 0 1-5.5-5.5v-4Z" />
              <circle cx="12" cy="11" r="1.75" className="fill-current stroke-none" />
            </svg>
          </span>
          <span className="text-sm font-semibold text-ink-primary truncate">
            Privacy Messaging Platform
          </span>
        </div>

        <IconButton
          label={resolvedTheme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
          onClick={toggleTheme}
          icon={
            resolvedTheme === 'dark' ? (
              <Sun className="h-4 w-4" aria-hidden="true" />
            ) : (
              <Moon className="h-4 w-4" aria-hidden="true" />
            )
          }
        />
      </header>

      <main
        id="main-workspace"
        tabIndex={-1}
        className="flex-1 flex items-center justify-center px-4 py-8 sm:px-6"
      >
        <div className="w-full max-w-[440px] space-y-4">
          {!isConfigured && configError && (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-[var(--radius-md)] border border-warning/30 bg-warning-bg px-4 py-3 text-xs text-ink-primary"
            >
              <AlertCircle className="h-4 w-4 text-warning shrink-0 mt-0.5" aria-hidden="true" />
              <p className="leading-relaxed">{configError}</p>
            </div>
          )}

          {authError && (
            <div
              role="alert"
              className="flex items-start justify-between gap-2.5 rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-4 py-3 text-xs text-ink-primary"
            >
              <div className="flex items-start gap-2">
                <AlertCircle className="h-4 w-4 text-danger shrink-0 mt-0.5" aria-hidden="true" />
                <p className="leading-relaxed">{authError}</p>
              </div>
              <button
                type="button"
                aria-label="Dismiss authentication message"
                onClick={clearAuthError}
                className="text-ink-secondary hover:text-ink-primary shrink-0"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </div>
          )}

          <section
            aria-labelledby="auth-page-title"
            className="rounded-[var(--radius-lg)] border border-hairline bg-surface p-6 sm:p-7 shadow-[var(--shadow-sm)]"
          >
            <div className="mb-6">
              <h1 id="auth-page-title" className="text-xl font-semibold text-ink-primary tracking-tight">
                {title}
              </h1>
              <p className="mt-1.5 text-sm text-ink-secondary leading-relaxed">{subtitle}</p>
            </div>

            {children}
          </section>

          {footer && (
            <div className="rounded-[var(--radius-md)] border border-hairline bg-surface px-5 py-3.5 text-sm text-ink-secondary">
              {footer}
            </div>
          )}

          <p className="flex items-center justify-center gap-1.5 text-center text-xs text-ink-muted">
            <ShieldCheck className="h-3.5 w-3.5 text-accent shrink-0" aria-hidden="true" />
            <span>Your phone number is used strictly for private account verification.</span>
          </p>
        </div>
      </main>
    </div>
  )
}
