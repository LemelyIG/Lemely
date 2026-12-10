import type { MarkingProgress, MarkingStreamFrame } from "@/lib/markingTypes"

/*
 * Follow one paper's marking progress to a terminal state.
 *
 * The SSE stream is DB-backed, so a reconnect can land on any Cloud Run instance. The
 * server closes it itself every 240 s with a `reconnect` frame (Cloud Run's 300 s
 * request limit); that is not a failure. Two real failures in a row (a thrown stream, a
 * stream that ends with neither a terminal frame nor `reconnect`, or a connection that
 * never says anything) switch to polling the JSON route. A polling error is reported once
 * and ends the follow: the screen shows "Couldn't check status" with Try again, which
 * starts a new follow.
 *
 * Around that core:
 *  - Retries back off: a failed stream waits `streamRetryMs`, doubling per failure, before it
 *    reopens, and polling slows from `pollMs` towards `pollMaxMs` while nothing changes.
 *  - A reconnect starts with a snapshot of where the paper is now. A snapshot that repeats the
 *    last one delivered is dropped, so `onProgress` hears about changes only.
 *  - A snapshot that goes backwards (fewer questions done, or an earlier status) is dropped.
 *    It can only be late: a poll that raced the stream, or a frame from a connection the
 *    follower has already replaced. A terminal snapshot is never dropped.
 *  - A connection that stays silent for `heartbeatTimeoutMs` is replaced. Silence on a
 *    connection that has already spoken is just a stale socket and costs nothing; a
 *    connection that never spoke counts as a failure. The server pings every 15 s, but
 *    `streamActivity` drops SSE comments, so the watchdog is fed by data frames only: a quiet
 *    but healthy run is replaced every `heartbeatTimeoutMs` and its fresh snapshot is
 *    de-duplicated, which is cheap and invisible.
 *  - While the tab is hidden nothing runs: the stream is closed, polling stops, no timer is
 *    armed. When the tab shows again the follower reopens the stream (a clean slate for the
 *    failure count), whose first frame brings the screen up to date.
 *  - Aborting the signal (unmount) closes the stream, clears every timer and listener, and
 *    drops anything that is still in flight.
 */

/** Where "is the tab hidden" comes from. Injectable so the follower runs without a DOM. */
export interface VisibilitySource {
  isHidden: () => boolean
  /** Call `listener` on every change; returns the way to stop. */
  subscribe: (listener: () => void) => () => void
}

export interface FollowDeps {
  stream: (signal: AbortSignal) => AsyncGenerator<MarkingStreamFrame>
  poll: () => Promise<MarkingProgress>
  sleep: (ms: number, signal: AbortSignal) => Promise<void>
  onProgress: (progress: MarkingProgress) => void
  onError: (error: unknown) => void
  /** First polling interval. Default 4 s. */
  pollMs?: number
  /** Failures in a row before the stream is abandoned for polling. Default 2. */
  maxStreamFailures?: number
  /** Longest polling interval once it has backed off. Default 15 s. */
  pollMaxMs?: number
  /** Wait before reopening a failed stream; doubles per consecutive failure. Default 1 s. */
  streamRetryMs?: number
  /** Silence after which an open stream is replaced. Default 45 s (three server pings). */
  heartbeatTimeoutMs?: number
  /** The timer behind the silence limit. Default `abortableSleep`. */
  idleWait?: (ms: number, signal: AbortSignal) => Promise<void>
  /** Page visibility. Default: the document's, when there is one. `null` never pauses. */
  visibility?: VisibilitySource | null
}

export type FollowOutcome = "terminal" | "aborted" | "error"

const DEFAULT_POLL_MS = 4000
const DEFAULT_POLL_MAX_MS = 15_000
const DEFAULT_STREAM_RETRY_MS = 1000
const DEFAULT_HEARTBEAT_TIMEOUT_MS = 45_000
const POLL_BACKOFF = 1.5

export function isTerminal(progress: MarkingProgress): boolean {
  // A refused paper is over the moment it is refused, even if its status is not written yet: the
  // follower must stop there, never reconnect, poll on or spin.
  return progress.status === "complete" || progress.status === "failed" || progress.lost || progress.stage === "refused"
}

function isAbort(error: unknown): boolean {
  return typeof error === "object" && error !== null && (error as { name?: unknown }).name === "AbortError"
}

export function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException("Aborted", "AbortError"))
      return
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new DOMException("Aborted", "AbortError"))
    }
    signal.addEventListener("abort", onAbort, { once: true })
  })
}

/** The page's own visibility, or null where there is no document (tests, workers). */
export function documentVisibility(): VisibilitySource | null {
  if (typeof document === "undefined") return null
  return {
    isHidden: () => document.visibilityState === "hidden",
    subscribe: (listener) => {
      document.addEventListener("visibilitychange", listener)
      return () => document.removeEventListener("visibilitychange", listener)
    },
  }
}

const noop = () => undefined

/** Pending forever: what a cancelled timer resolves to, so it can never win a race. */
const NEVER = new Promise<never>(noop)

// Progress only moves forward: pending, then processing, then a terminal state.
const statusRank = (progress: MarkingProgress): number => (progress.status === "pending" ? 0 : 1)

function isOlder(next: MarkingProgress, last: MarkingProgress): boolean {
  const nextRank = statusRank(next)
  const lastRank = statusRank(last)
  return nextRank < lastRank || (nextRank === lastRank && next.done < last.done)
}

type AttemptEnd = "terminal" | "reconnect" | "failed" | "paused" | "aborted"

export async function followProgress(deps: FollowDeps, signal: AbortSignal): Promise<FollowOutcome> {
  const pollBase = deps.pollMs ?? DEFAULT_POLL_MS
  const pollMax = Math.max(pollBase, deps.pollMaxMs ?? DEFAULT_POLL_MAX_MS)
  const maxFailures = deps.maxStreamFailures ?? 2
  const retryBase = deps.streamRetryMs ?? DEFAULT_STREAM_RETRY_MS
  const idleMs = deps.heartbeatTimeoutMs ?? DEFAULT_HEARTBEAT_TIMEOUT_MS
  const idleWait = deps.idleWait ?? abortableSleep
  const visibility = deps.visibility === undefined ? documentVisibility() : deps.visibility

  // `wakers` cut short whatever is running when the tab hides; `resumers` end the wait for it to show.
  const wakers = new Set<() => void>()
  const resumers = new Set<() => void>()
  const unsubscribe = visibility
    ? visibility.subscribe(() => {
        for (const fn of [...(visibility.isHidden() ? wakers : resumers)]) fn()
      })
    : noop
  const hidden = (): boolean => visibility?.isHidden() ?? false

  let last: MarkingProgress | null = null
  let lastKey = ""

  /** Hand a snapshot on unless it repeats the last or goes backwards. True when it was handed on. */
  function accept(progress: MarkingProgress): boolean {
    const key = JSON.stringify(progress)
    if (key === lastKey) return false
    if (last && !isTerminal(progress) && isOlder(progress, last)) return false
    last = progress
    lastKey = key
    deps.onProgress(progress)
    return true
  }

  /** One unit of work (a connection, a wait) that ends when the follow is aborted or the tab hides. */
  function scoped() {
    const controller = new AbortController()
    const wake = () => controller.abort()
    if (signal.aborted) {
      controller.abort()
    } else {
      signal.addEventListener("abort", wake, { once: true })
      wakers.add(wake)
    }
    const gone = new Promise<"gone">((resolve) => {
      if (controller.signal.aborted) resolve("gone")
      else controller.signal.addEventListener("abort", () => resolve("gone"), { once: true })
    })
    return {
      signal: controller.signal,
      gone,
      dispose() {
        signal.removeEventListener("abort", wake)
        wakers.delete(wake)
        controller.abort()
      },
    }
  }

  async function attempt(): Promise<{ end: AttemptEnd; progressed: boolean }> {
    const scope = scoped()
    let iterator: AsyncGenerator<MarkingStreamFrame> | undefined
    let progressed = false
    let received = 0
    const stopped = (): AttemptEnd => (signal.aborted ? "aborted" : "paused")
    try {
      iterator = deps.stream(scope.signal)
      for (;;) {
        const next = iterator.next()
        next.catch(noop) // if it loses the race below it may still reject later
        const idleController = new AbortController()
        const idle = idleWait(idleMs, idleController.signal).then(
          () => "idle" as const,
          () => NEVER,
        )
        let step: IteratorResult<MarkingStreamFrame> | "idle" | "gone"
        try {
          step = await Promise.race([next, idle, scope.gone])
        } finally {
          idleController.abort()
        }
        // Anything that lands after the follow was aborted or this connection was dropped is stale.
        if (signal.aborted || scope.signal.aborted) return { end: stopped(), progressed }
        if (step === "gone") return { end: stopped(), progressed }
        if (step === "idle") return { end: received > 0 ? "reconnect" : "failed", progressed }
        if (step.done) return { end: "failed", progressed }
        received += 1
        const frame = step.value
        if (frame.type === "reconnect") return { end: "reconnect", progressed }
        if (frame.type === "progress") {
          progressed = true
          accept(frame.progress)
          if (isTerminal(frame.progress)) return { end: "terminal", progressed }
        }
      }
    } catch {
      if (signal.aborted) return { end: "aborted", progressed }
      if (scope.signal.aborted) return { end: "paused", progressed }
      return { end: "failed", progressed }
    } finally {
      scope.dispose()
      if (iterator) void Promise.resolve(iterator.return?.(undefined)).catch(noop)
    }
  }

  /** Wait `ms`, or less if the follow is aborted or the tab hides. */
  async function nap(ms: number): Promise<void> {
    const scope = scoped()
    try {
      await Promise.race([deps.sleep(ms, scope.signal), scope.gone])
    } catch (error) {
      if (!scope.signal.aborted) throw error // a sleep that failed for its own reasons
    } finally {
      scope.dispose()
    }
  }

  function waitVisible(): Promise<void> {
    return new Promise<void>((resolve) => {
      if (signal.aborted || !hidden()) {
        resolve()
        return
      }
      const release = () => {
        signal.removeEventListener("abort", release)
        resumers.delete(release)
        resolve()
      }
      resumers.add(release)
      signal.addEventListener("abort", release, { once: true })
    })
  }

  let failures = 0
  let idleReconnects = 0 // consecutive `reconnect` ends that carried no new progress
  let pollDelay = pollBase
  try {
    for (;;) {
      if (signal.aborted) return "aborted"

      if (hidden()) {
        await waitVisible()
        failures = 0
        pollDelay = pollBase
        continue
      }

      if (failures < maxFailures) {
        const { end, progressed } = await attempt()
        if (progressed) {
          failures = 0
          idleReconnects = 0
        }
        if (end === "terminal") return "terminal"
        if (end === "aborted") return "aborted"
        if (end === "failed") {
          failures += 1
          if (failures < maxFailures) await nap(retryBase * 2 ** (failures - 1))
        } else if (end === "reconnect" && !progressed) {
          // A server that keeps saying "reconnect" without news would be hit in a tight loop.
          idleReconnects += 1
          await nap(Math.min(retryBase * 2 ** (idleReconnects - 1), pollMax))
        }
        continue
      }

      let progress: MarkingProgress
      try {
        progress = await deps.poll()
      } catch (error) {
        if (signal.aborted || isAbort(error)) return "aborted"
        deps.onError(error)
        return "error"
      }
      if (signal.aborted) return "aborted"
      const changed = accept(progress)
      if (isTerminal(progress)) return "terminal"
      pollDelay = changed ? pollBase : Math.min(Math.round(pollDelay * POLL_BACKOFF), pollMax)
      await nap(pollDelay)
    }
  } catch (error) {
    if (signal.aborted) return "aborted"
    deps.onError(error)
    return "error"
  } finally {
    unsubscribe()
  }
}
