import type { ReactNode } from 'react'
import { NavLink } from 'react-router'
import { cn } from '../../utils/cn'

export interface NavItemProps {
  to: string
  label: string
  icon: ReactNode
  badge?: number | string
  layout?: 'rail' | 'row' | 'bottom'
  onClick?: () => void
}

export function NavItem({
  to,
  label,
  icon,
  badge,
  layout = 'rail',
  onClick,
}: NavItemProps) {
  return (
    <NavLink
      to={to}
      onClick={onClick}
      aria-label={label}
      className={({ isActive }) =>
        cn(
          'relative flex items-center transition-colors duration-[var(--duration-fast)] select-none',
          layout === 'rail' &&
            cn(
              'flex-col justify-center gap-1 rounded-[var(--radius-md)] px-1.5 py-2 w-14 text-[11px] font-medium',
              isActive
                ? 'bg-active text-accent'
                : 'text-ink-secondary hover:bg-subtle hover:text-ink-primary',
            ),
          layout === 'row' &&
            cn(
              'gap-3 rounded-[var(--radius-md)] px-3 py-2.5 text-sm font-medium w-full',
              isActive
                ? 'bg-active text-accent'
                : 'text-ink-secondary hover:bg-subtle hover:text-ink-primary',
            ),
          layout === 'bottom' &&
            cn(
              'flex-1 flex-col justify-center gap-0.5 py-1.5 min-h-[44px] text-[11px] font-medium',
              isActive ? 'text-accent' : 'text-ink-secondary',
            ),
        )
      }
    >
      <span className="relative inline-flex items-center justify-center shrink-0" aria-hidden="true">
        {icon}
        {badge !== undefined && layout !== 'row' && (
          <span className="absolute -top-1 -right-2 min-w-[16px] h-4 px-1 rounded-full bg-accent text-accent-ink text-[10px] font-semibold flex items-center justify-center tabular-nums-strict">
            {badge}
          </span>
        )}
      </span>
      <span className={cn(layout === 'rail' && 'truncate max-w-full')}>{label}</span>
      {badge !== undefined && layout === 'row' && (
        <span className="ml-auto rounded-full bg-accent-subtle text-accent px-2 py-0.5 text-xs font-semibold tabular-nums-strict">
          {badge}
        </span>
      )}
    </NavLink>
  )
}
