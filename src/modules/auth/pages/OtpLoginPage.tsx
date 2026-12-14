import { useState, type FormEvent } from 'react'
import { ArrowLeft, Phone } from 'lucide-react'
import { Link, useNavigate } from 'react-router'
import { Button, Input } from '../../../components/ui'
import { useAuth } from '../../../hooks/useAppContexts'
import { AuthLayout } from '../components/AuthLayout'
import { normalizePhoneToE164 } from '../utils/validation'

export default function OtpLoginPage() {
  const navigate = useNavigate()
  const { requestOtpLogin, isConfigured } = useAuth()

  const [phoneInput, setPhoneInput] = useState('')
  const [phoneError, setPhoneError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | undefined>()
  const [isSubmitting, setIsSubmitting] = useState(false)

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (isSubmitting) return

    setFormError(undefined)
    const phoneCheck = normalizePhoneToE164(phoneInput)
    setPhoneError(phoneCheck.error)
    if (!phoneCheck.valid) return

    setIsSubmitting(true)
    try {
      const res = await requestOtpLogin({ phone: phoneCheck.normalized })
      if (!res.ok) {
        setFormError(res.error ?? 'Unable to send verification code.')
        return
      }
      navigate('/auth/verify-otp')
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <AuthLayout
      title="Sign in with SMS code"
      subtitle="Enter your existing registered phone number to receive a one-time code."
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Link
            to="/auth/sign-in"
            className="inline-flex items-center gap-1.5 font-medium text-accent hover:underline"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Back to password sign in</span>
          </Link>
          <Link to="/auth/sign-up" className="text-ink-secondary hover:text-ink-primary hover:underline">
            Create account
          </Link>
        </div>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <Input
          label="Registered phone number"
          type="tel"
          autoComplete="tel"
          placeholder="+1 415 555 2671"
          value={phoneInput}
          error={phoneError}
          helperText="Available only for previously registered accounts."
          disabled={isSubmitting || !isConfigured}
          leftAdornment={<Phone className="h-4 w-4" aria-hidden="true" />}
          onChange={(e) => {
            setPhoneInput(e.target.value)
            if (phoneError) setPhoneError(undefined)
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
          Send login code
        </Button>
      </form>
    </AuthLayout>
  )
}
