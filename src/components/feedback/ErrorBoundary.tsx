import { Component, type ReactNode } from 'react'
import { ErrorState } from '../ui/ErrorState'

interface ErrorBoundaryProps {
  children: ReactNode
}

interface ErrorBoundaryState {
  hasError: boolean
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false }

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true }
  }

  componentDidCatch() {
    // Future observability hooks attach here without logging sensitive content.
  }

  private handleReset = () => {
    this.setState({ hasError: false })
  }

  render() {
    if (this.state.hasError) {
      return (
        <main className="min-h-screen flex items-center justify-center bg-canvas p-6">
          <div className="w-full max-w-md rounded-[var(--radius-lg)] border border-hairline bg-surface shadow-[var(--shadow-sm)]">
            <ErrorState
              title="Something interrupted this view"
              message="An unexpected interface error occurred. Resetting the view keeps your local preferences intact."
              onRetry={this.handleReset}
              retryLabel="Reload workspace"
            />
          </div>
        </main>
      )
    }

    return this.props.children
  }
}
