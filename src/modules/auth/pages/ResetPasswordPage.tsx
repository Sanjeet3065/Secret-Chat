import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'
import { Button } from '../../../components/ui'
import { useAuth, useToast } from '../../../hooks/useAppContexts'
import { AuthLayout } from '../components/AuthLayout'
import { PasswordField } from '../components/PasswordField'
import { validatePassword, validatePasswordConfirmation } from '../utils/validation'

export default function ResetPasswordPage() {
  const navigate = useNavigate()
  const { completePasswordRecovery, signOut, isConfigured } = useAuth()
  const { showToast } = useToast()

  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [errors, setErrors] = useState<{
    password?: string
    confirm?: string
    form?: string
  }>({})
  const [isSubmitting, setIsSubmitting] = useState(false)

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (isSubmitting) return

    const pwErr = validatePassword(newPassword)
    const confirmErr = validatePasswordConfirmation(newPassword, confirmPassword)
    setErrors({ password: pwErr, confirm: confirmErr })
    if (pwErr || confirmErr) return

    setIsSubmitting(true)
    try {
      const res = await completePasswordRecovery({ newPassword })
      if (!res.ok) {
        setErrors((prev) => ({ ...prev, form: res.error }))
        return
      }
      showToast({
        title: 'Password updated',
        description: 'Your account password has been reset securely.',
        variant: 'success',
      })
      navigate('/chats', { replace: true })
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <AuthLayout
      title="Set a new password"
      subtitle="Your phone number has been verified. Choose a strong new password for your account."
      footer={
        <div className="flex items-center justify-between gap-2">
          <span>Want to cancel recovery?</span>
          <button
            type="button"
            onClick={async () => {
              await signOut('local')
              navigate('/auth/sign-in', { replace: true })
            }}
            className="font-medium text-ink-secondary hover:text-ink-primary hover:underline"
          >
            Cancel &amp; sign out
          </button>
        </div>
      }
    >
      <form onSubmit={handleSubmit} noValidate className="space-y-4">
        <PasswordField
          label="New password"
          autoComplete="new-password"
          placeholder="Minimum 8 characters"
          value={newPassword}
          error={errors.password}
          helperText="Include at least 8 characters with a letter and a number."
          disabled={isSubmitting || !isConfigured}
          onChange={(e) => {
            setNewPassword(e.target.value)
            if (errors.password) setErrors((p) => ({ ...p, password: undefined }))
          }}
        />

        <PasswordField
          label="Confirm new password"
          autoComplete="new-password"
          placeholder="Re-enter your new password"
          value={confirmPassword}
          error={errors.confirm}
          disabled={isSubmitting || !isConfigured}
          onChange={(e) => {
            setConfirmPassword(e.target.value)
            if (errors.confirm) setErrors((p) => ({ ...p, confirm: undefined }))
          }}
        />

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
          Update password
        </Button>
      </form>
    </AuthLayout>
  )
}
