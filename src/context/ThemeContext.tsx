import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  ThemeContext,
  type ResolvedTheme,
  type TextDensity,
  type ThemePreference,
} from './themeContextDef'

const STORAGE_KEYS = {
  theme: 'pmp.ui.theme',
  density: 'pmp.ui.density',
  reducedMotion: 'pmp.ui.reducedMotion',
} as const

function getSystemTheme(): ResolvedTheme {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return 'light'
  }
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function readStoredTheme(): ThemePreference {
  try {
    const val = window.localStorage.getItem(STORAGE_KEYS.theme)
    if (val === 'light' || val === 'dark' || val === 'system') {
      return val
    }
  } catch {
    // Ignore storage read errors in restricted environments.
  }
  return 'system'
}

function readStoredDensity(): TextDensity {
  try {
    const val = window.localStorage.getItem(STORAGE_KEYS.density)
    if (val === 'compact' || val === 'comfortable') {
      return val
    }
  } catch {
    // Ignore storage read errors.
  }
  return 'comfortable'
}

function readStoredReducedMotion(): boolean {
  try {
    const val = window.localStorage.getItem(STORAGE_KEYS.reducedMotion)
    if (val === 'true') return true
    if (val === 'false') return false
  } catch {
    // Ignore storage read errors.
  }
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches
  }
  return false
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [preference, setPreferenceState] = useState<ThemePreference>(readStoredTheme)
  const [systemTheme, setSystemTheme] = useState<ResolvedTheme>(getSystemTheme)
  const [density, setDensityState] = useState<TextDensity>(readStoredDensity)
  const [reducedMotion, setReducedMotionState] = useState<boolean>(readStoredReducedMotion)

  const resolvedTheme: ResolvedTheme = preference === 'system' ? systemTheme : preference

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const listener = (event: MediaQueryListEvent) => {
      setSystemTheme(event.matches ? 'dark' : 'light')
    }
    media.addEventListener('change', listener)
    return () => media.removeEventListener('change', listener)
  }, [])

  useEffect(() => {
    const root = document.documentElement
    root.setAttribute('data-theme', resolvedTheme)
    root.setAttribute('data-density', density)
    root.setAttribute('data-reduced-motion', String(reducedMotion))
  }, [resolvedTheme, density, reducedMotion])

  const setPreference = useCallback((next: ThemePreference) => {
    setPreferenceState(next)
    try {
      window.localStorage.setItem(STORAGE_KEYS.theme, next)
    } catch {
      // Ignore storage write errors.
    }
  }, [])

  const setDensity = useCallback((next: TextDensity) => {
    setDensityState(next)
    try {
      window.localStorage.setItem(STORAGE_KEYS.density, next)
    } catch {
      // Ignore storage write errors.
    }
  }, [])

  const setReducedMotion = useCallback((next: boolean) => {
    setReducedMotionState(next)
    try {
      window.localStorage.setItem(STORAGE_KEYS.reducedMotion, String(next))
    } catch {
      // Ignore storage write errors.
    }
  }, [])

  const resetPreferences = useCallback(() => {
    setPreferenceState('system')
    setDensityState('comfortable')
    const systemReduced =
      typeof window !== 'undefined' && typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
        : false
    setReducedMotionState(systemReduced)
    try {
      window.localStorage.removeItem(STORAGE_KEYS.theme)
      window.localStorage.removeItem(STORAGE_KEYS.density)
      window.localStorage.removeItem(STORAGE_KEYS.reducedMotion)
    } catch {
      // Ignore storage clear errors.
    }
  }, [])

  const value = useMemo(
    () => ({
      preference,
      resolvedTheme,
      density,
      reducedMotion,
      setPreference,
      setDensity,
      setReducedMotion,
      resetPreferences,
    }),
    [
      preference,
      resolvedTheme,
      density,
      reducedMotion,
      setPreference,
      setDensity,
      setReducedMotion,
      resetPreferences,
    ],
  )

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>
}
