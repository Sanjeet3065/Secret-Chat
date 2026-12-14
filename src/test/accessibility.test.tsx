import axe from 'axe-core'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import { AppRoutes } from '../app/routes'
import { createMockSession, createMockSupabaseAuth } from './mockAuthClient'

describe('Automated Accessibility (axe-core)', () => {
  it.each([
    ['/chats', 'Chats'],
    ['/contacts', 'Contacts & Discovery'],
    ['/groups', 'Groups'],
    ['/calls', 'Audio Calls'],
    ['/notifications', 'Notifications'],
    ['/privacy', 'Privacy & Safety Controls'],
    ['/settings', 'Settings & Appearance'],
    ['/profile', 'User Profile'],
    ['/account', 'Account Settings'],
  ])('has zero axe violations on protected route %s (%s)', async (route, heading) => {
    const { client } = createMockSupabaseAuth(createMockSession())
    const { container } = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <MemoryRouter initialEntries={[route]}>
              <AppRoutes />
            </MemoryRouter>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: heading })).toBeInTheDocument()
    })

    const results = await axe.run(container)
    expect(results.violations).toEqual([])
  })

  it.each([
    ['/auth/sign-in', 'Sign in to your account'],
    ['/auth/sign-up', 'Create your account'],
    ['/auth/otp-login', 'Sign in with SMS code'],
    ['/auth/forgot-password', 'Recover your password'],
  ])('has zero axe violations on auth route %s (%s)', async (route, heading) => {
    const { client } = createMockSupabaseAuth(null)
    const { container } = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <MemoryRouter initialEntries={[route]}>
              <AppRoutes />
            </MemoryRouter>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: heading })).toBeInTheDocument()
    })

    const results = await axe.run(container)
    expect(results.violations).toEqual([])
  })
})
