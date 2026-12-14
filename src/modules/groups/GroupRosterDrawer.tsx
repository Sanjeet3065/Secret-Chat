import { Drawer, EmptyState } from '../../components/ui'
import { Users } from 'lucide-react'

export interface GroupRosterMemberInput {
  display_name?: string
  displayName?: string
}

export interface GroupRosterDrawerProps {
  isOpen: boolean
  onClose: () => void
  groupName: string
  members: GroupRosterMemberInput[]
}

/**
 * Privacy-strict group member roster:
 * Displays ONLY member display names sorted alphabetically.
 * Intentionally omits phone numbers, avatars, roles, emails, handles, and internal IDs.
 */
export function GroupRosterDrawer({
  isOpen,
  onClose,
  groupName,
  members,
}: GroupRosterDrawerProps) {
  const sortedNames = members
    .map((m) => (m.display_name ?? m.displayName ?? '').trim())
    .filter((name) => name.length > 0)
    .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' }))

  return (
    <Drawer
      isOpen={isOpen}
      onClose={onClose}
      title={`Group members (${sortedNames.length})`}
      subtitle={groupName}
    >
      <div className="space-y-4">
        <p className="rounded-[var(--radius-md)] border border-hairline bg-subtle px-3 py-2 text-xs text-ink-secondary">
          For member privacy, ordinary group rosters display display names only — never phone
          numbers, profile photos, roles, or account identifiers.
        </p>

        {sortedNames.length === 0 ? (
          <EmptyState
            icon={<Users className="h-5 w-5" aria-hidden="true" />}
            title="No visible members"
            description="Active member display names appear here."
          />
        ) : (
          <ul aria-label="Group member display names" className="divide-y divide-hairline">
            {sortedNames.map((displayName, index) => (
              <li
                key={`${displayName}-${index}`}
                className="py-2.5 text-sm font-medium text-ink-primary"
              >
                {displayName}
              </li>
            ))}
          </ul>
        )}
      </div>
    </Drawer>
  )
}
