import { BrowserRouter } from 'react-router'
import { ErrorBoundary } from '../components/feedback/ErrorBoundary'
import { ToastViewport } from '../components/ui'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import { E2eeProvider } from '../modules/e2ee/E2eeContext'
import { AppRoutes } from './routes'

export function App() {
  return (
    <ErrorBoundary>
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider>
            <E2eeProvider>
              <BrowserRouter>
                <AppRoutes />
              </BrowserRouter>
              <ToastViewport />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>
    </ErrorBoundary>
  )
}
