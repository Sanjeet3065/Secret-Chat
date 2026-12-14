import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { cn } from '../../utils/cn'

export interface DropdownMenuItem {
  id: string
  label: string
  icon?: ReactNode
  variant?: 'default' | 'danger'
  disabled?: boolean
  dividerBefore?: boolean
  onSelect: () => void
}

export interface DropdownMenuProps {
  trigger: (props: {
    id: string
    'aria-haspopup': 'menu'
    'aria-expanded': boolean
    'aria-controls': string
    onClick: () => void
  }) => ReactNode
  items: DropdownMenuItem[]
  align?: 'left' | 'right'
  placement?: 'bottom' | 'top'
  label: string
}

export function DropdownMenu({
  trigger,
  items,
  align = 'right',
  placement = 'bottom',
  label,
}: DropdownMenuProps) {
  const [isOpen, setIsOpen] = useState(false)
  const activeIndexRef = useRef(0)
  const containerRef = useRef<HTMLDivElement>(null)
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([])
  const triggerId = useId()
  const menuId = useId()

  const enabledIndices = items
    .map((item, idx) => (item.disabled ? -1 : idx))
    .filter((idx) => idx !== -1)

  useEffect(() => {
    if (!isOpen) return

    const firstEnabled = enabledIndices[0]
    if (firstEnabled !== undefined) {
      activeIndexRef.current = firstEnabled
      window.requestAnimationFrame(() => {
        itemRefs.current[firstEnabled]?.focus()
      })
    }

    const handlePointerDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setIsOpen(false)
      }
    }

    const handleEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') {
        setIsOpen(false)
        const triggerEl = document.getElementById(triggerId)
        triggerEl?.focus()
      }
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleEscape)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleEscape)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, triggerId])

  const moveFocus = (direction: 'next' | 'prev' | 'first' | 'last') => {
    if (enabledIndices.length === 0) return
    const currentPos = Math.max(0, enabledIndices.indexOf(activeIndexRef.current))
    let nextPos: number

    if (direction === 'first') nextPos = 0
    else if (direction === 'last') nextPos = enabledIndices.length - 1
    else if (direction === 'next') nextPos = (currentPos + 1) % enabledIndices.length
    else nextPos = (currentPos - 1 + enabledIndices.length) % enabledIndices.length

    const targetIndex = enabledIndices[nextPos]
    if (targetIndex !== undefined) {
      activeIndexRef.current = targetIndex
      itemRefs.current[targetIndex]?.focus()
    }
  }

  const handleMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      moveFocus('next')
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      moveFocus('prev')
    } else if (event.key === 'Home') {
      event.preventDefault()
      moveFocus('first')
    } else if (event.key === 'End') {
      event.preventDefault()
      moveFocus('last')
    } else if (event.key === 'Tab') {
      setIsOpen(false)
    }
  }

  return (
    <div ref={containerRef} className="relative inline-flex">
      {trigger({
        id: triggerId,
        'aria-haspopup': 'menu',
        'aria-expanded': isOpen,
        'aria-controls': menuId,
        onClick: () => setIsOpen((prev) => !prev),
      })}

      {isOpen && (
        <div
          id={menuId}
          role="menu"
          aria-label={label}
          aria-labelledby={triggerId}
          onKeyDown={handleMenuKeyDown}
          className={cn(
            'absolute z-50 min-w-[200px] rounded-[var(--radius-md)]',
            'border border-hairline bg-surface p-1 shadow-[var(--shadow-md)]',
            placement === 'top' ? 'bottom-full mb-1.5' : 'top-full mt-1.5',
            align === 'right' ? 'right-0' : 'left-0',
          )}
        >
          {items.map((item, idx) => (
            <div key={item.id}>
              {item.dividerBefore && (
                <div role="separator" className="my-1 border-t border-hairline" />
              )}
              <button
                ref={(el) => {
                  itemRefs.current[idx] = el
                }}
                type="button"
                role="menuitem"
                disabled={item.disabled}
                onClick={() => {
                  if (item.disabled) return
                  setIsOpen(false)
                  item.onSelect()
                }}
                className={cn(
                  'flex w-full items-center gap-2.5 rounded-[var(--radius-sm)] px-2.5 py-2 text-left text-sm',
                  'transition-colors duration-[var(--duration-fast)]',
                  'disabled:opacity-50 disabled:cursor-not-allowed',
                  item.variant === 'danger'
                    ? 'text-danger hover:bg-danger-bg focus:bg-danger-bg'
                    : 'text-ink-primary hover:bg-subtle focus:bg-subtle',
                )}
              >
                {item.icon && (
                  <span className="shrink-0 inline-flex items-center" aria-hidden="true">
                    {item.icon}
                  </span>
                )}
                <span className="truncate">{item.label}</span>
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
