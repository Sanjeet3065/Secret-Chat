import type { Session, User } from '@supabase/supabase-js'
import { vi } from 'vitest'
import type { SupabaseAuthLike } from '../modules/auth/types'

export function createMockUser(overrides: Partial<User> = {}): User {
  return {
    id: '00000000-0000-4000-8000-000000000042',
    aud: 'authenticated',
    role: 'authenticated',
    phone: '+14155552671',
    phone_confirmed_at: '2026-12-10T10:00:00Z',
    created_at: '2026-12-10T09:55:00Z',
    app_metadata: { provider: 'phone', providers: ['phone'] },
    user_metadata: { display_name: 'Aarav Sharma' },
    ...overrides,
  } as User
}

export function createMockSession(userOverrides: Partial<User> = {}): Session {
  const user = createMockUser(userOverrides)
  return {
    access_token: 'mock-jwt-access-token-never-logged',
    refresh_token: 'mock-refresh-token-never-logged',
    expires_in: 3600,
    expires_at: Math.floor(Date.now() / 1000) + 3600,
    token_type: 'bearer',
    user,
  }
}

export interface MockAuthController {
  client: SupabaseAuthLike
  emitAuthChange: (event: string, session: Session | null) => void
  unsubscribeSpy: ReturnType<typeof vi.fn>
}

export function createMockSupabaseAuth(initialSession: Session | null = null): MockAuthController {
  let listener: ((event: string, session: Session | null) => void) | null = null
  const unsubscribeSpy = vi.fn()

  const client: SupabaseAuthLike = {
    getSession: vi.fn(async () => ({
      data: { session: initialSession },
      error: null,
    })),
    onAuthStateChange: vi.fn((callback) => {
      listener = callback
      return {
        data: {
          subscription: {
            unsubscribe: unsubscribeSpy,
          },
        },
      }
    }),
    signUp: vi.fn(async ({ phone, options }) => ({
      data: {
        user: createMockUser({
          phone,
          phone_confirmed_at: undefined,
          user_metadata: options?.data ?? {},
        }),
        session: null,
      },
      error: null,
    })),
    signInWithPassword: vi.fn(async ({ phone }) => ({
      data: {
        user: createMockUser({ phone }),
        session: createMockSession({ phone }),
      },
      error: null,
    })),
    signInWithOtp: vi.fn(async () => ({
      data: { user: null, session: null },
      error: null,
    })),
    verifyOtp: vi.fn(async ({ phone }) => ({
      data: {
        user: createMockUser({ phone }),
        session: createMockSession({ phone }),
      },
      error: null,
    })),
    resend: vi.fn(async () => ({ error: null })),
    updateUser: vi.fn(async ({ data }) => ({
      data: {
        user: createMockUser({
          user_metadata: {
            display_name: (data?.display_name as string) ?? 'Aarav Sharma',
          },
        }),
      },
      error: null,
    })),
    signOut: vi.fn(async () => ({ error: null })),
  }

  return {
    client,
    emitAuthChange: (event, session) => {
      listener?.(event, session)
    },
    unsubscribeSpy,
  }
}
