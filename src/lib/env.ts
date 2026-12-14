export interface SupabaseEnvConfig {
  url: string
  anonKey: string
  isConfigured: boolean
  errorMessage: string | null
}

export interface ApiEnvConfig {
  baseUrl: string
  isConfigured: boolean
  errorMessage: string | null
}

function isValidHttpUrl(value: string): boolean {
  try {
    const parsed = new URL(value)
    return parsed.protocol === 'https:' || parsed.protocol === 'http:'
  } catch {
    return false
  }
}

export function readApiEnvConfig(
  rawEnv: Record<string, string | boolean | undefined> = import.meta.env,
): ApiEnvConfig {
  const rawBaseUrl =
    typeof rawEnv.VITE_API_BASE_URL === 'string' ? rawEnv.VITE_API_BASE_URL.trim().replace(/\/+$/, '') : ''

  if (!rawBaseUrl) {
    return {
      baseUrl: '',
      isConfigured: false,
      errorMessage: 'Backend API URL is not configured (VITE_API_BASE_URL).',
    }
  }

  if (!isValidHttpUrl(rawBaseUrl)) {
    return {
      baseUrl: '',
      isConfigured: false,
      errorMessage: 'Invalid VITE_API_BASE_URL configuration. Use a valid http(s) URL.',
    }
  }

  return {
    baseUrl: rawBaseUrl,
    isConfigured: true,
    errorMessage: null,
  }
}

export function readSupabaseEnvConfig(
  rawEnv: Record<string, string | boolean | undefined> = import.meta.env,
): SupabaseEnvConfig {
  const rawUrl = typeof rawEnv.VITE_SUPABASE_URL === 'string' ? rawEnv.VITE_SUPABASE_URL.trim() : ''
  const rawAnonKey =
    typeof rawEnv.VITE_SUPABASE_ANON_KEY === 'string' ? rawEnv.VITE_SUPABASE_ANON_KEY.trim() : ''

  if (!rawUrl || !rawAnonKey) {
    return {
      url: '',
      anonKey: '',
      isConfigured: false,
      errorMessage:
        'Authentication service configuration is pending. Add VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY to connect.',
    }
  }

  if (!isValidHttpUrl(rawUrl)) {
    return {
      url: '',
      anonKey: '',
      isConfigured: false,
      errorMessage:
        'Invalid Supabase project URL configuration. Verify VITE_SUPABASE_URL uses a valid https:// URL.',
    }
  }

  return {
    url: rawUrl,
    anonKey: rawAnonKey,
    isConfigured: true,
    errorMessage: null,
  }
}
