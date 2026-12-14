import { useState } from 'react'
import { Bell, BellOff, Shield } from 'lucide-react'
import { Badge, Button, EmptyState, Tabs } from '../../components/ui'
import { useToast } from '../../hooks/useAppContexts'
import type { NotificationPreferenceDraft, NotificationTab } from './types'

export default function NotificationsPage() {
  const { showToast } = useToast()
  const [activeTab, setActiveTab] = useState<NotificationTab>('all')
  const [prefs, setPrefs] = useState<NotificationPreferenceDraft>({
    hideContentPreview: true,
    suppressUnknownSenders: true,
    soundEnabled: true,
  })

  const togglePref = (key: keyof NotificationPreferenceDraft) => {
    setPrefs((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  return (
    <section aria-labelledby="notifications-heading" className="flex h-full flex-col bg-surface">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-hairline px-6 py-4">
        <div>
          <div className="flex items-center gap-2">
            <h1 id="notifications-heading" className="text-lg font-semibold text-ink-primary">
              Notifications
            </h1>
            <Badge variant="accent">Content-hidden default</Badge>
          </div>
          <p className="mt-0.5 text-sm text-ink-secondary">
            Alerts omit message bodies and phone numbers by default to protect lock-screen privacy.
          </p>
        </div>
      </header>

      <div className="border-b border-hairline px-6 py-3 bg-canvas/60">
        <Tabs
          label="Notification sections"
          activeId={activeTab}
          onChange={(id) => setActiveTab(id as NotificationTab)}
          items={[
            { id: 'all', label: 'Recent alerts', badge: 0 },
            { id: 'preferences', label: 'Alert preferences' },
          ]}
        />
      </div>

      <div className="flex-1 overflow-y-auto p-6">
        {activeTab === 'all' ? (
          <EmptyState
            icon={<Bell className="h-6 w-6" />}
            title="No notifications"
            description="When real-time alerts are enabled, incoming messages and audio calls appear here without exposing private message text or phone numbers."
            action={
              <Button variant="secondary" onClick={() => setActiveTab('preferences')}>
                Review alert preferences
              </Button>
            }
          />
        ) : (
          <div className="mx-auto max-w-xl space-y-4">
            <div className="rounded-[var(--radius-lg)] border border-hairline bg-canvas p-4 space-y-4">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="text-sm font-medium text-ink-primary">
                    Hide message content in alerts
                  </p>
                  <p className="text-xs text-ink-secondary mt-0.5">
                    Display generic alerts (&ldquo;New private message&rdquo;) instead of decrypted
                    body text.
                  </p>
                </div>
                <Button
                  variant={prefs.hideContentPreview ? 'primary' : 'secondary'}
                  size="sm"
                  aria-pressed={prefs.hideContentPreview}
                  onClick={() => togglePref('hideContentPreview')}
                >
                  {prefs.hideContentPreview ? 'Protected' : 'Off'}
                </Button>
              </div>

              <div className="border-t border-hairline pt-4 flex items-start justify-between gap-4">
                <div>
                  <p className="text-sm font-medium text-ink-primary">
                    Suppress alerts from blocked or unapproved senders
                  </p>
                  <p className="text-xs text-ink-secondary mt-0.5">
                    Prevent push alerts unless sender consent is approved.
                  </p>
                </div>
                <Button
                  variant={prefs.suppressUnknownSenders ? 'primary' : 'secondary'}
                  size="sm"
                  aria-pressed={prefs.suppressUnknownSenders}
                  onClick={() => togglePref('suppressUnknownSenders')}
                >
                  {prefs.suppressUnknownSenders ? 'Enabled' : 'Off'}
                </Button>
              </div>

              <div className="border-t border-hairline pt-4 flex items-start justify-between gap-4">
                <div>
                  <p className="text-sm font-medium text-ink-primary">Notification sound</p>
                  <p className="text-xs text-ink-secondary mt-0.5">
                    Audible tone for unmuted personal threads and incoming audio calls.
                  </p>
                </div>
                <Button
                  variant={prefs.soundEnabled ? 'primary' : 'secondary'}
                  size="sm"
                  aria-pressed={prefs.soundEnabled}
                  leftIcon={
                    prefs.soundEnabled ? (
                      <Bell className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : (
                      <BellOff className="h-3.5 w-3.5" aria-hidden="true" />
                    )
                  }
                  onClick={() => togglePref('soundEnabled')}
                >
                  {prefs.soundEnabled ? 'On' : 'Muted'}
                </Button>
              </div>
            </div>

            <div className="flex items-center justify-between gap-3 rounded-[var(--radius-md)] border border-hairline bg-subtle px-4 py-3 text-xs text-ink-secondary">
              <span className="inline-flex items-center gap-2">
                <Shield className="h-4 w-4 text-accent shrink-0" aria-hidden="true" />
                <span>Local UI draft only — server push sync connects in a future phase.</span>
              </span>
              <Button
                variant="secondary"
                size="sm"
                onClick={() =>
                  showToast({
                    title: 'Local alert preferences updated',
                    description: 'These UI defaults will synchronize once notifications connect.',
                    variant: 'success',
                  })
                }
              >
                Save draft
              </Button>
            </div>
          </div>
        )}
      </div>
    </section>
  )
}
