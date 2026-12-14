import type { E2eeContextValue } from './e2eeContextDef'
import type {
  DecryptedMessageContent,
  E2eeAppPayloadV1,
  EncryptedAttachmentKeyMeta,
} from './types'

export interface HydratableEncryptedMessage {
  id: string
  client_message_id: string
  edited_at?: string | null
  is_from_self: boolean
  is_encrypted?: boolean
  is_deleted: boolean
  content: string
  decryptedAttachmentsMeta?: Record<string, EncryptedAttachmentKeyMeta>
  decryptError?: string | null
  reply_to?: {
    id: string
    seq_num: number
    sender_participant_id: string
    sender_display_name: string
    is_deleted: boolean
    excerpt: string
  } | null
}

/**
 * Hydrates decrypted plaintext and attachment metadata into React state ONLY
 * without mutating server ciphertexts in shared transport DTOs.
 */
export async function hydrateEncryptedMessages<T extends HydratableEncryptedMessage>(
  items: T[],
  existingList: T[],
  pendingPayloads: Map<string, E2eeAppPayloadV1>,
  e2ee: E2eeContextValue | undefined,
  decryptFn: (msg: T) => Promise<DecryptedMessageContent>,
): Promise<T[]> {
  if (!e2ee) return items
  const out: T[] = []
  for (const msg of items) {
    if (msg.is_encrypted && !msg.is_deleted) {
      const pending = pendingPayloads.get(msg.client_message_id)
      if (pending && msg.is_from_self) {
        await e2ee.cacheSentPlaintext(msg.id, msg.edited_at, pending).catch(() => undefined)
        const attachmentsMeta: Record<string, EncryptedAttachmentKeyMeta> = {}
        for (const att of pending.attachments ?? []) {
          attachmentsMeta[att.id] = att
        }
        out.push({
          ...msg,
          content: pending.text,
          decryptedAttachmentsMeta: attachmentsMeta,
          decryptError: null,
        })
        continue
      }
      const existingLocal = existingList.find(
        (m) =>
          m.id === msg.id &&
          (m.edited_at ?? null) === (msg.edited_at ?? null) &&
          !m.decryptError &&
          (Boolean(m.content) || Boolean(m.decryptedAttachmentsMeta)),
      )
      if (existingLocal) {
        out.push({
          ...msg,
          content: existingLocal.content,
          decryptedAttachmentsMeta: existingLocal.decryptedAttachmentsMeta,
          decryptError: null,
        })
        continue
      }
      const dec = await decryptFn(msg)
      out.push({
        ...msg,
        content: dec.decryptError ? '' : dec.plaintext,
        decryptedAttachmentsMeta: dec.attachmentsMeta,
        decryptError: dec.decryptError ?? null,
      })
    } else {
      out.push(msg)
    }
  }
  return out
}

/**
 * Populates reply excerpts purely from in-memory decrypted thread items so
 * encrypted reply quotes never depend on server-stored plaintext excerpts.
 */
export function resolveReplyExcerptsLocally<T extends HydratableEncryptedMessage>(
  messages: T[],
  fallbackPreview: (msg: T) => string,
): T[] {
  if (messages.length === 0) return messages
  const byId = new Map(messages.map((m) => [m.id, m]))
  return messages.map((m) => {
    if (m.reply_to && !m.reply_to.is_deleted && !m.reply_to.excerpt) {
      const refMsg = byId.get(m.reply_to.id)
      if (refMsg) {
        return {
          ...m,
          reply_to: {
            ...m.reply_to,
            excerpt: refMsg.decryptError
              ? '[Encrypted message]'
              : (refMsg.content || fallbackPreview(refMsg)).slice(0, 120),
          },
        }
      }
    }
    return m
  })
}
