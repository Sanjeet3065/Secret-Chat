import { FileText, Lock } from 'lucide-react'
import { Drawer } from '../../components/ui'
import { ALLOWED_MEDIA_CATEGORIES } from './types'

export interface MediaFoundationDrawerProps {
  isOpen: boolean
  onClose: () => void
}

export function MediaFoundationDrawer({ isOpen, onClose }: MediaFoundationDrawerProps) {
  return (
    <Drawer
      isOpen={isOpen}
      onClose={onClose}
      title="Encrypted Media Foundation"
      subtitle="Private attachment handling specifications"
    >
      <div className="space-y-4">
        <div className="flex items-start gap-2.5 rounded-[var(--radius-md)] border border-hairline bg-canvas p-3 text-xs text-ink-secondary">
          <Lock className="h-4 w-4 text-accent shrink-0 mt-0.5" aria-hidden="true" />
          <p className="leading-relaxed">
            Private media uses direct signed storage transfers without public URLs and supports
            client-side attachment encryption.
          </p>
        </div>

        <ul className="space-y-2.5">
          {ALLOWED_MEDIA_CATEGORIES.map((item) => (
            <li
              key={item.category}
              className="rounded-[var(--radius-md)] border border-hairline bg-surface p-3"
            >
              <div className="flex items-center gap-2 text-sm font-medium text-ink-primary">
                <FileText className="h-4 w-4 text-accent shrink-0" aria-hidden="true" />
                <span>{item.label}</span>
              </div>
              <p className="mt-1 text-xs text-ink-secondary">{item.note}</p>
            </li>
          ))}
        </ul>
      </div>
    </Drawer>
  )
}
