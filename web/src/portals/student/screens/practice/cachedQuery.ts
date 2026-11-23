import type { QueryStateQuery } from "@/components/ui/query-state"

/**
 * Hands `<QueryState>` a query that only reports `"error"` when there is
 * nothing cached to show.
 *
 * react-query sets `status: "error"` on any failed fetch, including a
 * background refetch of data it already holds. `<QueryState>` renders the error
 * branch for that status, so a poll that drops mid-result (the result screen
 * polls every 4s while marking) or an invalidation that fails mid-run would
 * replace a loaded screen with a failure panel. The student is looking at
 * their marks or their half-answered set: the cached copy is still true, so it
 * stays up. A first-load failure has no data, stays `"error"`, and gets the
 * kit's panel with its retry.
 *
 * Builds a plain object from the five fields the kit reads rather than
 * spreading the query result, which would defeat react-query's tracked-props
 * re-render optimisation.
 */
export function keepCachedContent<T>(query: QueryStateQuery<T>): QueryStateQuery<T> {
  return {
    status: query.status === "error" && query.data !== undefined ? "success" : query.status,
    data: query.data,
    error: query.error,
    refetch: query.refetch,
    fetchStatus: query.fetchStatus,
  }
}
