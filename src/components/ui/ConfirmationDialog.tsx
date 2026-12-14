import { useRef } from 'react'
import { Button } from './Button'
import { Dialog } from './Dialog'

export interface ConfirmationDialogProps {
  isOpen: boolean
  onClose: () => void
  onConfirm: () => void
  title: string
  description: string
  confirmLabel?: string
  cancelLabel?: string
  variant?: 'default' | 'danger'
  loading?: boolean
}

export function ConfirmationDialog({
  isOpen,
  onClose,
  onConfirm,
  title,
  description,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  variant = 'default',
  loading = false,
}: ConfirmationDialogProps) {
  const cancelBtnRef = useRef<HTMLButtonElement>(null)

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      title={title}
      description={description}
      size="sm"
      initialFocusRef={variant === 'danger' ? cancelBtnRef : undefined}
      footer={
        <>
          <Button ref={cancelBtnRef} variant="secondary" onClick={onClose} disabled={loading}>
            {cancelLabel}
          </Button>
          <Button
            variant={variant === 'danger' ? 'danger' : 'primary'}
            loading={loading}
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <p className="text-xs text-ink-secondary">
        {variant === 'danger'
          ? 'Please review this action before proceeding.'
          : 'You can change this preference again at any time.'}
      </p>
    </Dialog>
  )
}
