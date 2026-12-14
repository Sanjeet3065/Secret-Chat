export type NotificationTab = 'all' | 'preferences'

export interface NotificationPreferenceDraft {
  hideContentPreview: boolean
  suppressUnknownSenders: boolean
  soundEnabled: boolean
}
