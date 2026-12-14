import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { Session, User } from '@supabase/supabase-js'
import { supabase, supabaseEnvStatus } from '../lib/supabase'
import type {
  AuthStatus,
  AuthUserProfile,
  PendingOtpFlow,
  SupabaseAuthLike,
} from '../modules/auth/types'
import { mapAuthErrorMessage } from '../modules/auth/utils/errors'
import { maskPhoneNumber } from '../modules/auth/utils/validation'
import { AuthContext, type AuthContextValue } from './authContextDef'

const OTP_RESEND_COOLDOWN_MS = 60_000

function extractProfile(user: User | null): AuthUserProfile | null {
  if (!user) return null
  const metadata = (user.user_metadata ?? {}) as Record<string, unknown>
  const rawDisplayName =
    typeof metadata.display_name === 'string' && metadata.display_name.trim()
      ? metadata.display_name.trim()
      : 'Member'

  const verifiedPhone = typeof user.phone === 'string' && user.phone.trim() ? user.phone.trim() : null

  return {
    displayName: rawDisplayName,
    maskedPhone: maskPhoneNumber(verifiedPhone),
    verifiedPhone,
    isPhoneVerified: Boolean(user.phone_confirmed_at),
    createdAt: user.created_at ?? null,
  }
}

export interface AuthProviderProps {
  children: ReactNode
  authClient?: SupabaseAuthLike | null
  initialConfigStatus?: { isConfigured: boolean; errorMessage: string | null }
}

export function AuthProvider({
  children,
  authClient,
  initialConfigStatus,
}: AuthProviderProps) {
  const client: SupabaseAuthLike | null =
    authClient !== undefined ? authClient : (supabase?.auth ?? null)
  const isConfigured = initialConfigStatus?.isConfigured ?? (client !== null && (authClient !== undefined || supabaseEnvStatus.isConfigured))
  const configError =
    initialConfigStatus?.errorMessage ??
    (isConfigured
      ? null
      : (supabaseEnvStatus.errorMessage ??
        'Authentication service configuration is pending. Add VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY to connect.'))

  const [status, setStatus] = useState<AuthStatus>(() =>
    isConfigured && client ? 'initializing' : 'config_missing',
  )
  const [session, setSession] = useState<Session | null>(null)
  const [pendingFlow, setPendingFlow] = useState<PendingOtpFlow | null>(null)
  const [authError, setAuthError] = useState<string | null>(null)
  const [isSigningOut, setIsSigningOut] = useState(false)

  const recoveryActiveRef = useRef(false)
  const hadActiveSessionRef = useRef(false)
  const manualSignOutRef = useRef(false)
  const lastAuthUserIdRef = useRef<string | null>(null)
  const pendingFlowRef = useRef<PendingOtpFlow | null>(null)

  useEffect(() => {
    pendingFlowRef.current = pendingFlow
  }, [pendingFlow])

  useEffect(() => {
    if (!isConfigured || !client) {
      return
    }

    let mounted = true

    const applySession = (nextSession: Session | null, eventName?: string) => {
      if (!mounted) return

      if (nextSession?.user) {
        const isConfirmed = Boolean(nextSession.user.phone_confirmed_at)
        if (!isConfirmed && !recoveryActiveRef.current) {
          // Do not allow an unconfirmed phone session into the protected workspace.
          setSession(null)
          setStatus('unauthenticated')
          return
        }
        if (lastAuthUserIdRef.current && lastAuthUserIdRef.current !== nextSession.user.id) {
          if (typeof globalThis.dispatchEvent === 'function' && typeof CustomEvent !== 'undefined') {
            globalThis.dispatchEvent(new CustomEvent('pmp:explicit-signout'))
          }
        }
        lastAuthUserIdRef.current = nextSession.user.id
        setSession(nextSession)
        hadActiveSessionRef.current = true
        setStatus(recoveryActiveRef.current ? 'recovery_pending' : 'authenticated')
        if (eventName === 'SIGNED_IN' || eventName === 'USER_UPDATED') {
          setAuthError(null)
        }
      } else {
        setSession(null)
        recoveryActiveRef.current = false
        lastAuthUserIdRef.current = null
        if (hadActiveSessionRef.current && eventName === 'SIGNED_OUT') {
          if (!manualSignOutRef.current) {
            setAuthError('Your session expired or was signed out. Please sign in again.')
          }
          if (typeof globalThis.dispatchEvent === 'function' && typeof CustomEvent !== 'undefined') {
            globalThis.dispatchEvent(new CustomEvent('pmp:explicit-signout'))
          }
        }
        hadActiveSessionRef.current = false
        manualSignOutRef.current = false
        setStatus('unauthenticated')
      }
    }

    client
      .getSession()
      .then(({ data, error }) => {
        if (!mounted) return
        if (error) {
          setSession(null)
          setStatus('unauthenticated')
          setAuthError(mapAuthErrorMessage(error, 'login'))
          return
        }
        applySession(data.session ?? null, 'INITIAL_SESSION')
      })
      .catch(() => {
        if (!mounted) return
        setSession(null)
        setStatus('unauthenticated')
        setAuthError('Unable to restore your authentication session.')
      })

    const {
      data: { subscription },
    } = client.onAuthStateChange((event, nextSession) => {
      applySession(nextSession, event)
    })

    return () => {
      mounted = false
      subscription.unsubscribe()
    }
  }, [client, isConfigured])

  const clearAuthError = useCallback(() => setAuthError(null), [])
  const clearPendingFlow = useCallback(() => {
    setPendingFlow(null)
    recoveryActiveRef.current = false
  }, [])

  const signUpWithPhone = useCallback<AuthContextValue['signUpWithPhone']>(
    async ({ phone, password, displayName, acceptedTerms }) => {
      if (!client || !isConfigured) {
        return { ok: false, error: configError ?? 'Authentication service is not configured.' }
      }
      if (!acceptedTerms) {
        return { ok: false, error: 'You must accept the terms and privacy notice to continue.' }
      }

      const { data, error } = await client.signUp({
        phone,
        password,
        options: {
          channel: 'sms',
          data: {
            display_name: displayName.trim(),
            terms_accepted_at: new Date().toISOString(),
          },
        },
      })

      if (error) {
        return { ok: false, error: mapAuthErrorMessage(error, 'signup') }
      }

      if (data.session?.user?.phone_confirmed_at) {
        setSession(data.session)
        hadActiveSessionRef.current = true
        setStatus('authenticated')
        return { ok: true, requiresOtp: false }
      }

      setPendingFlow({
        mode: 'signup',
        phone,
        resendAvailableAt: Date.now() + OTP_RESEND_COOLDOWN_MS,
      })
      return { ok: true, requiresOtp: true }
    },
    [client, isConfigured, configError],
  )

  const signInWithPassword = useCallback<AuthContextValue['signInWithPassword']>(
    async ({ phone, password }) => {
      if (!client || !isConfigured) {
        return { ok: false, error: configError ?? 'Authentication service is not configured.' }
      }
      setAuthError(null)
      recoveryActiveRef.current = false

      const { data, error } = await client.signInWithPassword({ phone, password })
      if (error) {
        return { ok: false, error: mapAuthErrorMessage(error, 'login') }
      }

      if (!data.session?.user?.phone_confirmed_at) {
        return {
          ok: false,
          error: 'Your phone number must be verified before signing in.',
        }
      }

      setSession(data.session)
      hadActiveSessionRef.current = true
      setPendingFlow(null)
      setStatus('authenticated')
      return { ok: true }
    },
    [client, isConfigured, configError],
  )

  const requestOtpLogin = useCallback<AuthContextValue['requestOtpLogin']>(
    async ({ phone }) => {
      if (!client || !isConfigured) {
        return { ok: false, error: configError ?? 'Authentication service is not configured.' }
      }
      setAuthError(null)
      recoveryActiveRef.current = false

      const { error } = await client.signInWithOtp({
        phone,
        options: {
          channel: 'sms',
          shouldCreateUser: false,
        },
      })

      if (error) {
        return { ok: false, error: mapAuthErrorMessage(error, 'otp_request') }
      }

      setPendingFlow({
        mode: 'otp_login',
        phone,
        resendAvailableAt: Date.now() + OTP_RESEND_COOLDOWN_MS,
      })
      return { ok: true, requiresOtp: true }
    },
    [client, isConfigured, configError],
  )

  const requestPasswordRecovery = useCallback<AuthContextValue['requestPasswordRecovery']>(
    async ({ phone }) => {
      if (!client || !isConfigured) {
        return { ok: false, error: configError ?? 'Authentication service is not configured.' }
      }
      setAuthError(null)

      const { error } = await client.signInWithOtp({
        phone,
        options: {
          channel: 'sms',
          shouldCreateUser: false,
        },
      })

      if (error) {
        return { ok: false, error: mapAuthErrorMessage(error, 'otp_request') }
      }

      setPendingFlow({
        mode: 'recovery',
        phone,
        resendAvailableAt: Date.now() + OTP_RESEND_COOLDOWN_MS,
      })
      return { ok: true, requiresOtp: true }
    },
    [client, isConfigured, configError],
  )

  const verifyPhoneOtp = useCallback<AuthContextValue['verifyPhoneOtp']>(
    async ({ token }) => {
      if (!client || !isConfigured) {
        return { ok: false, error: configError ?? 'Authentication service is not configured.' }
      }
      const activePending = pendingFlowRef.current
      if (!activePending) {
        return { ok: false, error: 'Verification session missing. Please request a new code.' }
      }

      if (activePending.mode === 'recovery') {
        recoveryActiveRef.current = true
      }

      const { data, error } = await client.verifyOtp({
        phone: activePending.phone,
        token,
        type: 'sms',
      })

      if (error || !data.session) {
        if (activePending.mode === 'recovery') {
          recoveryActiveRef.current = false
        }
        return {
          ok: false,
          error: mapAuthErrorMessage(error ?? { message: 'invalid token' }, 'otp_verify'),
        }
      }

      setSession(data.session)
      hadActiveSessionRef.current = true
      setPendingFlow(null)

      if (activePending.mode === 'recovery') {
        recoveryActiveRef.current = true
        setStatus('recovery_pending')
      } else {
        recoveryActiveRef.current = false
        setStatus('authenticated')
      }

      return { ok: true }
    },
    [client, isConfigured, configError],
  )

  const resendOtp = useCallback<AuthContextValue['resendOtp']>(async () => {
    if (!client || !isConfigured) {
      return { ok: false, error: configError ?? 'Authentication service is not configured.' }
    }
    const activePending = pendingFlowRef.current
    if (!activePending) {
      return { ok: false, error: 'No active verification flow. Please start again.' }
    }

    if (Date.now() < activePending.resendAvailableAt) {
      const waitSeconds = Math.ceil((activePending.resendAvailableAt - Date.now()) / 1000)
      return {
        ok: false,
        error: `Please wait ${waitSeconds}s before requesting another code.`,
      }
    }

    const result =
      activePending.mode === 'signup'
        ? await client.resend({ type: 'sms', phone: activePending.phone })
        : await client.signInWithOtp({
            phone: activePending.phone,
            options: { channel: 'sms', shouldCreateUser: false },
          })

    if (result.error) {
      return { ok: false, error: mapAuthErrorMessage(result.error, 'otp_request') }
    }

    setPendingFlow({
      ...activePending,
      resendAvailableAt: Date.now() + OTP_RESEND_COOLDOWN_MS,
    })
    return { ok: true }
  }, [client, isConfigured, configError])

  const completePasswordRecovery = useCallback<AuthContextValue['completePasswordRecovery']>(
    async ({ newPassword }) => {
      if (!client || !isConfigured) {
        return { ok: false, error: configError ?? 'Authentication service is not configured.' }
      }
      if (!session || !recoveryActiveRef.current) {
        return {
          ok: false,
          error: 'Recovery verification is required before changing your password.',
        }
      }

      const { data, error } = await client.updateUser({ password: newPassword })
      if (error) {
        return { ok: false, error: mapAuthErrorMessage(error, 'recovery_update') }
      }

      recoveryActiveRef.current = false
      if (data.user) {
        setSession((prev) => (prev ? { ...prev, user: data.user! } : prev))
      }
      setStatus('authenticated')
      return { ok: true }
    },
    [client, isConfigured, configError, session],
  )

  const updateDisplayName = useCallback<AuthContextValue['updateDisplayName']>(
    async (displayName) => {
      if (!client || !isConfigured || !session) {
        return { ok: false, error: 'You must be signed in to update your profile.' }
      }

      const { data, error } = await client.updateUser({
        data: { display_name: displayName.trim() },
      })

      if (error) {
        return { ok: false, error: mapAuthErrorMessage(error, 'profile') }
      }

      if (data.user) {
        setSession((prev) => (prev ? { ...prev, user: data.user! } : prev))
      }
      return { ok: true }
    },
    [client, isConfigured, session],
  )

  const signOut = useCallback<AuthContextValue['signOut']>(
    async (scope = 'local') => {
      if (!client || !isConfigured) {
        setSession(null)
        setStatus('config_missing')
        return { ok: true }
      }
      setIsSigningOut(true)
      manualSignOutRef.current = true
      try {
        const { error } = await client.signOut({ scope })
        if (error) {
          manualSignOutRef.current = false
          return { ok: false, error: mapAuthErrorMessage(error, 'logout') }
        }
        recoveryActiveRef.current = false
        hadActiveSessionRef.current = false
        setPendingFlow(null)
        setAuthError(null)
        setSession(null)
        setStatus('unauthenticated')
        const { clearAllE2eeLocalData } = await import('../modules/e2ee/cryptoStore')
        await clearAllE2eeLocalData().catch(() => undefined)
        if (typeof globalThis.dispatchEvent === 'function' && typeof CustomEvent !== 'undefined') {
          globalThis.dispatchEvent(new CustomEvent('pmp:explicit-signout'))
        }
        return { ok: true }
      } catch {
        manualSignOutRef.current = false
        return { ok: false, error: 'Could not complete sign out cleanly. Please try again.' }
      } finally {
        setIsSigningOut(false)
      }
    },
    [client, isConfigured],
  )

  const effectiveStatus: AuthStatus = !isConfigured || !client ? 'config_missing' : status
  const profile = useMemo(() => extractProfile(session?.user ?? null), [session])

  const value = useMemo<AuthContextValue>(
    () => ({
      status: effectiveStatus,
      isConfigured,
      configError,
      profile,
      pendingFlow,
      authError,
      isSigningOut,
      clearAuthError,
      clearPendingFlow,
      signUpWithPhone,
      signInWithPassword,
      requestOtpLogin,
      requestPasswordRecovery,
      verifyPhoneOtp,
      resendOtp,
      completePasswordRecovery,
      updateDisplayName,
      signOut,
    }),
    [
      effectiveStatus,
      isConfigured,
      configError,
      profile,
      pendingFlow,
      authError,
      isSigningOut,
      clearAuthError,
      clearPendingFlow,
      signUpWithPhone,
      signInWithPassword,
      requestOtpLogin,
      requestPasswordRecovery,
      verifyPhoneOtp,
      resendOtp,
      completePasswordRecovery,
      updateDisplayName,
      signOut,
    ],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
