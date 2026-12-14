import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import { ToastViewport } from '../components/ui'
import { ApiClientError, createBackendApiClient } from '../lib/apiClient'
import UserProfilePage from '../modules/auth/pages/UserProfilePage'
import PrivacyPage from '../modules/privacy/PrivacyPage'
import { createMockSession, createMockSupabaseAuth } from './mockAuthClient'

describe('Centralized Backend API Client', () => {
  it('attaches Supabase Bearer token without persisting tokens and retries idempotent GET on 503', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response('Service unavailable', { status: 503 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            display_name: 'Aarav Sharma',
            account_status: 'active',
            created_at: '2026-12-10T10:00:00Z',
            updated_at: '2026-12-10T10:00:00Z',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )

    const client = createBackendApiClient({
      config: { baseUrl: 'http://127.0.0.1:8000', isConfigured: true, errorMessage: null },
      getAccessToken: async () => 'jwt-token-from-sdk',
      refreshAccessToken: async () => null,
      fetchImpl: fetchMock,
      retryDelayMs: 0,
    })

    const profile = await client.getProfile()
    expect(profile.display_name).toBe('Aarav Sharma')
    expect(fetchMock).toHaveBeenCalledTimes(2)
    const firstHeaders = fetchMock.mock.calls[0]?.[1]?.headers as Record<string, string>
    expect(firstHeaders.Authorization).toBe('Bearer jwt-token-from-sdk')
    expect(localStorage.getItem('access_token')).toBeNull()
  })

  it('does NOT retry non-idempotent PATCH mutations on 503 and reports service_unavailable', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(JSON.stringify({ error: { message: 'Overloaded' } }), { status: 503 }))

    const client = createBackendApiClient({
      config: { baseUrl: 'http://127.0.0.1:8000', isConfigured: true, errorMessage: null },
      getAccessToken: async () => 'jwt-token-from-sdk',
      fetchImpl: fetchMock,
      retryDelayMs: 0,
    })

    await expect(client.updateDisplayName('Updated Name')).rejects.toMatchObject({
      kind: 'service_unavailable',
      status: 503,
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('refreshes expired session once on 401 and invokes onUnauthorized when refresh fails', async () => {
    const onUnauthorized = vi.fn()
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(new Response(null, { status: 401 }))

    const client = createBackendApiClient({
      config: { baseUrl: 'http://127.0.0.1:8000', isConfigured: true, errorMessage: null },
      getAccessToken: async () => 'stale-token',
      refreshAccessToken: async () => 'refreshed-token',
      onUnauthorized,
      fetchImpl: fetchMock,
      retryDelayMs: 0,
    })

    await expect(client.getProfile()).rejects.toMatchObject({
      kind: 'unauthorized',
      status: 401,
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(onUnauthorized).toHaveBeenCalledTimes(1)
  })
})

describe('Frontend Profile & Privacy Backend Integration States', () => {
  it('loads and updates backend profile honestly when backend API URL is configured', async () => {
    const { backendApi } = await import('../lib/apiClient')
    const { client } = createMockSupabaseAuth(createMockSession())

    const cfgSpy = vi.spyOn(backendApi, 'isConfigured', 'get').mockReturnValue(true)
    const getSpy = vi.spyOn(backendApi, 'getProfile').mockResolvedValue({
      display_name: 'Synced Name',
      account_status: 'active',
      created_at: '2026-12-10T10:00:00Z',
      updated_at: '2026-12-10T10:00:00Z',
    })
    const patchSpy = vi.spyOn(backendApi, 'updateDisplayName').mockResolvedValue({
      display_name: 'Meera Patel',
      account_status: 'active',
      created_at: '2026-12-10T10:00:00Z',
      updated_at: '2026-12-10T10:05:00Z',
    })

    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <MemoryRouter>
              <UserProfilePage />
            </MemoryRouter>
            <ToastViewport />
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(screen.getByDisplayValue('Synced Name')).toBeInTheDocument()
    })
    expect(screen.getByText('Backend synced')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Meera Patel' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))

    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith('Meera Patel')
    })

    cfgSpy.mockRestore()
    getSpy.mockRestore()
    patchSpy.mockRestore()
  })

  it('displays an honest service-unavailable state on PrivacyPage when backend fails', async () => {
    const { backendApi } = await import('../lib/apiClient')
    const cfgSpy = vi.spyOn(backendApi, 'isConfigured', 'get').mockReturnValue(true)
    const privSpy = vi
      .spyOn(backendApi, 'getPrivacySettings')
      .mockRejectedValue(
        new ApiClientError('network_unavailable', 'Backend service is currently unreachable.'),
      )

    render(
      <ThemeProvider>
        <ToastProvider>
          <PrivacyPage />
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => {
      expect(screen.getByText('Privacy settings service unavailable')).toBeInTheDocument()
    })
    expect(screen.getByText(/Backend service is currently unreachable/i)).toBeInTheDocument()

    cfgSpy.mockRestore()
    privSpy.mockRestore()
  })
})
