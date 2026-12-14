import { useContext } from 'react'
import { E2eeContext, type E2eeContextValue } from './e2eeContextDef'

export function useOptionalE2ee(): E2eeContextValue | undefined {
  return useContext(E2eeContext)
}

export function useE2ee(): E2eeContextValue {
  const ctx = useContext(E2eeContext)
  if (!ctx) {
    throw new Error('useE2ee must be used within an E2eeProvider')
  }
  return ctx
}
