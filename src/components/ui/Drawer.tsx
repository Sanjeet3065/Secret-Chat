import { useId, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import { cn } from '../../utils/cn'
import { useFocusTrap } from '../../hooks/useFocusTrap'
import { IconButton } from './IconButton'

export interface DrawerProps {
  isOpen: boolean
  onClose: () => void
  title: string
  subtitle?: string
  side?: 'right' | 'left'
  children: ReactNode
  footer?: ReactNode
}

export function Drawer({
  isOpen,
  onClose,
  title,
  subtitle,
  side = 'right',
  children,
  footer,
}: DrawerProps) {
  const panelRef = useRef<HTMLDivElement>(null)
  const titleId = useId()
  const subtitleId = useId()

  useFocusTrap(isOpen, panelRef, onClose)

  if (!isOpen) return null

  return createPortal(
    <div
      className={cn(
        'fixed inset-0 z-50 flex bg-overlay',
        side === 'right' ? 'justify-end' : 'justify-start',
      )}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose()
        }
      }}
    >
      <aside
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={subtitle ? subtitleId : undefined}
        tabIndex={-1}
        className={cn(
          'flex h-full w-full max-w-md flex-col bg-surface shadow-[var(--shadow-lg)] focus:outline-none',
          side === 'right' ? 'border-l border-hairline' : 'border-r border-hairline',
        )}
      >
        <div className="flex items-start justify-between gap-3 border-b border-hairline px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="text-base font-semibold text-ink-primary truncate">
              {title}
            </h2>
            {subtitle && (
              <p id={subtitleId} className="mt-0.5 text-xs text-ink-secondary">
                {subtitle}
              </p>
            )}
          </div>
          <IconButton
            label="Close panel"
            size="sm"
            onClick={onClose}
            icon={<X className="h-4 w-4" aria-hidden="true" />}
          />
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>

        {footer && (
          <div className="border-t border-hairline px-5 py-3.5 bg-canvas/50">{footer}</div>
        )}
      </aside>
    </div>,
    document.body,
  )
}
