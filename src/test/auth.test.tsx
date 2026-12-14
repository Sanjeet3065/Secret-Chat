import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import { AppRoutes } from '../app/routes'
import { ToastViewport } from '../components/ui'
import { normalizePhoneToE164, validateDisplayName } from '../modules/auth/utils/validation'
import { createMockSession, createMockSupabaseAuth, createMockUser } from './mockAuthClient'

function renderWithAuth(
  initialEntries: string[],
  authController = createMockSupabaseAuth(null),
  isConfigured = true,
) {
  return {
    ...render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={isConfigured ? authController.client : null}
            initialConfigStatus={
              isConfigured
                ? { isConfigured: true, errorMessage: null }
                : {
                    isConfigured: false,
                    errorMessage:
                      'Authentication service configuration is pending. Add VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY to connect.',
                  }
            }
          >
            <MemoryRouter initialEntries={initialEntries}>
              <AppRoutes />
            </MemoryRouter>
            <ToastViewport />
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    ),
    authController,
  }
}

describe('Phone Validation & Privacy Helpers', () => {
  it('validates and normalizes E.164 phone numbers cleanly', () => {
    expect(normalizePhoneToE164('+1 (415) 555-2671')).toEqual({
      valid: true,
      normalized: '+14155552671',
    })
    expect(normalizePhoneToE164('4155552671').valid).toBe(false)
    expect(normalizePhoneToE164('+0123456').valid).toBe(false)
    expect(normalizePhoneToE164('').valid).toBe(false)
  })

  it('rejects empty, oversized, or @handle display names', () => {
    expect(validateDisplayName('').valid).toBe(false)
    expect(validateDisplayName('a'.repeat(65)).valid).toBe(false)
    expect(validateDisplayName('@myhandle').valid).toBe(false)
    expect(validateDisplayName('  Priya Nair  ')).toEqual({
      valid: true,
      normalized: 'Priya Nair',
    })
  })
})

describe('Registration Flow', () => {
  it('validates phone, password mismatch, terms, and completes registration through OTP', async () => {
    const { authController } = renderWithAuth(['/auth/sign-up'])

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Create your account' })).toBeInTheDocument()
    })

    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Priya Nair' } })
    fireEvent.change(screen.getByLabelText('Phone number'), { target: { value: 'invalid' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'Pass1234' } })
    fireEvent.change(screen.getByLabelText('Confirm password'), { target: { value: 'Pass9999' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send verification code' }))

    expect(
      screen.getByText('Include country code starting with + (e.g. +14155552671).'),
    ).toBeInTheDocument()
    expect(screen.getByText('Passwords do not match.')).toBeInTheDocument()
    expect(
      screen.getByText('Please accept the terms and privacy notice to continue.'),
    ).toBeInTheDocument()

    // Fix validation and submit valid registration
    fireEvent.change(screen.getByLabelText('Phone number'), {
      target: { value: '+1 (415) 555-2671' },
    })
    fireEvent.change(screen.getByLabelText('Confirm password'), { target: { value: 'Pass1234' } })
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: 'Send verification code' }))

    await waitFor(() => {
      expect(authController.client.signUp).toHaveBeenCalledWith({
        phone: '+14155552671',
        password: 'Pass1234',
        options: {
          channel: 'sms',
          data: expect.objectContaining({ display_name: 'Priya Nair' }),
        },
      })
    })

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Verify your phone number' })).toBeInTheDocument()
    })

    // Test incorrect OTP handling
    vi.mocked(authController.client.verifyOtp).mockResolvedValueOnce({
      data: { user: null, session: null },
      error: { message: 'Token has expired or is invalid', code: 'otp_expired' },
    })
    const firstDigit = screen.getByLabelText('Digit 1 of 6')
    fireEvent.paste(firstDigit, { clipboardData: { getData: () => '000000' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify/i }))

    await waitFor(() => {
      expect(
        screen.getByText('This verification code is invalid, reused, or expired. Request a new code.'),
      ).toBeInTheDocument()
    })

    // Verify valid OTP completes registration into /chats
    vi.mocked(authController.client.verifyOtp).mockResolvedValueOnce({
      data: {
        user: createMockUser({ phone: '+14155552671', user_metadata: { display_name: 'Priya Nair' } }),
        session: createMockSession({ phone: '+14155552671', user_metadata: { display_name: 'Priya Nair' } }),
      },
      error: null,
    })
    fireEvent.paste(firstDigit, { clipboardData: { getData: () => '123456' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify/i }))

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Chats' })).toBeInTheDocument()
    })
  })
})

describe('Password Login Flow', () => {
  it('validates empty fields, prevents duplicate submits, handles failures, and signs in', async () => {
    const { authController } = renderWithAuth(['/auth/sign-in'])

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in to your account' })).toBeInTheDocument()
    })

    // Empty submit
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(screen.getByText('Phone number is required.')).toBeInTheDocument()
    expect(screen.getByText('Password is required.')).toBeInTheDocument()

    // Invalid credentials error
    vi.mocked(authController.client.signInWithPassword).mockResolvedValueOnce({
      data: { user: null, session: null },
      error: { message: 'Invalid login credentials', code: 'invalid_credentials' },
    })

    fireEvent.change(screen.getByLabelText('Phone number'), { target: { value: '+14155552671' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'Wrong1234' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    await waitFor(() => {
      expect(screen.getByText('Invalid phone number or password.')).toBeInTheDocument()
    })

    // Loading & duplicate submission prevention
    let resolveLogin!: (val: {
      data: { user: ReturnType<typeof createMockUser>; session: ReturnType<typeof createMockSession> }
      error: null
    }) => void
    vi.mocked(authController.client.signInWithPassword).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveLogin = resolve
        }),
    )

    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'Valid1234' } })
    const submitBtn = screen.getByRole('button', { name: 'Sign in' })
    fireEvent.click(submitBtn)
    fireEvent.click(submitBtn)

    await waitFor(() => {
      expect(submitBtn).toBeDisabled()
    })
    expect(authController.client.signInWithPassword).toHaveBeenCalledTimes(2)

    await act(async () => {
      resolveLogin({
        data: { user: createMockUser(), session: createMockSession() },
        error: null,
      })
    })

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Chats' })).toBeInTheDocument()
    })
  })
})

describe('OTP Login & Resend Cooldown', () => {
  it('requests OTP with shouldCreateUser=false, enforces resend cooldown, and verifies', async () => {
    const { authController } = renderWithAuth(['/auth/otp-login'])

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in with SMS code' })).toBeInTheDocument()
    })

    fireEvent.change(screen.getByLabelText('Registered phone number'), {
      target: { value: '+14155552671' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send login code' }))

    await waitFor(() => {
      expect(authController.client.signInWithOtp).toHaveBeenCalledWith({
        phone: '+14155552671',
        options: { channel: 'sms', shouldCreateUser: false },
      })
    })

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Enter login code' })).toBeInTheDocument()
    })

    // Resend button is disabled during 60s cooldown
    const resendBtn = screen.getByRole('button', { name: /Resend in \d+s/i })
    expect(resendBtn).toBeDisabled()

    fireEvent.paste(screen.getByLabelText('Digit 1 of 6'), {
      clipboardData: { getData: () => '654321' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Verify/i }))

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Chats' })).toBeInTheDocument()
    })
  })
})

describe('Password Recovery Flow', () => {
  it('requires verified recovery OTP before accessing password reset and completing recovery', async () => {
    // Direct visit to reset-password without recovery OTP redirects to forgot-password
    const { authController } = renderWithAuth(['/auth/reset-password'])

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Recover your password' })).toBeInTheDocument()
    })

    fireEvent.change(screen.getByLabelText('Registered phone number'), {
      target: { value: '+14155552671' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send recovery code' }))

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Verify recovery code' })).toBeInTheDocument()
    })

    fireEvent.paste(screen.getByLabelText('Digit 1 of 6'), {
      clipboardData: { getData: () => '112233' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Verify/i }))

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Set a new password' })).toBeInTheDocument()
    })

    fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'NewPass99' } })
    fireEvent.change(screen.getByLabelText('Confirm new password'), {
      target: { value: 'NewPass99' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Update password' }))

    await waitFor(() => {
      expect(authController.client.updateUser).toHaveBeenCalledWith({ password: 'NewPass99' })
    })

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Chats' })).toBeInTheDocument()
    })
  })
})

describe('Session Lifecycle, Profile Updates & Privacy Guarantees', () => {
  it('redirects unauthenticated users from protected routes and authenticated users away from login', async () => {
    renderWithAuth(['/chats'], createMockSupabaseAuth(null))
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in to your account' })).toBeInTheDocument()
    })

    renderWithAuth(['/auth/sign-in'], createMockSupabaseAuth(createMockSession()))
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Chats' })).toBeInTheDocument()
    })
  })

  it('handles unexpected session expiration via auth state change', async () => {
    const { authController } = renderWithAuth(['/chats'], createMockSupabaseAuth(createMockSession()))
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Chats' })).toBeInTheDocument()
    })

    act(() => {
      authController.emitAuthChange('SIGNED_OUT', null)
    })

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in to your account' })).toBeInTheDocument()
    })
    expect(
      screen.getByText('Your session expired or was signed out. Please sign in again.'),
    ).toBeInTheDocument()
  })

  it('supports profile viewing, validation, update, failure handling, self-only phone reveal, and logout without logging secrets', async () => {
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {})
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {})

    const controller = createMockSupabaseAuth(createMockSession())
    renderWithAuth(['/profile'], controller)

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'User Profile' })).toBeInTheDocument()
    })

    // Never exposes internal Supabase user ID or full phone on UserProfilePage
    expect(document.body.textContent).not.toContain('00000000-0000-4000-8000-000000000042')
    expect(document.body.textContent).not.toContain('+14155552671')

    // Validation & failure preserves user input
    const nameInput = screen.getByLabelText('Display name')
    fireEvent.change(nameInput, { target: { value: '@invalidhandle' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))
    expect(screen.getByText('Display names do not use @handles.')).toBeInTheDocument()

    vi.mocked(controller.client.updateUser).mockResolvedValueOnce({
      data: { user: null },
      error: { message: 'Profile update rejected' },
    })
    fireEvent.change(nameInput, { target: { value: 'Meera Patel' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))

    await waitFor(() => {
      expect(
        screen.getByText(
          'Unable to update your display name right now. Your previous profile data is unchanged.',
        ),
      ).toBeInTheDocument()
    })
    expect(nameInput).toHaveValue('Meera Patel')

    // Successful profile save
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))
    await waitFor(() => {
      expect(screen.getByText('Profile updated')).toBeInTheDocument()
    })

    // Navigate to Account Settings and inspect masked self-only phone + logout
    fireEvent.click(screen.getAllByRole('button', { name: 'Account settings' })[0]!)
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Account Settings' })).toBeInTheDocument()
    })

    expect(screen.getByText('+1 •••••• 2671')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('+14155552671')

    fireEvent.click(screen.getByRole('button', { name: 'Reveal number' }))
    expect(screen.getByText('+14155552671')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Sign out this device' }))
    await waitFor(() => {
      expect(controller.client.signOut).toHaveBeenCalledWith({ scope: 'local' })
    })
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in to your account' })).toBeInTheDocument()
    })

    // Confirm no tokens, OTPs, or phone numbers logged
    const allLoggedText = [...logSpy.mock.calls, ...errorSpy.mock.calls, ...warnSpy.mock.calls]
      .flat()
      .join(' ')
    expect(allLoggedText).not.toContain('mock-jwt-access-token')
    expect(allLoggedText).not.toContain('+14155552671')

    logSpy.mockRestore()
    errorSpy.mockRestore()
    warnSpy.mockRestore()
  })

  it('handles missing Supabase environment configuration gracefully', async () => {
    renderWithAuth(['/auth/sign-in'], createMockSupabaseAuth(null), false)
    await waitFor(() => {
      expect(
        screen.getByText(/Authentication service configuration is pending/i),
      ).toBeInTheDocument()
    })
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeDisabled()
  })
})
