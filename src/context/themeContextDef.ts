import { createContext } from 'react'

export type ThemePreference = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'
export type TextDensity = 'comfortable' | 'compact'

export interface ThemeContextValue {
  preference: ThemePreference
  resolvedTheme: ResolvedTheme
  density: TextDensity
  reducedMotion: boolean
  setPreference: (pref: ThemePreference) => void
  setDensity: (density: TextDensity) => void
  setReducedMotion: (reduced: boolean) => void
  resetPreferences: () => void
}

export const ThemeContext = createContext<ThemeContextValue | null>(null)
