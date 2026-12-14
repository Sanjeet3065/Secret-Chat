import type { ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router'
import { WorkspaceSkeleton } from '../../../components/ui'
import { useAuth } from '../../../hooks/useAppContexts'

export function ProtectedRoute({ children }: { children: ReactNode }) {
  const { status } = useAuth()
  const location = useLocation()

  if (status === 'initializing') {
    return (
      <div className="h-dvh w-full">
        <WorkspaceSkeleton />
      </div>
    )
  }

  if (status === 'recovery_pending') {
    return <Navigate to="/auth/reset-password" replace />
  }

  if (status !== 'authenticated') {
    return <Navigate to="/auth/sign-in" state={{ from: location.pathname }} replace />
  }

  return <>{children}</>
}

export function PublicOnlyRoute({ children }: { children: ReactNode }) {
  const { status } = useAuth()

  if (status === 'initializing') {
    return (
      <div className="h-dvh w-full">
        <WorkspaceSkeleton />
      </div>
    )
  }

  if (status === 'recovery_pending') {
    return <Navigate to="/auth/reset-password" replace />
  }

  if (status === 'authenticated') {
    return <Navigate to="/chats" replace />
  }

  return <>{children}</>
}

export function RecoveryOnlyRoute({ children }: { children: ReactNode }) {
  const { status } = useAuth()

  if (status === 'initializing') {
    return (
      <div className="h-dvh w-full">
        <WorkspaceSkeleton />
      </div>
    )
  }

  if (status === 'authenticated') {
    return <Navigate to="/chats" replace />
  }

  if (status !== 'recovery_pending') {
    return <Navigate to="/auth/forgot-password" replace />
  }

  return <>{children}</>
}
