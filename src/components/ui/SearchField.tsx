import { useId, useRef, type InputHTMLAttributes } from 'react'
import { Search, X } from 'lucide-react'
import { cn } from '../../utils/cn'

export interface SearchFieldProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'value' | 'onChange'> {
  value: string
  onChange: (value: string) => void
  label: string
  onClear?: () => void
}

export function SearchField({
  value,
  onChange,
  label,
  onClear,
  placeholder = 'Search',
  className,
  disabled,
  id,
  name,
  ...props
}: SearchFieldProps) {
  const generatedId = useId()
  const inputId = id ?? generatedId
  const inputRef = useRef<HTMLInputElement>(null)

  const handleClear = () => {
    onChange('')
    onClear?.()
    inputRef.current?.focus()
  }

  return (
    <div
      className={cn(
        'flex items-center gap-2 h-9 rounded-[var(--radius-md)] border border-hairline bg-subtle px-3',
        'focus-within:bg-surface focus-within:border-accent transition-colors duration-[var(--duration-fast)]',
        disabled && 'opacity-50 cursor-not-allowed',
        className,
      )}
    >
      <Search className="h-4 w-4 text-ink-muted shrink-0" aria-hidden="true" />
      <input
        ref={inputRef}
        id={inputId}
        name={name ?? inputId}
        type="search"
        value={value}
        disabled={disabled}
        aria-label={label}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Escape' && value.length > 0) {
            event.preventDefault()
            handleClear()
          }
        }}
        className="w-full bg-transparent text-sm text-ink-primary placeholder:text-ink-muted focus:outline-none [&::-webkit-search-cancel-button]:hidden"
        {...props}
      />
      {value.length > 0 && !disabled && (
        <button
          type="button"
          onClick={handleClear}
          aria-label={`Clear ${label.toLowerCase()}`}
          className="inline-flex h-5 w-5 items-center justify-center rounded-full text-ink-muted hover:text-ink-primary hover:bg-secondary"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      )}
    </div>
  )
}
