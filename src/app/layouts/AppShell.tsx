import { useState, type ReactNode } from 'react'
import {
  Bell,
  KeyRound,
  Menu,
  MessageSquare,
  Moon,
  Phone,
  Settings,
  Shield,
  Sun,
  User,
  Users,
  UsersRound,
} from 'lucide-react'
import { Link, useLocation } from 'react-router'
import { Avatar, Drawer, IconButton, NavItem, Tooltip } from '../../components/ui'
import { SkipLink } from '../../components/feedback/SkipLink'
import { CallOverlay } from '../../modules/calls/CallOverlay'
import { useAuth, useTheme } from '../../hooks/useAppContexts'

interface NavEntry {
  to: string
  label: string
  icon: ReactNode
}

const PRIMARY_NAV: NavEntry[] = [
  { to: '/chats', label: 'Chats', icon: <MessageSquare className="h-5 w-5" /> },
  { to: '/contacts', label: 'Contacts', icon: <Users className="h-5 w-5" /> },
  { to: '/groups', label: 'Groups', icon: <UsersRound className="h-5 w-5" /> },
  { to: '/calls', label: 'Calls', icon: <Phone className="h-5 w-5" /> },
]

const SECONDARY_NAV: NavEntry[] = [
  { to: '/notifications', label: 'Alerts', icon: <Bell className="h-5 w-5" /> },
  { to: '/privacy', label: 'Privacy', icon: <Shield className="h-5 w-5" /> },
  { to: '/settings', label: 'Settings', icon: <Settings className="h-5 w-5" /> },
  { to: '/profile', label: 'Profile', icon: <User className="h-5 w-5" /> },
  { to: '/account', label: 'Account', icon: <KeyRound className="h-5 w-5" /> },
]

const ALL_NAV: NavEntry[] = [...PRIMARY_NAV, ...SECONDARY_NAV]

function BrandMark() {
  return (
    <span
      aria-hidden="true"
      className="inline-flex h-9 w-9 items-center justify-center rounded-[var(--radius-md)] bg-accent text-accent-ink shrink-0"
    >
      <svg viewBox="0 0 24 24" className="h-5 w-5 fill-none stroke-current" strokeWidth={2}>
        <path d="M6.5 8.5A3.5 3.5 0 0 1 10 5h4a3.5 3.5 0 0 1 3.5 3.5v4A5.5 5.5 0 0 1 12 18a5.5 5.5 0 0 1-5.5-5.5v-4Z" />
        <circle cx="12" cy="11" r="1.75" className="fill-current stroke-none" />
      </svg>
    </span>
  )
}

export function AppShell({ children }: { children: ReactNode }) {
  const { resolvedTheme, setPreference } = useTheme()
  const { profile } = useAuth()
  const [navDrawerOpen, setNavDrawerOpen] = useState(false)
  const location = useLocation()

  const activeTitle =
    ALL_NAV.find((item) => location.pathname.startsWith(item.to))?.label ?? 'Workspace'

  const toggleTheme = () => {
    setPreference(resolvedTheme === 'dark' ? 'light' : 'dark')
  }

  return (
    <div className="flex h-dvh w-full flex-col lg:flex-row overflow-hidden bg-canvas text-ink-primary">
      <SkipLink />

      {/* Desktop Navigation Rail (>= 1024px) */}
      <aside
        aria-label="Primary navigation"
        className="hidden lg:flex w-[72px] shrink-0 flex-col items-center justify-between border-r border-hairline bg-surface py-3 px-1.5"
      >
        <div className="flex flex-col items-center gap-4 w-full">
          <Tooltip content="Privacy Messaging Platform" placement="right">
            <Link
              to="/chats"
              aria-label="Privacy Messaging Platform"
              className="py-1 rounded-[var(--radius-md)] inline-flex"
            >
              <BrandMark />
            </Link>
          </Tooltip>

          <nav aria-label="Workspace views" className="flex flex-col items-center gap-1 w-full">
            {ALL_NAV.slice(0, 7).map((item) => (
              <NavItem key={item.to} to={item.to} label={item.label} icon={item.icon} layout="rail" />
            ))}
          </nav>
        </div>

        <div className="flex flex-col items-center gap-2 pt-2 border-t border-hairline w-full">
          <Tooltip
            content={resolvedTheme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            placement="right"
          >
            <IconButton
              label={resolvedTheme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
              onClick={toggleTheme}
              icon={
                resolvedTheme === 'dark' ? (
                  <Sun className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <Moon className="h-4 w-4" aria-hidden="true" />
                )
              }
            />
          </Tooltip>

          <NavItem
            to="/profile"
            label="Profile"
            icon={<Avatar displayName={profile?.displayName ?? 'Member'} size="xs" />}
            layout="rail"
          />

          <NavItem
            to="/account"
            label="Account"
            icon={<KeyRound className="h-4 w-4" />}
            layout="rail"
          />
        </div>
      </aside>

      {/* Mobile & Tablet Top Bar (< 1024px) */}
      <header className="flex lg:hidden items-center justify-between border-b border-hairline bg-surface px-4 h-14 shrink-0">
        <div className="flex items-center gap-2.5 min-w-0">
          <IconButton
            label="Open navigation menu"
            onClick={() => setNavDrawerOpen(true)}
            icon={<Menu className="h-5 w-5" aria-hidden="true" />}
          />
          <BrandMark />
          <span className="text-sm font-semibold text-ink-primary truncate">{activeTitle}</span>
        </div>

        <IconButton
          label={resolvedTheme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
          onClick={toggleTheme}
          icon={
            resolvedTheme === 'dark' ? (
              <Sun className="h-4 w-4" aria-hidden="true" />
            ) : (
              <Moon className="h-4 w-4" aria-hidden="true" />
            )
          }
        />
      </header>

      {/* Primary Workspace Outlet */}
      <main id="main-workspace" tabIndex={-1} className="flex-1 min-w-0 min-h-0 overflow-hidden">
        {children}
      </main>

      {/* Mobile Bottom Navigation (< 768px) */}
      <nav
        aria-label="Mobile quick navigation"
        className="flex md:hidden items-center border-t border-hairline bg-surface px-1 shrink-0"
      >
        {PRIMARY_NAV.map((item) => (
          <NavItem key={item.to} to={item.to} label={item.label} icon={item.icon} layout="bottom" />
        ))}
        <button
          type="button"
          onClick={() => setNavDrawerOpen(true)}
          aria-label="More views and settings"
          className="flex-1 flex flex-col items-center justify-center gap-0.5 py-1.5 min-h-[44px] text-[11px] font-medium text-ink-secondary"
        >
          <Menu className="h-5 w-5" aria-hidden="true" />
          <span>More</span>
        </button>
      </nav>

      {/* Tablet / Mobile Navigation Drawer */}
      <Drawer
        isOpen={navDrawerOpen}
        onClose={() => setNavDrawerOpen(false)}
        side="left"
        title="Privacy Messaging Platform"
        subtitle="Workspace navigation"
      >
        <nav aria-label="Full navigation menu" className="space-y-1">
          {ALL_NAV.map((item) => (
            <NavItem
              key={item.to}
              to={item.to}
              label={item.label}
              icon={item.icon}
              layout="row"
              onClick={() => setNavDrawerOpen(false)}
            />
          ))}
        </nav>
      </Drawer>

      <CallOverlay />
    </div>
  )
}
