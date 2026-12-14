import { forwardRef, useId, type InputHTMLAttributes, type ReactNode } from 'react'
import { cn } from '../../utils/cn'

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'size'> {
  label?: string
  helperText?: string
  error?: string
  leftAdornment?: ReactNode
  rightAdornment?: ReactNode
  inputSize?: 'sm' | 'md'
}

export const Input = forwardRef<HTMLInputElement, InputProps>(function Input(
  {
    label,
    helperText,
    error,
    leftAdornment,
    rightAdornment,
    inputSize = 'md',
    id,
    name,
    className,
    disabled,
    ...props
  },
  ref,
) {
  const generatedId = useId()
  const inputId = id ?? generatedId
  const helperId = `${inputId}-helper`
  const errorId = `${inputId}-error`

  const describedBy = error ? errorId : helperText ? helperId : undefined

  return (
    <div className={cn('flex flex-col gap-1.5', className)}>
      {label && (
        <label
          htmlFor={inputId}
          className="text-sm font-medium text-ink-primary select-none"
        >
          {label}
        </label>
      )}
      <div
        className={cn(
          'flex items-center gap-2 rounded-[var(--radius-md)] border bg-surface px-3',
          'transition-colors duration-[var(--duration-fast)]',
          inputSize === 'sm' ? 'h-8 text-xs' : 'h-10 text-sm',
          error
            ? 'border-danger focus-within:ring-2 focus-within:ring-danger/25'
            : 'border-strong focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/20',
          disabled && 'opacity-50 bg-subtle cursor-not-allowed',
        )}
      >
        {leftAdornment && (
          <span className="text-ink-muted shrink-0 inline-flex items-center" aria-hidden="true">
            {leftAdornment}
          </span>
        )}
        <input
          ref={ref}
          id={inputId}
          name={name ?? inputId}
          disabled={disabled}
          aria-invalid={Boolean(error) || undefined}
          aria-describedby={describedBy}
          className="w-full bg-transparent text-ink-primary placeholder:text-ink-muted focus:outline-none disabled:cursor-not-allowed"
          {...props}
        />
        {rightAdornment && (
          <span className="shrink-0 inline-flex items-center">{rightAdornment}</span>
        )}
      </div>
      {error ? (
        <p id={errorId} role="alert" className="text-xs text-danger">
          {error}
        </p>
      ) : helperText ? (
        <p id={helperId} className="text-xs text-ink-secondary">
          {helperText}
        </p>
      ) : null}
    </div>
  )
})
