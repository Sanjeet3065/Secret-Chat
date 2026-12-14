import { useId, useRef, type ClipboardEvent, type KeyboardEvent } from 'react'
import { cn } from '../../../utils/cn'

export interface OtpInputProps {
  value: string
  onChange: (nextValue: string) => void
  error?: string
  disabled?: boolean
}

const OTP_LENGTH = 6

export function OtpInput({ value, onChange, error, disabled = false }: OtpInputProps) {
  const groupId = useId()
  const errorId = `${groupId}-error`
  const inputRefs = useRef<Array<HTMLInputElement | null>>([])

  const digits = Array.from({ length: OTP_LENGTH }, (_, idx) => value[idx] ?? '')

  const focusIndex = (index: number) => {
    const clamped = Math.max(0, Math.min(OTP_LENGTH - 1, index))
    inputRefs.current[clamped]?.focus()
    inputRefs.current[clamped]?.select()
  }

  const updateAt = (index: number, char: string) => {
    const nextDigits = [...digits]
    nextDigits[index] = char
    onChange(nextDigits.join(''))
  }

  const handleDigitInput = (index: number, raw: string) => {
    const cleaned = raw.replace(/\D/g, '')
    if (!cleaned) {
      updateAt(index, '')
      return
    }

    if (cleaned.length > 1) {
      // Handle multi-digit autofill / mobile SMS paste into a single box.
      const next = (value.slice(0, index) + cleaned).replace(/\D/g, '').slice(0, OTP_LENGTH)
      onChange(next)
      focusIndex(Math.min(OTP_LENGTH - 1, next.length))
      return
    }

    updateAt(index, cleaned)
    if (index < OTP_LENGTH - 1) {
      focusIndex(index + 1)
    }
  }

  const handleKeyDown = (index: number, event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Backspace') {
      if (digits[index]) {
        event.preventDefault()
        updateAt(index, '')
      } else if (index > 0) {
        event.preventDefault()
        updateAt(index - 1, '')
        focusIndex(index - 1)
      }
    } else if (event.key === 'ArrowLeft' && index > 0) {
      event.preventDefault()
      focusIndex(index - 1)
    } else if (event.key === 'ArrowRight' && index < OTP_LENGTH - 1) {
      event.preventDefault()
      focusIndex(index + 1)
    }
  }

  const handlePaste = (event: ClipboardEvent<HTMLInputElement>) => {
    event.preventDefault()
    const pasted = event.clipboardData.getData('text').replace(/\D/g, '').slice(0, OTP_LENGTH)
    if (!pasted) return
    onChange(pasted)
    focusIndex(Math.min(OTP_LENGTH - 1, pasted.length - 1))
  }

  return (
    <div className="space-y-2">
      <div
        role="group"
        aria-label="6-digit verification code"
        aria-describedby={error ? errorId : undefined}
        className="grid grid-cols-6 gap-2"
      >
        {digits.map((digit, index) => (
          <input
            key={index}
            ref={(el) => {
              inputRefs.current[index] = el
            }}
            id={`${groupId}-digit-${index}`}
            name={`otp-digit-${index + 1}`}
            type="text"
            inputMode="numeric"
            pattern="[0-9]*"
            maxLength={6}
            autoComplete={index === 0 ? 'one-time-code' : 'off'}
            disabled={disabled}
            aria-label={`Digit ${index + 1} of ${OTP_LENGTH}`}
            aria-invalid={Boolean(error) || undefined}
            value={digit}
            onChange={(event) => handleDigitInput(index, event.target.value)}
            onKeyDown={(event) => handleKeyDown(index, event)}
            onPaste={handlePaste}
            className={cn(
              'h-12 w-full rounded-[var(--radius-md)] border bg-surface text-center font-mono text-lg font-semibold text-ink-primary tabular-nums-strict',
              'transition-colors duration-[var(--duration-fast)] focus:outline-none',
              error
                ? 'border-danger focus:ring-2 focus:ring-danger/25'
                : 'border-strong focus:border-accent focus:ring-2 focus:ring-accent/20',
              disabled && 'opacity-50 bg-subtle cursor-not-allowed',
            )}
          />
        ))}
      </div>
      {error && (
        <p id={errorId} role="alert" className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  )
}
