export interface AuthLikeError {
  message?: string
  code?: string
  status?: number
}

/**
 * Translates Supabase Auth errors into safe, user-friendly guidance.
 * Never exposes internal error stacks, phone numbers, OTPs, tokens, or account-existence leaks.
 */
export function mapAuthErrorMessage(
  error: AuthLikeError | null | undefined,
  context: 'signup' | 'login' | 'otp_request' | 'otp_verify' | 'recovery_update' | 'profile' | 'logout',
): string {
  if (!error) {
    return 'Unable to complete this request. Please try again.'
  }

  const code = (error.code ?? '').toLowerCase()
  const message = (error.message ?? '').toLowerCase()
  const status = error.status

  if (
    status === 429 ||
    code.includes('rate_limit') ||
    message.includes('rate limit') ||
    message.includes('too many requests') ||
    message.includes('security purposes')
  ) {
    return 'Too many attempts. Please wait briefly before trying again.'
  }

  if (
    message.includes('sms provider') ||
    message.includes('unsupported phone provider') ||
    message.includes('twilio') ||
    message.includes('phone provider')
  ) {
    return 'SMS delivery is not configured for this authentication environment yet.'
  }

  if (message.includes('failed to fetch') || message.includes('network')) {
    return 'Unable to reach the authentication service. Check your connection and retry.'
  }

  if (context === 'login') {
    if (
      code === 'invalid_credentials' ||
      message.includes('invalid login credentials') ||
      message.includes('invalid credentials')
    ) {
      return 'Invalid phone number or password.'
    }
    if (code === 'phone_not_confirmed' || message.includes('not confirmed')) {
      return 'Your phone number must be verified before signing in.'
    }
  }

  if (context === 'otp_verify') {
    if (
      code === 'otp_expired' ||
      message.includes('expired') ||
      message.includes('invalid') ||
      message.includes('token')
    ) {
      return 'This verification code is invalid, reused, or expired. Request a new code.'
    }
  }

  if (context === 'signup') {
    if (code === 'user_already_exists' || message.includes('already registered')) {
      return 'Unable to create an account with these details. Try signing in or recovering your password.'
    }
    if (code === 'weak_password' || message.includes('password')) {
      return 'Please choose a stronger password.'
    }
  }

  if (context === 'otp_request') {
    if (code === 'otp_disabled' || message.includes('signups not allowed')) {
      return 'Unable to send a verification code to this number right now.'
    }
  }

  if (context === 'recovery_update') {
    if (code === 'same_password' || message.includes('different from the old')) {
      return 'Choose a new password that differs from your current password.'
    }
    if (status === 401 || status === 403 || message.includes('session')) {
      return 'Your recovery session expired. Verify a new code to reset your password.'
    }
  }

  if (context === 'profile') {
    return 'Unable to update your display name right now. Your previous profile data is unchanged.'
  }

  if (context === 'logout') {
    return 'Could not complete sign out cleanly. Please try again.'
  }

  return 'Authentication could not be completed. Please try again.'
}
