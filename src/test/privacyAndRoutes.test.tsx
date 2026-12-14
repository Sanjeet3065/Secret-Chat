import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import { AppRoutes } from '../app/routes'
import { GroupRosterDrawer } from '../modules/groups/GroupRosterDrawer'
import { createMockSession, createMockSupabaseAuth } from './mockAuthClient'

function renderAuthenticatedRoute(initialEntry: string) {
  const { client } = createMockSupabaseAuth(createMockSession())
  return render(
    <ThemeProvider>
      <ToastProvider>
        <AuthProvider
          authClient={client}
          initialConfigStatus={{ isConfigured: true, errorMessage: null }}
        >
          <MemoryRouter initialEntries={[initialEntry]}>
            <AppRoutes />
          </MemoryRouter>
        </AuthProvider>
      </ToastProvider>
    </ThemeProvider>,
  )
}

describe('Privacy-First UI Invariants & Routing', () => {
  it('enforces ordinary group member list privacy (display names only, sorted alphabetically)', () => {
    render(
      <GroupRosterDrawer
        isOpen
        onClose={() => {}}
        groupName="Design Review"
        members={[
          { displayName: 'Priya Nair' },
          { displayName: 'Aarav Sharma' },
          { displayName: 'Meera Patel' },
        ]}
      />,
    )

    const listItems = screen.getAllByRole('listitem')
    expect(listItems.map((el) => el.textContent)).toEqual([
      'Aarav Sharma',
      'Meera Patel',
      'Priya Nair',
    ])
    const list = screen.getByRole('list', { name: 'Group member display names' })
    expect(list.querySelectorAll('img')).toHaveLength(0)
    expect(list.textContent).not.toMatch(/admin|owner|@|\+\d{6,}/i)
  })

  it('keeps Calls view strictly audio-only with zero video controls or phase leaks', async () => {
    renderAuthenticatedRoute('/calls')
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Audio Calls' })).toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: /video|camera|screen share/i })).toBeNull()
    expect(document.body.textContent).not.toMatch(/phase\s*0\d/i)
  })

  it('renders NotFoundPage on unknown routes without leaking phase labels', async () => {
    renderAuthenticatedRoute('/nonexistent-route')
    await waitFor(() => {
      expect(screen.getByText('Destination not found')).toBeInTheDocument()
    })
    expect(document.body.textContent).not.toMatch(/phase\s*0\d/i)
  })

  it.each([
    '/chats',
    '/contacts',
    '/groups',
    '/notifications',
    '/privacy',
    '/settings',
    '/profile',
    '/account',
  ])(
    'renders authenticated route %s cleanly with neutral brand title and zero phase text',
    async (route) => {
      renderAuthenticatedRoute(route)
      await waitFor(() => {
        expect(screen.getByRole('main')).toBeInTheDocument()
      })
      expect(document.body.textContent).not.toMatch(/phase\s*0\d/i)
      expect(document.body.textContent).not.toMatch(/vespera/i)
    },
  )
})
