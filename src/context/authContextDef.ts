import { createContext } from 'react'
import type {
  AuthOperationResult,
  AuthStatus,
  AuthUserProfile,
  PendingOtpFlow,
} from '../modules/auth/types'

export interface AuthContextValue {
  status: AuthStatus
  isConfigured: boolean
  configError: string | null
  profile: AuthUserProfile | null
  pendingFlow: PendingOtpFlow | null
  authError: string | null
  isSigningOut: boolean
  clearAuthError: () => void
  clearPendingFlow: () => void
  signUpWithPhone: (params: {
    phone: string
    password: string
    displayName: string
    acceptedTerms: boolean
  }) => Promise<AuthOperationResult>
  signInWithPassword: (params: {
    phone: string
    password: string
  }) => Promise<AuthOperationResult>
  requestOtpLogin: (params: { phone: string }) => Promise<AuthOperationResult>
  requestPasswordRecovery: (params: { phone: string }) => Promise<AuthOperationResult>
  verifyPhoneOtp: (params: { token: string }) => Promise<AuthOperationResult>
  resendOtp: () => Promise<AuthOperationResult>
  completePasswordRecovery: (params: {
    newPassword: string
  }) => Promise<AuthOperationResult>
  updateDisplayName: (displayName: string) => Promise<AuthOperationResult>
  signOut: (scope?: 'local' | 'global') => Promise<AuthOperationResult>
}

export const AuthContext = createContext<AuthContextValue | null>(null)
