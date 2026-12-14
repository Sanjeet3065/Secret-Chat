import { AlertCircle } from 'lucide-react'
import { cn } from '../../utils/cn'
import { Button } from './Button'

export interface ErrorStateProps {
  title: string
  message: string
  onRetry?: () => void
  retryLabel?: string
  className?: string
}

export function ErrorState({
  title,
  message,
  onRetry,
  retryLabel = 'Try again',
  className,
}: ErrorStateProps) {
  return (
    <div
      role="alert"
      className={cn(
        'flex flex-col items-center justify-center text-center px-6 py-10 max-w-md mx-auto',
        className,
      )}
    >
      <div
        aria-hidden="true"
        className="mb-3.5 inline-flex h-11 w-11 items-center justify-center rounded-[var(--radius-lg)] bg-danger-bg text-danger border border-danger/20"
      >
        <AlertCircle className="h-5 w-5" />
      </div>
      <h2 className="text-base font-semibold text-ink-primary">{title}</h2>
      <p className="mt-1.5 text-sm text-ink-secondary leading-relaxed">{message}</p>
      {onRetry && (
        <div className="mt-4">
          <Button variant="secondary" size="sm" onClick={onRetry}>
            {retryLabel}
          </Button>
        </div>
      )}
    </div>
  )
}
