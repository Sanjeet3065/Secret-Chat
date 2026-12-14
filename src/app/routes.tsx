import { Suspense, lazy } from 'react'
import { Navigate, Route, Routes } from 'react-router'
import { WorkspaceSkeleton } from '../components/ui'
import {
  ProtectedRoute,
  PublicOnlyRoute,
  RecoveryOnlyRoute,
} from '../modules/auth/components/RouteGuards'
import { AppShell } from './layouts/AppShell'
import { CallProvider } from '../modules/calls/CallContext'

const SignInPage = lazy(() => import('../modules/auth/pages/SignInPage'))
const CreateAccountPage = lazy(() => import('../modules/auth/pages/CreateAccountPage'))
const OtpLoginPage = lazy(() => import('../modules/auth/pages/OtpLoginPage'))
const ForgotPasswordPage = lazy(() => import('../modules/auth/pages/ForgotPasswordPage'))
const OtpVerificationPage = lazy(() => import('../modules/auth/pages/OtpVerificationPage'))
const ResetPasswordPage = lazy(() => import('../modules/auth/pages/ResetPasswordPage'))
const UserProfilePage = lazy(() => import('../modules/auth/pages/UserProfilePage'))
const AccountSettingsPage = lazy(() => import('../modules/auth/pages/AccountSettingsPage'))

const ChatsWorkspacePage = lazy(() => import('../modules/chats/ChatsWorkspacePage'))
const ContactsPage = lazy(() => import('../modules/contacts/ContactsPage'))
const GroupsPage = lazy(() => import('../modules/groups/GroupsPage'))
const CallsPage = lazy(() => import('../modules/calls/CallsPage'))
const NotificationsPage = lazy(() => import('../modules/notifications/NotificationsPage'))
const PrivacyPage = lazy(() => import('../modules/privacy/PrivacyPage'))
const SettingsPage = lazy(() => import('../modules/settings/SettingsPage'))
const NotFoundPage = lazy(() => import('./NotFoundPage'))

function ProtectedWorkspace({ children }: { children: React.ReactNode }) {
  return (
    <ProtectedRoute>
      <AppShell>{children}</AppShell>
    </ProtectedRoute>
  )
}

export function AppRoutes() {
  return (
    <Suspense
      fallback={
        <div className="h-dvh w-full">
          <WorkspaceSkeleton />
        </div>
      }
    >
      <CallProvider>
        <Routes>
          <Route path="/" element={<Navigate to="/chats" replace />} />

        {/* Public Authentication Routes */}
        <Route
          path="/auth/sign-in"
          element={
            <PublicOnlyRoute>
              <SignInPage />
            </PublicOnlyRoute>
          }
        />
        <Route
          path="/auth/sign-up"
          element={
            <PublicOnlyRoute>
              <CreateAccountPage />
            </PublicOnlyRoute>
          }
        />
        <Route
          path="/auth/otp-login"
          element={
            <PublicOnlyRoute>
              <OtpLoginPage />
            </PublicOnlyRoute>
          }
        />
        <Route
          path="/auth/forgot-password"
          element={
            <PublicOnlyRoute>
              <ForgotPasswordPage />
            </PublicOnlyRoute>
          }
        />
        <Route
          path="/auth/verify-otp"
          element={
            <PublicOnlyRoute>
              <OtpVerificationPage />
            </PublicOnlyRoute>
          }
        />
        <Route
          path="/auth/reset-password"
          element={
            <RecoveryOnlyRoute>
              <ResetPasswordPage />
            </RecoveryOnlyRoute>
          }
        />

        {/* Protected Workspace Routes */}
        <Route
          path="/chats"
          element={
            <ProtectedWorkspace>
              <ChatsWorkspacePage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/contacts"
          element={
            <ProtectedWorkspace>
              <ContactsPage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/groups"
          element={
            <ProtectedWorkspace>
              <GroupsPage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/calls"
          element={
            <ProtectedWorkspace>
              <CallsPage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/notifications"
          element={
            <ProtectedWorkspace>
              <NotificationsPage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/privacy"
          element={
            <ProtectedWorkspace>
              <PrivacyPage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/settings"
          element={
            <ProtectedWorkspace>
              <SettingsPage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/profile"
          element={
            <ProtectedWorkspace>
              <UserProfilePage />
            </ProtectedWorkspace>
          }
        />
        <Route
          path="/account"
          element={
            <ProtectedWorkspace>
              <AccountSettingsPage />
            </ProtectedWorkspace>
          }
        />

        <Route
          path="*"
          element={
            <ProtectedWorkspace>
              <NotFoundPage />
            </ProtectedWorkspace>
          }
        />
        </Routes>
      </CallProvider>
    </Suspense>
  )
}
