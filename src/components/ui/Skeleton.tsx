import { cn } from '../../utils/cn'

export interface SkeletonProps {
  className?: string
}

export function Skeleton({ className }: SkeletonProps) {
  return (
    <div
      aria-hidden="true"
      className={cn(
        'skeleton-shimmer rounded-[var(--radius-sm)] bg-subtle',
        className,
      )}
    />
  )
}

export function ListRowSkeleton({ showAvatar = true }: { showAvatar?: boolean }) {
  return (
    <div aria-hidden="true" className="flex items-center gap-3 px-4 py-3 border-b border-hairline">
      {showAvatar && <Skeleton className="h-10 w-10 rounded-full shrink-0" />}
      <div className="flex-1 space-y-2">
        <div className="flex items-center justify-between gap-4">
          <Skeleton className="h-3.5 w-32" />
          <Skeleton className="h-3 w-10" />
        </div>
        <Skeleton className="h-3 w-48" />
      </div>
    </div>
  )
}

export function WorkspaceSkeleton() {
  return (
    <div role="status" aria-label="Loading workspace" className="flex h-full flex-col bg-surface">
      <div className="border-b border-hairline px-6 py-4 flex items-center justify-between">
        <div className="space-y-2">
          <Skeleton className="h-4 w-44" />
          <Skeleton className="h-3 w-64" />
        </div>
        <Skeleton className="h-8 w-24 rounded-[var(--radius-md)]" />
      </div>
      <div className="p-6 space-y-4">
        <ListRowSkeleton />
        <ListRowSkeleton />
        <ListRowSkeleton />
      </div>
      <span className="sr-only">Loading workspace content</span>
    </div>
  )
}
