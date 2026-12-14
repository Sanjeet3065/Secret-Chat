import { useId, useRef, type KeyboardEvent, type ReactNode } from 'react'
import { cn } from '../../utils/cn'

export interface TabItem {
  id: string
  label: string
  badge?: string | number
  content?: ReactNode
}

export interface TabsProps {
  items: TabItem[]
  activeId: string
  onChange: (id: string) => void
  label: string
  variant?: 'underline' | 'segmented'
  className?: string
}

export function Tabs({
  items,
  activeId,
  onChange,
  label,
  variant = 'segmented',
  className,
}: TabsProps) {
  const baseId = useId()
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([])

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    if (items.length === 0) return
    let nextIdx: number
    if (event.key === 'ArrowRight') nextIdx = (idx + 1) % items.length
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + items.length) % items.length
    else if (event.key === 'Home') nextIdx = 0
    else if (event.key === 'End') nextIdx = items.length - 1
    else return

    event.preventDefault()
    const target = items[nextIdx]
    if (target) {
      onChange(target.id)
      tabRefs.current[nextIdx]?.focus()
    }
  }

  const activeItem = items.find((item) => item.id === activeId) ?? items[0]

  return (
    <div className={cn('flex flex-col', className)}>
      <div
        role="tablist"
        aria-label={label}
        className={cn(
          variant === 'segmented'
            ? 'inline-flex items-center gap-1 rounded-[var(--radius-md)] bg-subtle p-1 border border-hairline'
            : 'flex items-center gap-4 border-b border-hairline',
        )}
      >
        {items.map((item, idx) => {
          const selected = item.id === activeItem?.id
          const tabId = `${baseId}-tab-${item.id}`
          const panelId = `${baseId}-panel-${item.id}`

          return (
            <button
              key={item.id}
              ref={(el) => {
                tabRefs.current[idx] = el
              }}
              id={tabId}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={item.content !== undefined ? panelId : undefined}
              tabIndex={selected ? 0 : -1}
              onClick={() => onChange(item.id)}
              onKeyDown={(e) => handleKeyDown(e, idx)}
              className={cn(
                'inline-flex items-center justify-center gap-1.5 font-medium transition-colors duration-[var(--duration-fast)]',
                variant === 'segmented'
                  ? cn(
                      'flex-1 rounded-[var(--radius-sm)] px-3 py-1.5 text-xs',
                      selected
                        ? 'bg-surface text-ink-primary shadow-[var(--shadow-sm)]'
                        : 'text-ink-secondary hover:text-ink-primary',
                    )
                  : cn(
                      'pb-2.5 text-sm border-b-2 -mb-px',
                      selected
                        ? 'border-accent text-ink-primary'
                        : 'border-transparent text-ink-secondary hover:text-ink-primary',
                    ),
              )}
            >
              <span>{item.label}</span>
              {item.badge !== undefined && (
                <span className="tabular-nums-strict rounded-full bg-secondary px-1.5 py-0.5 text-[10px] text-secondary-ink leading-none">
                  {item.badge}
                </span>
              )}
            </button>
          )
        })}
      </div>

      {activeItem?.content !== undefined && (
        <div
          id={`${baseId}-panel-${activeItem.id}`}
          role="tabpanel"
          aria-labelledby={`${baseId}-tab-${activeItem.id}`}
          className="mt-4"
        >
          {activeItem.content}
        </div>
      )}
    </div>
  )
}
