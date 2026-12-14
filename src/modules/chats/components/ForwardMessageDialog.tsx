import { useState } from 'react'
import { Forward } from 'lucide-react'
import { Avatar, Button, Dialog, EmptyState } from '../../../components/ui'
import type { ActiveConversation } from '../types'

export interface ForwardMessageDialogProps {
  isOpen: boolean
  onClose: () => void
  onForwardToConversation: (targetConversationId: string) => Promise<void>
  availableConversations: ActiveConversation[]
  currentConversationId: string | null
  infoNote?: string
}

export function ForwardMessageDialog({
  isOpen,
  onClose,
  onForwardToConversation,
  availableConversations,
  currentConversationId,
  infoNote,
}: ForwardMessageDialogProps) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const candidates = availableConversations.filter((conv) => conv.id !== currentConversationId)

  const handleConfirm = async () => {
    if (!selectedId || submitting) return
    setSubmitting(true)
    try {
      await onForwardToConversation(selectedId)
      setSelectedId(null)
      onClose()
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      isOpen={isOpen}
      onClose={() => {
        if (!submitting) {
          setSelectedId(null)
          onClose()
        }
      }}
      title="Forward message"
      description={
        infoNote ??
        'Choose an authorized conversation. Original conversation metadata is omitted.'
      }
      size="md"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={submitting}>
            Cancel
          </Button>
          <Button
            variant="primary"
            disabled={!selectedId}
            loading={submitting}
            onClick={() => void handleConfirm()}
          >
            Forward
          </Button>
        </>
      }
    >
      {candidates.length === 0 ? (
        <EmptyState
          icon={<Forward className="h-5 w-5" />}
          title="No other authorized chats"
          description="You need at least one other authorized 1:1 conversation to forward this message."
        />
      ) : (
        <ul className="max-h-64 space-y-1.5 overflow-y-auto" aria-label="Target conversations">
          {candidates.map((conv) => {
            const selected = selectedId === conv.id
            return (
              <li key={conv.id}>
                <button
                  type="button"
                  onClick={() => setSelectedId(conv.id)}
                  aria-pressed={selected}
                  className={`flex w-full items-center gap-3 rounded-[var(--radius-md)] border px-3 py-2 text-left transition-colors ${
                    selected
                      ? 'border-accent bg-accent-subtle text-ink-primary'
                      : 'border-hairline bg-canvas text-ink-primary hover:bg-subtle'
                  }`}
                >
                  <Avatar displayName={conv.peer_display_name} size="sm" />
                  <span className="min-w-0 flex-1 truncate text-sm font-medium">
                    {conv.peer_display_name}
                  </span>
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </Dialog>
  )
}
