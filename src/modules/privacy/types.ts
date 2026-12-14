export type VisibilityScope = 'everyone' | 'contacts' | 'nobody'
export type GroupAddPermission = 'contacts' | 'invite_approval_only' | 'nobody'
export type NotificationContentVisibility = 'hidden' | 'sender_only'

export interface PrivacyDraftState {
  lastSeen: VisibilityScope
  allowSearchByName: boolean
  readReceipts: boolean
  groupAddPermission: GroupAddPermission
  notificationContentVisibility: NotificationContentVisibility
}
