import { useState, type InputHTMLAttributes } from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { Input } from '../../../components/ui'

export interface PasswordFieldProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'size'> {
  label: string
  helperText?: string
  error?: string
}

export function PasswordField({
  label,
  helperText,
  error,
  disabled,
  ...props
}: PasswordFieldProps) {
  const [visible, setVisible] = useState(false)

  return (
    <Input
      label={label}
      type={visible ? 'text' : 'password'}
      helperText={helperText}
      error={error}
      disabled={disabled}
      rightAdornment={
        <button
          type="button"
          disabled={disabled}
          aria-label={visible ? `Hide ${label.toLowerCase()}` : `Show ${label.toLowerCase()}`}
          aria-pressed={visible}
          onClick={() => setVisible((prev) => !prev)}
          className="inline-flex h-7 w-7 items-center justify-center rounded-[var(--radius-sm)] text-ink-muted hover:text-ink-primary hover:bg-subtle disabled:opacity-50"
        >
          {visible ? (
            <EyeOff className="h-4 w-4" aria-hidden="true" />
          ) : (
            <Eye className="h-4 w-4" aria-hidden="true" />
          )}
        </button>
      }
      {...props}
    />
  )
}
