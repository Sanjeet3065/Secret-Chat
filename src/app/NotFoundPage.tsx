import { Compass } from 'lucide-react'
import { useNavigate } from 'react-router'
import { Button, EmptyState } from '../components/ui'

export default function NotFoundPage() {
  const navigate = useNavigate()

  return (
    <section
      aria-labelledby="not-found-heading"
      className="flex h-full items-center justify-center bg-surface p-6"
    >
      <div className="max-w-md text-center">
        <h1 id="not-found-heading" className="sr-only">
          Page not found
        </h1>
        <EmptyState
          icon={<Compass className="h-6 w-6" />}
          title="Destination not found"
          description="The requested workspace view does not exist or has moved."
          action={
            <Button variant="primary" onClick={() => navigate('/chats')}>
              Return to chats
            </Button>
          }
        />
      </div>
    </section>
  )
}
