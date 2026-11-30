import { hashKey, notifyManager, type QueryClient, type QueryKey } from "@tanstack/react-query"

/** Which control takes focus once the row has swapped state: Reshare after an unshare, the row's open button after a reshare. */
export type HandoffTarget = "reshare" | "open"

export interface FocusHandoff {
  /**
   * Remember that this row's `target` control should take focus when it mounts. `refetching` says whether the
   * refetch that brings the replacement is in flight right now (see `refetching()`); when it is not, nothing is
   * coming and the request is not kept.
   */
  request(attemptId: string, target: HandoffTarget, refetching: boolean): void
  /**
   * The refetch has landed and the commit that renders it has run: whatever it brought has already claimed
   * focus, so a request still pending was not answered by a swap and is dropped. Call it from a passive effect.
   */
  settled(): void
  /** Drop the pending request: this row's alone when `attemptId` is given (another row's is left), any otherwise. */
  cancel(attemptId?: string): void
  /** A ref callback for the control that would receive focus. Safe to create on every render. */
  claim(attemptId: string, target: HandoffTarget): (el: HTMLElement | null) => void
}

/**
 * Keyboard focus across a row that changes shape under it.
 *
 * Unshare and Reshare swap which controls a row renders, so the button the user just pressed unmounts and
 * the browser drops focus to `<body>`. The mutation's success handler `request`s the replacement; the
 * replacement's ref callback `claim`s it as it mounts. No DOM query and no timer: a ref only fires once its
 * element exists, which is exactly when focus can move.
 *
 * A request is spent on its first matching claim (a re-render re-attaches refs, which must not refocus),
 * and dropped if focus is already on something other than `<body>`: the user has moved on, so a late
 * refetch must not pull them back.
 *
 * A request must also not outlive the one refetch it waits for, or an unrelated later render of that control
 * (a window-focus refetch, a filter that brings the row back, any re-render re-attaching refs) would take
 * focus from a user who has since left it on `<body>`. It is dropped when:
 *  - no refetch is in flight at `request` time (an inactive or already-settled query: nothing is coming);
 *  - `settled()` runs, which the owner calls from the commit effect for the refetch's end;
 *  - the requesting control unmounts without a replacement (`cancel`);
 *  - a newer request supersedes it.
 *
 * Why `settled()` is an effect and not a promise. The row swaps in the commit that renders the refetched data.
 * That commit lands after the fetch resolves (react-query tells its observers through its own scheduler, and
 * React renders after that), so a promise reaction that dropped the request on resolve could run before the
 * swap's ref and silently cancel the focus the swap was owed. A commit effect cannot: React runs a commit's
 * ref callbacks in the layout phase and its passive effects after, so if that commit swapped the row the
 * replacement has already claimed focus by the time `settled()` runs, and if it did not, the request goes.
 */
export function createFocusHandoff(): FocusHandoff {
  let pending: { attemptId: string; target: HandoffTarget } | null = null
  return {
    request(attemptId, target, refetching) {
      pending = refetching ? { attemptId, target } : null
    },
    settled() {
      pending = null
    },
    cancel(attemptId) {
      if (attemptId === undefined || pending?.attemptId === attemptId) pending = null
    },
    claim(attemptId, target) {
      return (el) => {
        if (!el || !pending || pending.attemptId !== attemptId || pending.target !== target) return
        pending = null
        const doc = el.ownerDocument
        if (doc.activeElement && doc.activeElement !== doc.body) return
        el.focus()
      }
    },
  }
}

/*
 * The exam query the rows come from, watched read-only. `invalidateQueries` is not used here: the share
 * mutations already invalidated `["teacher", "class", classId]` and started the refetch, and a second
 * invalidation would be a second fetch whenever the first had already finished. Everything below only reads
 * the query cache, and only the one query at exactly `queryKey`: the class prefix also covers the exam list,
 * the class detail and analytics, and an exam key is itself a prefix of its per-question answer queries, so a
 * prefix filter would let an unrelated query's failure or slowness decide this row's focus.
 */

const find = (queryClient: QueryClient, queryKey: QueryKey) => queryClient.getQueryCache().find({ queryKey, exact: true })

/** Is that exact query, with a screen observing it, fetching right now? An inactive query's refetch brings nothing to render. */
export function refetching(queryClient: QueryClient, queryKey: QueryKey): boolean {
  const query = find(queryClient, queryKey)
  return query !== undefined && query.getObserversCount() > 0 && query.state.fetchStatus !== "idle"
}

/**
 * `idle:` or `busy:` plus how many times the query has succeeded and failed. The counts move on every settle,
 * including a success that returned identical data (structural sharing keeps the data object, so `data` alone
 * would not change) and a failure, and, unlike `dataUpdatedAt`, never repeat within one millisecond.
 * Read from the same query state `useQuery`'s result is built from, so a render that sees it idle sees the data
 * that fetch brought.
 */
export function fetchFingerprint(queryClient: QueryClient, queryKey: QueryKey): string {
  const state = find(queryClient, queryKey)?.state
  if (!state) return "idle:0:0"
  return `${state.fetchStatus === "idle" ? "idle" : "busy"}:${state.dataUpdateCount}:${state.errorUpdateCount}`
}

/** The `subscribe` half of a `useSyncExternalStore` over `fetchFingerprint`: tells `onChange` when that exact query's state moves. */
export function subscribeToExamFetches(queryClient: QueryClient, queryKey: QueryKey, onChange: () => void): () => void {
  const hash = hashKey(queryKey)
  // Batched like react-query's own hooks, so this wakes React in the same flush as the observers' notifications.
  const notify = notifyManager.batchCalls(onChange)
  return queryClient.getQueryCache().subscribe((event) => {
    if (event.query.queryHash === hash) notify()
  })
}

/*
 * The glue between the handoff and the exam query, as plain functions so a test can run it against a real
 * query client: the owning component only calls these from its mutation callbacks and effects.
 */

/** Has that fetch ended? True for any fingerprint `fetchFingerprint` writes as `idle:`. */
export function fetchSettled(fingerprint: string): boolean {
  return fingerprint.startsWith("idle:")
}

/** The owner's commit effect, for each fingerprint it sees: once the fetch has ended, drop what it did not answer. */
export function settleOnIdle(handoff: FocusHandoff, fingerprint: string): void {
  if (fetchSettled(fingerprint)) handoff.settled()
}

/** A mutation's success handler: ask for focus on the replacement, kept only while the exam query is mid-refetch. */
export function armHandoff(
  handoff: FocusHandoff,
  queryClient: QueryClient,
  examQueryKey: QueryKey,
  attemptId: string,
  target: HandoffTarget,
): void {
  handoff.request(attemptId, target, refetching(queryClient, examQueryKey))
}

/** An effect for the control that asked: its cleanup, run on unmount, abandons that row's request. */
export function cancelOnUnmount(handoff: FocusHandoff, attemptId: string): () => void {
  return () => handoff.cancel(attemptId)
}
