import { useState, type FormEvent } from 'react'
import { Phone, User } from 'lucide-react'
import { Link, useNavigate } from 'react-router'
import { Button, Dialog, Input } from '../../../components/ui'
import { useAuth } from '../../../hooks/useAppContexts'
import { AuthLayout } from '../components/AuthLayout'
import { PasswordField } from '../components/PasswordField'
import {
  normalizePhoneToE164,
  validateDisplayName,
  validatePassword,
  validatePasswordConfirmation,
} from '../utils/validation'

export default function CreateAccountPage() {
  const navigate = useNavigate()
  const { signUpWithPhone, isConfigured } = useAuth()

  const [displayName, setDisplayName] = useState('')
  const [phoneInput, setPhoneInput] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [acceptedTerms, setAcceptedTerms] = useState(false)
  const [termsModalOpen, setTermsModalOpen] = useState(false)

  const [errors, setErrors] = useState<{
    displayName?: string
    phone?: string
    password?: string
    confirmPassword?: string
    terms?: string
    form?: string
  }>({})
  const [isSubmitting, setIsSubmitting] = useState(false)

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (isSubmitting) return

    const nameCheck = validateDisplayName(displayName)
    const phoneCheck = normalizePhoneToE164(phoneInput)
    const pwErr = validatePassword(password)
    const confirmErr = validatePasswordConfirmation(password, confirmPassword)
    const termsErr = acceptedTerms
      ? undefined
      : 'Please accept the terms and privacy notice to continue.'

    setErrors({
      displayName: nameCheck.error,
      phone: phoneCheck.error,
      password: pwErr,
      confirmPassword: confirmErr,
      terms: termsErr,
    })

    if (!nameCheck.valid || !phoneCheck.valid || pwErr || confirmErr || termsErr) {
      return
    }

    setIsSubmitting(true)
    try {
      const res = await signUpWithPhone({
        phone: phoneCheck.normalized,
        password,
        displayName: nameCheck.normalized,
        acceptedTerms,
      })
      if (!res.ok) {
        setErrors((prev) => ({ ...prev, form: res.error }))
        return
      }
      if (res.requiresOtp === false) {
        navigate('/chats', { replace: true })
        return
      }
      navigate('/auth/verify-otp')
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <AuthLayout
      title="Create your account"
      subtitle="Verify your phone number to establish a private messaging identity."
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>Already have an account?</span>
          <Link to="/auth/sign-in" className="font-medium text-accent hover:underline">
            Sign in
          </Link>
        </div>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <Input
          label="Display name"
          type="text"
          autoComplete="name"
          placeholder="e.g. Aarav Sharma"
          value={displayName}
          error={errors.displayName}
          helperText="Shown to contacts and groups. Non-unique; no @handles."
          disabled={isSubmitting || !isConfigured}
          leftAdornment={<User className="h-4 w-4" aria-hidden="true" />}
          onChange={(e) => {
            setDisplayName(e.target.value)
            if (errors.displayName) setErrors((p) => ({ ...p, displayName: undefined }))
          }}
        />

        <Input
          label="Phone number"
          type="tel"
          autoComplete="tel"
          placeholder="+1 415 555 2671"
          value={phoneInput}
          error={errors.phone}
          helperText="Required for SMS verification only. Never shown to other users."
          disabled={isSubmitting || !isConfigured}
          leftAdornment={<Phone className="h-4 w-4" aria-hidden="true" />}
          onChange={(e) => {
            setPhoneInput(e.target.value)
            if (errors.phone) setErrors((p) => ({ ...p, phone: undefined }))
          }}
        />

        <PasswordField
          label="Password"
          autoComplete="new-password"
          placeholder="Minimum 8 characters"
          value={password}
          error={errors.password}
          helperText="At least 8 characters including a letter and a number."
          disabled={isSubmitting || !isConfigured}
          onChange={(e) => {
            setPassword(e.target.value)
            if (errors.password) setErrors((p) => ({ ...p, password: undefined }))
          }}
        />

        <PasswordField
          label="Confirm password"
          autoComplete="new-password"
          placeholder="Re-enter your password"
          value={confirmPassword}
          error={errors.confirmPassword}
          disabled={isSubmitting || !isConfigured}
          onChange={(e) => {
            setConfirmPassword(e.target.value)
            if (errors.confirmPassword) setErrors((p) => ({ ...p, confirmPassword: undefined }))
          }}
        />

        <div className="space-y-1.5">
          <label className="flex items-start gap-2.5 text-xs text-ink-secondary cursor-pointer">
            <input
              type="checkbox"
              name="acceptedTerms"
              checked={acceptedTerms}
              disabled={isSubmitting || !isConfigured}
              aria-invalid={Boolean(errors.terms) || undefined}
              onChange={(e) => {
                setAcceptedTerms(e.target.checked)
                if (errors.terms) setErrors((p) => ({ ...p, terms: undefined }))
              }}
              className="mt-0.5 h-4 w-4 rounded border-strong accent-[var(--color-accent-primary)] shrink-0"
            />
            <span className="leading-relaxed">
              I agree to the{' '}
              <button
                type="button"
                onClick={() => setTermsModalOpen(true)}
                className="font-medium text-accent hover:underline"
              >
                Terms &amp; Privacy Notice
              </button>
              , understanding my phone number stays private and never appears in public profiles or
              group member lists.
            </span>
          </label>
          {errors.terms && (
            <p role="alert" className="text-xs text-danger">
              {errors.terms}
            </p>
          )}
        </div>

        {errors.form && (
          <div
            role="alert"
            className="rounded-[var(--radius-md)] border border-danger/30 bg-danger-bg px-3.5 py-2.5 text-xs text-danger"
          >
            {errors.form}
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
          Send verification code
        </Button>
      </form>

      <Dialog
        isOpen={termsModalOpen}
        onClose={() => setTermsModalOpen(false)}
        title="Terms & Privacy Notice Summary"
        description="Core privacy guarantees for account registration"
        footer={
          <Button variant="primary" onClick={() => setTermsModalOpen(false)}>
            Close
          </Button>
        }
      >
        <ul className="space-y-2.5 text-xs text-ink-secondary leading-relaxed list-disc pl-4">
          <li>
            Your phone number is collected solely for SMS OTP authentication and anti-abuse
            verification.
          </li>
          <li>
            Other users cannot look up your phone number or view it in personal chats, contacts, or
            group member lists.
          </li>
          <li>
            Ordinary group member lists display member display names only, without avatars, roles,
            handles, or internal identifiers.
          </li>
        </ul>
      </Dialog>
    </AuthLayout>
  )
}
