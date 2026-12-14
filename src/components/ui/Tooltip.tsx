import { cloneElement, isValidElement, useId, useState, type ReactElement } from 'react'
import { cn } from '../../utils/cn'

export type TooltipPlacement = 'top' | 'bottom' | 'left' | 'right'

export interface TooltipProps {
  content: string
  placement?: TooltipPlacement
  children: ReactElement<Record<string, unknown>>
}

const PLACEMENT_CLASSES: Record<TooltipPlacement, string> = {
  top: 'bottom-full left-1/2 -translate-x-1/2 mb-1.5',
  bottom: 'top-full left-1/2 -translate-x-1/2 mt-1.5',
  left: 'right-full top-1/2 -translate-y-1/2 mr-1.5',
  right: 'left-full top-1/2 -translate-y-1/2 ml-1.5',
}

export function Tooltip({ content, placement = 'top', children }: TooltipProps) {
  const [visible, setVisible] = useState(false)
  const tooltipId = useId()

  const trigger = isValidElement(children)
    ? cloneElement(children, {
        'aria-describedby': visible ? tooltipId : undefined,
        onMouseEnter: (...args: unknown[]) => {
          setVisible(true)
          const orig = children.props.onMouseEnter as ((...a: unknown[]) => void) | undefined
          orig?.(...args)
        },
        onMouseLeave: (...args: unknown[]) => {
          setVisible(false)
          const orig = children.props.onMouseLeave as ((...a: unknown[]) => void) | undefined
          orig?.(...args)
        },
        onFocus: (...args: unknown[]) => {
          setVisible(true)
          const orig = children.props.onFocus as ((...a: unknown[]) => void) | undefined
          orig?.(...args)
        },
        onBlur: (...args: unknown[]) => {
          setVisible(false)
          const orig = children.props.onBlur as ((...a: unknown[]) => void) | undefined
          orig?.(...args)
        },
        onKeyDown: (...args: unknown[]) => {
          const event = args[0] as KeyboardEvent | undefined
          if (event?.key === 'Escape') {
            setVisible(false)
          }
          const orig = children.props.onKeyDown as ((...a: unknown[]) => void) | undefined
          orig?.(...args)
        },
      })
    : children

  return (
    <span className="relative inline-flex">
      {trigger}
      {visible && (
        <span
          id={tooltipId}
          role="tooltip"
          className={cn(
            'pointer-events-none absolute z-50 whitespace-nowrap rounded-[var(--radius-sm)]',
            'border border-hairline bg-ink-primary px-2.5 py-1 text-xs font-medium text-surface shadow-[var(--shadow-sm)]',
            PLACEMENT_CLASSES[placement],
          )}
        >
          {content}
        </span>
      )}
    </span>
  )
}
