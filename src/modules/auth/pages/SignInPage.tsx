import { useState, type FormEvent } from 'react'
import { Phone } from 'lucide-react'
import { Link, useLocation, useNavigate } from 'react-router'
import { Button, Input } from '../../../components/ui'
import { useAuth } from '../../../hooks/useAppContexts'
import { AuthLayout } from '../components/AuthLayout'
import { PasswordField } from '../components/PasswordField'
import { normalizePhoneToE164 } from '../utils/validation'

export default function SignInPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const { signInWithPassword, isConfigured } = useAuth()

  const [phoneInput, setPhoneInput] = useState('')
  const [password, setPassword] = useState('')
  const [phoneError, setPhoneError] = useState<string | undefined>()
  const [passwordError, setPasswordError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | undefined>()
  const [isSubmitting, setIsSubmitting] = useState(false)

  const redirectTarget =
    typeof (location.state as { from?: unknown } | null)?.from === 'string'
      ? (location.state as { from: string }).from
      : '/chats'

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (isSubmitting) return

    setFormError(undefined)
    const phoneCheck = normalizePhoneToE164(phoneInput)
    const pwErr = password ? undefined : 'Password is required.'

    setPhoneError(phoneCheck.error)
    setPasswordError(pwErr)

    if (!phoneCheck.valid || pwErr) return

    setIsSubmitting(true)
    try {
      const res = await signInWithPassword({
        phone: phoneCheck.normalized,
        password,
      })
      if (!res.ok) {
        setFormError(res.error ?? 'Unable to sign in.')
        return
      }
      navigate(redirectTarget, { replace: true })
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <AuthLayout
      title="Sign in to your account"
      subtitle="Enter your registered phone number and password."
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>New to the platform?</span>
          <Link to="/auth/sign-up" className="font-medium text-accent hover:underline">
            Create an account
          </Link>
        </div>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <Input
          label="Phone number"
          type="tel"
          autoComplete="tel"
          placeholder="+1 415 555 2671"
          value={phoneInput}
          error={phoneError}
          helperText="Include country code starting with +."
          disabled={isSubmitting || !isConfigured}
          leftAdornment={<Phone className="h-4 w-4" aria-hidden="true" />}
          onChange={(e) => {
            setPhoneInput(e.target.value)
            if (phoneError) setPhoneError(undefined)
          }}
        />

        <PasswordField
          label="Password"
          autoComplete="current-password"
          placeholder="Enter your password"
          value={password}
          error={passwordError}
          disabled={isSubmitting || !isConfigured}
          onChange={(e) => {
            setPassword(e.target.value)
            if (passwordError) setPasswordError(undefined)
          }}
        />

        {formError && (
          <div
            role="alert"
            className="rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-3.5 py-2.5 text-xs text-danger"
          >
            {formError}
          </div>
        )}

        <Button
          type="submit"
          variant="primary"
          size="lg"
          loading={isSubmitting}
          disabled={!isConfigured}
          className="w-full"
        >
          Sign in
        </Button>

        <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs">
          <Link to="/auth/otp-login" className="font-medium text-accent hover:underline">
            Sign in with SMS code
          </Link>
          <Link
            to="/auth/forgot-password"
            className="font-medium text-ink-secondary hover:text-ink-primary hover:underline"
          >
            Forgot password?
          </Link>
        </div>
      </form>
    </AuthLayout>
  )
}
