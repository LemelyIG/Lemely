/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Button } from "@/components/ui/button"
import { QueryState, type QueryStateProps } from "@/components/ui/query-state"

/**
 * A query's states, except that a refresh which fails after data arrived keeps
 * that data on screen with a note: an open edit, and the place in the list,
 * outlive a failed background read.
 */
export function Kept<T>(props: QueryStateProps<T>) {
  const { query, isEmpty, empty, children } = props
  if (query.status !== "error" || query.data === undefined) return <QueryState {...props} />
  const data = query.data
  return (
    <>
      <div role="alert" className="mx-4 mb-3 flex flex-wrap items-center gap-3 rounded-inner bg-surface-container-highest px-3.5 py-2.5 text-body-sm text-on-surface">
        <span className="min-w-0 flex-1">We couldn't refresh this, so it may be out of date.</span>
        <Button variant="secondary" size="sm" loading={query.fetchStatus === "fetching"} onClick={() => void query.refetch()}>
          Try again
        </Button>
      </div>
      {isEmpty?.(data) ? empty : children(data)}
    </>
  )
}
