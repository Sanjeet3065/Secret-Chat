import { useState } from 'react'
import {
  AlertCircle,
  Check,
  CheckCheck,
  Clock,
  CornerUpLeft,
  Forward,
  Lock,
  MoreVertical,
  Pencil,
  RotateCcw,
  SmilePlus,
  Trash2,
} from 'lucide-react'
import { Button, DropdownMenu, IconButton } from '../../../components/ui'
import { cn } from '../../../utils/cn'
import { MessageAttachments } from '../../media/components/MessageAttachments'
import { formatMessageTimestamp, SUPPORTED_REACTION_EMOJIS, type ChatMessageItem } from '../types'

export interface MessageBubbleProps {
  message: ChatMessageItem
  onReply: (message: ChatMessageItem) => void
  onEdit: (message: ChatMessageItem) => void
  onDelete: (message: ChatMessageItem, scope: 'me' | 'everyone') => void
  onForward?: (message: ChatMessageItem) => void
  onReact: (message: ChatMessageItem, emoji: string | null) => void
  onRetryFailed?: (message: ChatMessageItem) => void
  onDiscardFailed?: (clientMessageId: string) => void
  showSenderName?: boolean
  canDeleteEveryone?: boolean
}

const DELIVERY_STATUS_META = {
  sending: { label: 'Sending', colorClass: 'text-ink-muted', Icon: Clock },
  failed: { label: 'Failed to send', colorClass: 'text-danger', Icon: AlertCircle },
  sent: { label: 'Sent', colorClass: 'text-ink-muted', Icon: Check },
  delivered: { label: 'Delivered', colorClass: 'text-ink-muted', Icon: CheckCheck },
  read: { label: 'Read', colorClass: 'text-accent', Icon: CheckCheck },
} as const

function DeliveryStatusIndicator({ message }: { message: ChatMessageItem }) {
  if (!message.is_from_self || message.is_deleted) return null
  const { label, colorClass, Icon } = DELIVERY_STATUS_META[message.status]
  return (
    <span
      role="img"
      className={cn('inline-flex items-center', colorClass)}
      aria-label={label}
      title={label}
    >
      <Icon className="h-3.5 w-3.5 motion-reduce:animate-none" aria-hidden="true" />
    </span>
  )
}

export function MessageBubble({
  message,
  onReply,
  onEdit,
  onDelete,
  onForward,
  onReact,
  onRetryFailed,
  onDiscardFailed,
  showSenderName = false,
  canDeleteEveryone = false,
}: MessageBubbleProps) {
  const [reactionBarOpen, setReactionBarOpen] = useState(false)

  const canMutateActive = !message.is_deleted && message.status !== 'sending' && message.status !== 'failed'

  const menuItems = [
    ...(canMutateActive
      ? [
          {
            id: 'reply',
            label: 'Reply',
            onSelect: () => onReply(message),
          },
          {
            id: 'react',
            label: 'React with emoji',
            onSelect: () => setReactionBarOpen((prev) => !prev),
          },
          ...(onForward
            ? [
                {
                  id: 'forward',
                  label: 'Forward message',
                  onSelect: () => onForward(message),
                },
              ]
            : []),
        ]
      : []),
    ...(canMutateActive && message.is_from_self && Boolean(message.content.trim())
      ? [
          {
            id: 'edit',
            label: 'Edit message',
            onSelect: () => onEdit(message),
          },
        ]
      : []),
    ...(message.status !== 'sending' && message.status !== 'failed'
      ? [
          {
            id: 'delete-me',
            label: 'Delete for me',
            dividerBefore: true,
            variant: 'danger' as const,
            onSelect: () => onDelete(message, 'me'),
          },
        ]
      : []),
    ...(canMutateActive && (message.is_from_self || canDeleteEveryone)
      ? [
          {
            id: 'delete-everyone',
            label: 'Delete for everyone',
            variant: 'danger' as const,
            onSelect: () => onDelete(message, 'everyone'),
          },
        ]
      : []),
  ]

  return (
    <article
      aria-label={`Message from ${message.is_from_self ? 'you' : message.sender_display_name}`}
      className={cn(
        'group flex flex-col max-w-[85%] sm:max-w-[75%] lg:max-w-[68%]',
        message.is_from_self ? 'ml-auto items-end' : 'mr-auto items-start',
      )}
    >
      <div
        className={cn(
          'relative rounded-[var(--radius-lg)] border px-3.5 py-2.5 text-sm leading-relaxed transition-colors',
          message.is_deleted
            ? 'border-hairline bg-subtle text-ink-muted italic'
            : message.is_from_self
              ? 'border-accent/25 bg-accent-subtle text-ink-primary'
              : 'border-hairline bg-surface text-ink-primary',
          message.status === 'failed' && 'border-danger/40',
        )}
      >
        {showSenderName && !message.is_from_self && !message.is_deleted && (
          <p className="mb-1 text-xs font-semibold text-accent">{message.sender_display_name}</p>
        )}

        {!message.is_deleted && message.is_forwarded && (
          <div className="mb-1 flex items-center gap-1 text-[11px] font-medium text-ink-muted">
            <Forward className="h-3 w-3" aria-hidden="true" />
            <span>Forwarded</span>
          </div>
        )}

        {!message.is_deleted && message.reply_to && (
          <div className="mb-2 rounded-[var(--radius-sm)] border-l-2 border-accent bg-canvas px-2.5 py-1.5 text-xs">
            <p className="font-medium text-ink-primary">{message.reply_to.sender_display_name}</p>
            <p className="truncate text-ink-secondary">
              {message.reply_to.is_deleted ? 'Original message removed' : message.reply_to.excerpt}
            </p>
          </div>
        )}

        <div className="flex items-start gap-2">
          <div className="min-w-0 flex-1">
            {message.is_deleted ? (
              <p className="text-xs text-ink-muted">Message removed</p>
            ) : (
              <>
                {message.decryptError ? (
                  <p className="inline-flex items-center gap-1.5 rounded-[var(--radius-sm)] border border-hairline bg-subtle/70 px-2.5 py-1.5 text-xs text-ink-muted">
                    <Lock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    <span>{message.decryptError}</span>
                  </p>
                ) : message.content ? (
                  <p className="whitespace-pre-wrap break-words">{message.content}</p>
                ) : null}
                {(message.attachments?.length ?? 0) > 0 && !message.decryptError && (
                  <MessageAttachments
                    attachments={message.attachments ?? []}
                    isFromSelf={message.is_from_self}
                    encryptedMetaById={message.decryptedAttachmentsMeta}
                  />
                )}
              </>
            )}
          </div>

          {menuItems.length > 0 && (
            <div className="shrink-0 flex items-center gap-0.5 opacity-90 sm:opacity-75 sm:group-hover:opacity-100 sm:focus-within:opacity-100">
              {canMutateActive && (
                <IconButton
                  label="React to message"
                  size="sm"
                  onClick={() => setReactionBarOpen((prev) => !prev)}
                  icon={<SmilePlus className="h-3.5 w-3.5" aria-hidden="true" />}
                />
              )}
              <DropdownMenu
                label="Message actions"
                align={message.is_from_self ? 'right' : 'left'}
                trigger={(triggerProps) => (
                  <IconButton
                    label="Message options"
                    size="sm"
                    icon={<MoreVertical className="h-3.5 w-3.5" aria-hidden="true" />}
                    {...triggerProps}
                  />
                )}
                items={menuItems}
              />
            </div>
          )}
        </div>

        <div className="mt-1.5 flex items-center justify-end gap-1.5 text-[11px] text-ink-muted tabular-nums">
          {message.is_encrypted && !message.is_deleted && (
            <Lock className="h-2.5 w-2.5" aria-label="End-to-end encrypted" />
          )}
          {message.is_edited && !message.is_deleted && (
            <span className="inline-flex items-center gap-0.5">
              <Pencil className="h-2.5 w-2.5" aria-hidden="true" />
              <span>edited</span>
            </span>
          )}
          <time dateTime={message.created_at}>{formatMessageTimestamp(message.created_at)}</time>
          <DeliveryStatusIndicator message={message} />
        </div>
      </div>

      {reactionBarOpen && canMutateActive && (
        <div
          role="toolbar"
          aria-label="Choose emoji reaction"
          className="mt-1 flex flex-wrap items-center gap-1 rounded-[var(--radius-md)] border border-hairline bg-surface p-1 shadow-[var(--shadow-sm)]"
        >
          {SUPPORTED_REACTION_EMOJIS.map((emoji) => (
            <button
              key={emoji}
              type="button"
              onClick={() => {
                setReactionBarOpen(false)
                onReact(message, emoji)
              }}
              aria-label={`React with ${emoji}`}
              className="rounded-[var(--radius-xs)] px-1.5 py-0.5 text-sm hover:bg-subtle focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus-ring"
            >
              {emoji}
            </button>
          ))}
        </div>
      )}

      {!message.is_deleted && message.reactions.length > 0 && (
        <div className="mt-1 flex flex-wrap gap-1" aria-label="Message reactions">
          {message.reactions.map((rx) => (
            <button
              key={rx.emoji}
              type="button"
              onClick={() => onReact(message, rx.emoji)}
              aria-pressed={rx.reacted_by_me}
              aria-label={`${rx.emoji} reaction count ${rx.count}${rx.reacted_by_me ? ' (selected)' : ''}`}
              className={cn(
                'inline-flex items-center gap-1 rounded-[var(--radius-full)] border px-2 py-0.5 text-xs tabular-nums transition-colors',
                rx.reacted_by_me
                  ? 'border-accent bg-accent-subtle text-ink-primary font-medium'
                  : 'border-hairline bg-surface text-ink-secondary hover:bg-subtle',
              )}
            >
              <span>{rx.emoji}</span>
              <span>{rx.count}</span>
            </button>
          ))}
        </div>
      )}

      {message.status === 'failed' && (
        <div className="mt-1 flex items-center gap-2 text-xs text-danger">
          <span>{message.errorMessage ?? 'Not sent'}</span>
          {onRetryFailed && (
            <Button
              size="sm"
              variant="secondary"
              onClick={() => onRetryFailed(message)}
              className="h-6 px-2 text-xs"
            >
              <RotateCcw className="h-3 w-3 mr-1" aria-hidden="true" />
              Retry
            </Button>
          )}
          {onDiscardFailed && (
            <button
              type="button"
              onClick={() => onDiscardFailed(message.client_message_id)}
              aria-label="Discard failed message"
              className="inline-flex items-center gap-1 rounded-[var(--radius-sm)] px-1.5 py-0.5 text-xs text-ink-muted hover:text-ink-primary"
            >
              <Trash2 className="h-3 w-3" aria-hidden="true" />
              <span>Discard</span>
            </button>
          )}
        </div>
      )}

      {!message.is_deleted && canMutateActive && (
        <div className="mt-0.5 hidden sm:group-hover:flex items-center gap-2 px-1 text-[11px] text-ink-muted">
          <button
            type="button"
            onClick={() => onReply(message)}
            className="inline-flex items-center gap-1 hover:text-ink-primary"
          >
            <CornerUpLeft className="h-3 w-3" aria-hidden="true" />
            <span>Reply</span>
          </button>
        </div>
      )}
    </article>
  )
}
