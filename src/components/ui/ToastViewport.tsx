import { createPortal } from 'react-dom'
import { AlertCircle, AlertTriangle, CheckCircle2, Info, X } from 'lucide-react'
import { useToast } from '../../hooks/useAppContexts'
import type { ToastVariant } from '../../context/toastContextDef'
import { cn } from '../../utils/cn'

const VARIANT_STYLES: Record<ToastVariant, string> = {
  info: 'border-hairline bg-surface text-ink-primary',
  success: 'border-success/30 bg-success-bg text-ink-primary',
  warning: 'border-warning/30 bg-warning-bg text-ink-primary',
  danger: 'border-danger/30 bg-danger-bg text-ink-primary',
}

function VariantIcon({ variant }: { variant: ToastVariant }) {
  if (variant === 'success') {
    return <CheckCircle2 className="h-4 w-4 text-success shrink-0" aria-hidden="true" />
  }
  if (variant === 'warning') {
    return <AlertTriangle className="h-4 w-4 text-warning shrink-0" aria-hidden="true" />
  }
  if (variant === 'danger') {
    return <AlertCircle className="h-4 w-4 text-danger shrink-0" aria-hidden="true" />
  }
  return <Info className="h-4 w-4 text-accent shrink-0" aria-hidden="true" />
}

export function ToastViewport() {
  const { toasts, dismissToast } = useToast()

  if (toasts.length === 0) return null

  return createPortal(
    <div
      aria-label="Notifications"
      className="fixed bottom-16 right-4 md:bottom-5 z-50 flex w-full max-w-sm flex-col gap-2 pointer-events-none px-4 sm:px-0"
    >
      {toasts.map((toast) => (
        <div
          key={toast.id}
          role={toast.variant === 'danger' ? 'alert' : 'status'}
          aria-live={toast.variant === 'danger' ? 'assertive' : 'polite'}
          className={cn(
            'pointer-events-auto flex items-start gap-3 rounded-[var(--radius-md)] border px-4 py-3 shadow-[var(--shadow-md)]',
            VARIANT_STYLES[toast.variant],
          )}
        >
          <span className="mt-0.5">
            <VariantIcon variant={toast.variant} />
          </span>
          <div className="flex-1 min-w-0">
            <p className="text-sm font-medium text-ink-primary">{toast.title}</p>
            {toast.description && (
              <p className="mt-0.5 text-xs text-ink-secondary leading-relaxed">
                {toast.description}
              </p>
            )}
          </div>
          <button
            type="button"
            aria-label={`Dismiss notification: ${toast.title}`}
            onClick={() => dismissToast(toast.id)}
            className="inline-flex h-6 w-6 items-center justify-center rounded-[var(--radius-sm)] text-ink-secondary hover:text-ink-primary hover:bg-subtle shrink-0"
          >
            <X className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      ))}
    </div>,
    document.body,
  )
}
