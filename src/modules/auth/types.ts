import type { Session, User } from '@supabase/supabase-js'

export type AuthFlowMode = 'signup' | 'otp_login' | 'recovery'

export interface PendingOtpFlow {
  mode: AuthFlowMode
  phone: string
  resendAvailableAt: number
}

export type AuthStatus =
  | 'initializing'
  | 'config_missing'
  | 'unauthenticated'
  | 'recovery_pending'
  | 'authenticated'

export interface AuthUserProfile {
  displayName: string
  maskedPhone: string
  verifiedPhone: string | null
  isPhoneVerified: boolean
  createdAt: string | null
}

export interface AuthOperationResult {
  ok: boolean
  error?: string
  requiresOtp?: boolean
}

export interface SupabaseAuthLike {
  getSession: () => Promise<{
    data: { session: Session | null }
    error: { message: string; status?: number; code?: string } | null
  }>
  onAuthStateChange: (
    callback: (event: string, session: Session | null) => void,
  ) => {
    data: { subscription: { unsubscribe: () => void } }
  }
  signUp: (credentials: {
    phone: string
    password: string
    options?: {
      channel?: 'sms' | 'whatsapp'
      data?: Record<string, unknown>
    }
  }) => Promise<{
    data: { user: User | null; session: Session | null }
    error: { message: string; status?: number; code?: string } | null
  }>
  signInWithPassword: (credentials: {
    phone: string
    password: string
  }) => Promise<{
    data: { user: User | null; session: Session | null }
    error: { message: string; status?: number; code?: string } | null
  }>
  signInWithOtp: (credentials: {
    phone: string
    options?: {
      channel?: 'sms' | 'whatsapp'
      shouldCreateUser?: boolean
    }
  }) => Promise<{
    data: { user: User | null; session: Session | null }
    error: { message: string; status?: number; code?: string } | null
  }>
  verifyOtp: (params: {
    phone: string
    token: string
    type: 'sms'
  }) => Promise<{
    data: { user: User | null; session: Session | null }
    error: { message: string; status?: number; code?: string } | null
  }>
  resend: (params: {
    type: 'sms'
    phone: string
  }) => Promise<{
    error: { message: string; status?: number; code?: string } | null
  }>
  updateUser: (attributes: {
    password?: string
    data?: Record<string, unknown>
  }) => Promise<{
    data: { user: User | null }
    error: { message: string; status?: number; code?: string } | null
  }>
  signOut: (options?: { scope?: 'global' | 'local' | 'others' }) => Promise<{
    error: { message: string; status?: number; code?: string } | null
  }>
}
