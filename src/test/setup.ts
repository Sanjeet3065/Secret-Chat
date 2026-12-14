import '@testing-library/jest-dom/vitest'
import { configure } from '@testing-library/react'

// Allow cold lazy route transforms alongside heavy PBKDF2-SHA256 (600k) suites on parallel CI CPUs
configure({ asyncUtilTimeout: 4000 })

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }),
})
