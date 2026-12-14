import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { cn } from '../../utils/cn'

export type IconButtonVariant = 'ghost' | 'subtle' | 'primary' | 'danger'
export type IconButtonSize = 'sm' | 'md' | 'lg'

export interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  label: string
  variant?: IconButtonVariant
  size?: IconButtonSize
  icon: ReactNode
}

const VARIANT_CLASSES: Record<IconButtonVariant, string> = {
  ghost: 'bg-transparent text-ink-secondary hover:text-ink-primary hover:bg-subtle',
  subtle: 'bg-subtle text-ink-primary hover:bg-secondary border border-hairline',
  primary: 'bg-accent text-accent-ink hover:bg-accent-hover',
  danger: 'bg-transparent text-danger hover:bg-danger-bg',
}

const SIZE_CLASSES: Record<IconButtonSize, string> = {
  sm: 'h-8 w-8 rounded-[var(--radius-sm)]',
  md: 'h-9 w-9 min-h-[44px] min-w-[44px] sm:min-h-0 sm:min-w-0 rounded-[var(--radius-md)]',
  lg: 'h-11 w-11 rounded-[var(--radius-md)]',
}

export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton(
  { label, variant = 'ghost', size = 'md', icon, className, type = 'button', ...props },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      aria-label={label}
      title={props.title ?? label}
      className={cn(
        'inline-flex items-center justify-center shrink-0 select-none',
        'transition-colors duration-[var(--duration-fast)]',
        'disabled:opacity-50 disabled:cursor-not-allowed',
        VARIANT_CLASSES[variant],
        SIZE_CLASSES[size],
        className,
      )}
      {...props}
    >
      {icon}
    </button>
  )
})
