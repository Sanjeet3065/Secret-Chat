import { useEffect, useState, type FormEvent } from 'react'
import { ArrowLeft, RefreshCw } from 'lucide-react'
import { useNavigate } from 'react-router'
import { Button, EmptyState } from '../../../components/ui'
import { useAuth, useToast } from '../../../hooks/useAppContexts'
import { AuthLayout } from '../components/AuthLayout'
import { OtpInput } from '../components/OtpInput'
import { maskPhoneNumber, normalizeAndValidateOtp } from '../utils/validation'

export default function OtpVerificationPage() {
  const navigate = useNavigate()
  const { pendingFlow, verifyPhoneOtp, resendOtp, clearPendingFlow, isConfigured } = useAuth()
  const { showToast } = useToast()

  const [otpValue, setOtpValue] = useState('')
  const [otpError, setOtpError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | undefined>()
  const [isVerifying, setIsVerifying] = useState(false)
  const [isResending, setIsResending] = useState(false)
  const [nowMs, setNowMs] = useState(() => Date.now())

  useEffect(() => {
    if (!pendingFlow) return
    const interval = window.setInterval(() => {
      setNowMs(Date.now())
    }, 1000)
    return () => window.clearInterval(interval)
  }, [pendingFlow])

  const secondsLeft = pendingFlow
    ? Math.max(0, Math.ceil((pendingFlow.resendAvailableAt - nowMs) / 1000))
    : 0

  if (!pendingFlow) {
    return (
      <AuthLayout
        title="Verification needed"
        subtitle="Start from sign in, account creation, or password recovery to request an SMS code."
      >
        <EmptyState
          icon={<RefreshCw className="h-5 w-5" />}
          title="No active verification request"
          description="Verification codes expire quickly and are held strictly in memory."
          action={
            <Button variant="primary" onClick={() => navigate('/auth/sign-in', { replace: true })}>
              Go to sign in
            </Button>
          }
        />
      </AuthLayout>
    )
  }

  const maskedTarget = maskPhoneNumber(pendingFlow.phone)
  const modeTitle =
    pendingFlow.mode === 'recovery'
      ? 'Verify recovery code'
      : pendingFlow.mode === 'signup'
        ? 'Verify your phone number'
        : 'Enter login code'

  const handleVerify = async (event: FormEvent) => {
    event.preventDefault()
    if (isVerifying) return

    setFormError(undefined)
    const check = normalizeAndValidateOtp(otpValue)
    setOtpError(check.error)
    if (!check.valid) return

    setIsVerifying(true)
    try {
      const res = await verifyPhoneOtp({ token: check.token })
      if (!res.ok) {
        setFormError(res.error ?? 'Verification failed.')
        return
      }

      if (pendingFlow.mode === 'recovery') {
        navigate('/auth/reset-password', { replace: true })
      } else {
        showToast({
          title:
            pendingFlow.mode === 'signup'
              ? 'Account verified'
              : 'Signed in successfully',
          variant: 'success',
        })
        navigate('/chats', { replace: true })
      }
    } finally {
      setIsVerifying(false)
    }
  }

  const handleResend = async () => {
    if (isResending || secondsLeft > 0) return
    setFormError(undefined)
    setIsResending(true)
    try {
      const res = await resendOtp()
      if (!res.ok) {
        setFormError(res.error ?? 'Could not resend code.')
        return
      }
      setOtpValue('')
      setOtpError(undefined)
      showToast({
        title: 'Verification code sent',
        description: `A new code was sent to ${maskedTarget}.`,
        variant: 'info',
      })
    } finally {
      setIsResending(false)
    }
  }

  const handleCancel = () => {
    const returnPath =
      pendingFlow.mode === 'signup'
        ? '/auth/sign-up'
        : pendingFlow.mode === 'recovery'
          ? '/auth/forgot-password'
          : '/auth/otp-login'
    clearPendingFlow()
    navigate(returnPath, { replace: true })
  }

  return (
    <AuthLayout
      title={modeTitle}
      subtitle={`Enter the 6-digit SMS code sent to ${maskedTarget}.`}
      footer={
        <button
          type="button"
          onClick={handleCancel}
          className="inline-flex items-center gap-1.5 font-medium text-ink-secondary hover:text-ink-primary hover:underline"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Use a different phone number</span>
        </button>
      }
    >
      <form onSubmit={handleVerify} noValidate className="space-y-5">
        <OtpInput
          value={otpValue}
          onChange={(next) => {
            setOtpValue(next)
            if (otpError) setOtpError(undefined)
          }}
          error={otpError}
          disabled={isVerifying || !isConfigured}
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
          loading={isVerifying}
          disabled={!isConfigured}
          className="w-full"
        >
          Verify &amp; continue
        </Button>

        <div className="flex items-center justify-between gap-2 text-xs text-ink-secondary">
          <span>Didn&apos;t receive the code?</span>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            loading={isResending}
            disabled={secondsLeft > 0 || !isConfigured}
            onClick={handleResend}
            className="tabular-nums-strict"
          >
            {secondsLeft > 0 ? `Resend in ${secondsLeft}s` : 'Resend code'}
          </Button>
        </div>
      </form>
    </AuthLayout>
  )
}
