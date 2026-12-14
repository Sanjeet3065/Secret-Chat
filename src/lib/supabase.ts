import { createClient, type SupabaseClient } from '@supabase/supabase-js'
import { readSupabaseEnvConfig } from './env'

const envConfig = readSupabaseEnvConfig()

export const supabaseEnvStatus = {
  isConfigured: envConfig.isConfigured,
  errorMessage: envConfig.errorMessage,
} as const

export const supabase: SupabaseClient | null = envConfig.isConfigured
  ? createClient(envConfig.url, envConfig.anonKey, {
      auth: {
        autoRefreshToken: true,
        persistSession: true,
        detectSessionInUrl: false,
      },
    })
  : null
