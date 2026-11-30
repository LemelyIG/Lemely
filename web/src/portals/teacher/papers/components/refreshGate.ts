import type { QueryStateQuery } from "@/components/ui/query-state"

/**
 * A failed refresh must not replace marks the teacher is already looking at with an error card. When the
 * query errored but still holds data, the gate is shown as a success (the cached data stays on screen) and
 * `refreshFailed` says to draw a RefreshNotice with a retry beside it. A first load that fails has no data, so
 * it reaches the gate's own error state untouched. Every pane of the exam screen reads its query through this.
 */
export function refreshGate<T>(query: QueryStateQuery<T>): { refreshFailed: boolean; displayQuery: QueryStateQuery<T> } {
  const refreshFailed = query.status === "error" && query.data !== undefined
  return { refreshFailed, displayQuery: refreshFailed ? { ...query, status: "success" } : query }
}
