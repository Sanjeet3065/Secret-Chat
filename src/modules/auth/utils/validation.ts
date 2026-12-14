const E164_REGEX = /^\+[1-9]\d{6,14}$/
const OTP_REGEX = /^\d{6}$/

export interface PhoneValidationResult {
  valid: boolean
  normalized: string
  error?: string
}

/**
 * Strips spaces, hyphens, and parentheses while preserving a leading '+'.
 * Enforces strict ITU-T E.164 format (+ followed by 7-15 digits, first non-zero).
 */
export function normalizePhoneToE164(rawInput: string): PhoneValidationResult {
  const trimmed = rawInput.trim()
  if (!trimmed) {
    return {
      valid: false,
      normalized: '',
      error: 'Phone number is required.',
    }
  }

  const sanitized = trimmed.replace(/[\s\-().]/g, '')
  if (!sanitized.startsWith('+')) {
    return {
      valid: false,
      normalized: sanitized,
      error: 'Include country code starting with + (e.g. +14155552671).',
    }
  }

  if (!E164_REGEX.test(sanitized)) {
    return {
      valid: false,
      normalized: sanitized,
      error: 'Enter a valid international phone number (7 to 15 digits after +).',
    }
  }

  return {
    valid: true,
    normalized: sanitized,
  }
}

export function maskPhoneNumber(e164Phone: string | null | undefined): string {
  if (!e164Phone) return 'Not available'
  const cleaned = e164Phone.trim()
  if (cleaned.length <= 5) return '••••'
  const prefix = cleaned.slice(0, Math.min(2, cleaned.length - 4))
  const suffix = cleaned.slice(-4)
  return `${prefix} •••••• ${suffix}`
}

export function validatePassword(password: string): string | undefined {
  if (!password) {
    return 'Password is required.'
  }
  if (password.length < 8) {
    return 'Password must be at least 8 characters.'
  }
  if (password.length > 72) {
    return 'Password must be 72 characters or fewer.'
  }
  if (!/[A-Za-z]/.test(password) || !/\d/.test(password)) {
    return 'Include at least one letter and one number.'
  }
  return undefined
}

export function validatePasswordConfirmation(
  password: string,
  confirmation: string,
): string | undefined {
  if (!confirmation) {
    return 'Please confirm your password.'
  }
  if (password !== confirmation) {
    return 'Passwords do not match.'
  }
  return undefined
}

export function validateDisplayName(rawName: string): {
  valid: boolean
  normalized: string
  error?: string
} {
  const normalized = rawName.trim()
  if (!normalized) {
    return { valid: false, normalized: '', error: 'Display name is required.' }
  }
  if (normalized.length > 64) {
    return {
      valid: false,
      normalized,
      error: 'Display name must be 64 characters or fewer.',
    }
  }
  if (normalized.startsWith('@')) {
    return {
      valid: false,
      normalized,
      error: 'Display names do not use @handles.',
    }
  }
  return { valid: true, normalized }
}

export function normalizeAndValidateOtp(rawToken: string): {
  valid: boolean
  token: string
  error?: string
} {
  const digitsOnly = rawToken.replace(/\D/g, '').slice(0, 6)
  if (!digitsOnly) {
    return { valid: false, token: '', error: 'Enter the 6-digit verification code.' }
  }
  if (!OTP_REGEX.test(digitsOnly)) {
    return { valid: false, token: digitsOnly, error: 'Verification code must be 6 digits.' }
  }
  return { valid: true, token: digitsOnly }
}
