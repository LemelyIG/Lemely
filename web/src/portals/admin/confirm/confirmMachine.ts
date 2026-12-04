import { ApiError } from "@/lib/api"
import { activeEnv, subscribeAdminEnv, type AdminEnv } from "@/lib/adminEnv"
import { registerUnsaved } from "@/lib/adminEnvSwitch"
import { referenceErrorCode } from "@/lib/adminReference"
import { sessionGeneration, subscribeToSession } from "@/lib/auth/storage"
import { elevationLeft } from "@/lib/elevation"

/*
 * The one confirmation every production release, rollback and restore goes
 * through (plan R16). A pure reducer holds the rules; the controller below
 * feeds it a clock, the page's visibility and the session, and makes the one
 * request when the reducer says so.
 *
 *   idle → reauth → reading → ready → window → sending → done | unknown | failed
 *                                                        cancelled (before sending)
 *
 * Time is `performance.now()`. Reading counts visible time only. The 10 s
 * window is cancelled, never sent late, when the page was hidden, a tick came
 * in more than 2 s late (a throttled tab), or the wall clock jumped more than
 * 2 s or backwards between ticks (`performance.now()` stops while the machine
 * sleeps; `Date.now()` does not).
 *
 * After production asks for a fresh sign-in, the same body is sent once more,
 * but only after the read lock and the window again (`resend`). A changed
 * preview never rides on that resend: it cancels.
 *
 * Asking to leave during the window holds it (`held`): nothing is sent while
 * the question is open, so its answer cannot change under the cursor. Leaving
 * cancels; staying starts a fresh 10 s window.
 */

export const READ_LOCK_MS = 3000
export const CANCEL_WINDOW_MS = 10_000
export const LATE_TICK_MS = 2000
export const MIN_WINDOW_ELEVATION_S = 30
const TICK_MS = 250

export type ConfirmOp = "release" | "rollback" | "restore"
export type CancelReason = "user" | "background" | "env" | "session" | "elevation" | "changed" | "left"
export type Answer = "elevation_required" | "lost" | "failed"

export type ConfirmState =
  | { phase: "idle" }
  | { phase: "reauth"; resend: boolean }
  | { phase: "reading"; unlockAt: number; hiddenAt: number | null; resend?: true }
  | { phase: "ready"; resend?: true }
  | { phase: "window"; sendAt: number; lastTick: number; lastWall: number; resend?: true }
  | { phase: "held"; resend?: true }
  | { phase: "sending"; attempt: 1 | 2; changed?: true }
  | { phase: "done"; result: unknown }
  | { phase: "unknown"; checking: boolean }
  | { phase: "failed"; error: unknown }
  | { phase: "cancelled"; reason: CancelReason }

export type ConfirmEvent =
  | { type: "open"; now: number; hidden?: boolean; elevation: number }
  | { type: "elevated"; now: number; hidden?: boolean }
  | { type: "tick"; now: number; wall: number; blocked: CancelReason | null; elevation: number }
  | { type: "hidden"; now: number }
  | { type: "visible"; now: number }
  | { type: "confirm"; now: number; wall: number; elevation: number }
  | { type: "hold"; now: number }
  | { type: "resume"; now: number; wall: number; elevation: number }
  | { type: "cancel"; reason: CancelReason }
  | { type: "changed"; now: number; hidden?: boolean }
  | { type: "answered"; outcome: "done"; result: unknown }
  | { type: "answered"; outcome: "lost" | "elevation_required" }
  | { type: "answered"; outcome: "failed"; error: unknown }
  | { type: "check" }
  | { type: "checked"; landed: boolean | null; result?: unknown }
  | { type: "dismiss" }

const reading = (now: number, hidden = false, resend = false): ConfirmState => ({
  phase: "reading",
  unlockAt: now + READ_LOCK_MS,
  hiddenAt: hidden ? now : null,
  ...(resend ? { resend: true as const } : {}),
})
const pending = (state: ConfirmState): boolean => beforeSend(state) && "resend" in state && state.resend === true
const cancelled = (reason: CancelReason): ConfirmState => ({ phase: "cancelled", reason })

/** True while nothing has been sent and the confirmation can still be called off. */
export function beforeSend(state: ConfirmState): boolean {
  return state.phase === "reauth" || state.phase === "reading" || state.phase === "ready" || state.phase === "window" || state.phase === "held"
}

/** A fresh 10 s cancel window from `now`, carrying a pending resend. */
function startWindow(event: { now: number; wall: number }, resend: boolean): ConfirmState {
  return {
    phase: "window",
    sendAt: event.now + CANCEL_WINDOW_MS,
    lastTick: event.now,
    lastWall: event.wall,
    ...(resend ? { resend: true as const } : {}),
  }
}

export function confirmReducer(state: ConfirmState, event: ConfirmEvent): ConfirmState {
  switch (event.type) {
    case "open":
      if (state.phase !== "idle" && state.phase !== "cancelled" && state.phase !== "failed") return state
      return event.elevation >= MIN_WINDOW_ELEVATION_S ? reading(event.now, event.hidden) : { phase: "reauth", resend: false }
    case "elevated":
      if (state.phase !== "reauth") return state
      return reading(event.now, event.hidden, state.resend)
    case "cancel":
      return beforeSend(state) ? cancelled(event.reason) : state
    case "changed":
      // A resend carries the body production refused for want of a sign-in; a new preview is not that body.
      if (pending(state) || state.phase === "window" || state.phase === "held") return cancelled("changed")
      // Out already: the body cannot change, but production may yet ask for it again.
      if (state.phase === "sending" && !state.changed) return { ...state, changed: true }
      return state.phase === "reading" || state.phase === "ready" ? reading(event.now, event.hidden) : state
    case "hidden":
      if (state.phase === "reading" && state.hiddenAt === null) return { ...state, hiddenAt: event.now }
      return state.phase === "window" || state.phase === "held" ? cancelled("background") : state
    case "visible":
      if (state.phase !== "reading" || state.hiddenAt === null) return state
      return { ...state, unlockAt: state.unlockAt + (event.now - state.hiddenAt), hiddenAt: null }
    case "tick":
      return tick(state, event)
    case "confirm":
      if (state.phase !== "ready") return state
      if (event.elevation < MIN_WINDOW_ELEVATION_S) return { phase: "reauth", resend: pending(state) }
      return startWindow(event, pending(state))
    case "hold":
      if (state.phase !== "window") return state
      return state.resend ? { phase: "held", resend: true } : { phase: "held" }
    case "resume":
      if (state.phase !== "held") return state
      if (event.elevation < MIN_WINDOW_ELEVATION_S) return { phase: "reauth", resend: pending(state) }
      return startWindow(event, pending(state))
    case "answered":
      if (state.phase !== "sending") return state
      if (event.outcome === "done") return { phase: "done", result: event.result }
      if (event.outcome === "lost") return { phase: "unknown", checking: false }
      if (event.outcome === "failed") return { phase: "failed", error: event.error }
      if (state.changed) return cancelled("changed")
      return state.attempt === 1 ? { phase: "reauth", resend: true } : { phase: "failed", error: "elevation_required" }
    case "check":
      return state.phase === "unknown" && !state.checking ? { phase: "unknown", checking: true } : state
    case "checked":
      if (state.phase !== "unknown" || !state.checking) return state
      if (event.landed === true) return { phase: "done", result: event.result }
      return event.landed === false ? { phase: "failed", error: "not_landed" } : { phase: "unknown", checking: false }
    case "dismiss":
      // An unanswered send may be closed too (not while checking): the screen stops waiting; history tells later.
      if (state.phase === "unknown") return state.checking ? state : { phase: "idle" }
      return state.phase === "done" || state.phase === "failed" || state.phase === "cancelled" ? { phase: "idle" } : state
  }
}

function tick(state: ConfirmState, event: Extract<ConfirmEvent, { type: "tick" }>): ConfirmState {
  if (!beforeSend(state)) return state
  if (event.blocked) return cancelled(event.blocked)
  if (state.phase === "reading") {
    if (state.hiddenAt !== null || event.now < state.unlockAt) return state
    return state.resend ? { phase: "ready", resend: true } : { phase: "ready" }
  }
  if (state.phase === "window") {
    const wallGap = event.wall - state.lastWall
    if (event.now - state.lastTick > LATE_TICK_MS || event.now - state.sendAt > LATE_TICK_MS) return cancelled("background")
    if (wallGap > LATE_TICK_MS || wallGap < 0) return cancelled("background")
    if (event.elevation <= 0) return cancelled("elevation")
    if (event.now >= state.sendAt) return { phase: "sending", attempt: state.resend ? 2 : 1 }
    return { ...state, lastTick: event.now, lastWall: event.wall }
  }
  return state
}

/** How a failed commit or rollback request ends: re-ask, unknown, or refused. */
export function classifyFailure(err: unknown): Answer {
  if (!(err instanceof ApiError)) return "lost"
  if (err.status === 403 && referenceErrorCode(err) === "elevation_required") return "elevation_required"
  return err.status === 0 || err.status >= 500 ? "lost" : "failed"
}

export interface CheckResult<T> {
  /** true: it landed; false: it did not; null: still cannot tell. */
  landed: boolean | null
  result?: T
}

export interface ConfirmDeps<T> {
  /**
   * Sends the request. Called once per confirmation, and once more with the same
   * body after a fresh sign-in. `signal` aborts when the screen stops (route change, unmount).
   */
  submit(signal: AbortSignal): Promise<T>
  /** "Check again" after a lost answer. */
  check(): Promise<CheckResult<T>>
  env?: AdminEnv
  now?: () => number
  /** The wall clock, to catch a machine that slept through the window. */
  wall?: () => number
  elevation?: () => number
  blocked?: () => CancelReason | null
}

export interface ConfirmSnapshot {
  state: ConfirmState
  now: number
}

export interface ConfirmController {
  /** The environment this confirmation writes to. */
  readonly env: AdminEnv
  getSnapshot(): ConfirmSnapshot
  subscribe(listener: () => void): () => void
  open(): void
  confirm(): void
  /** The leave question opened in the window: stop the countdown, send nothing. */
  hold(): void
  /** The admin stayed: a fresh 10 s window. */
  resume(): void
  cancel(reason?: CancelReason): void
  changed(): void
  beginReauth(): symbol | null
  elevated(attempt: symbol): void
  check(): void
  dismiss(): void
  /** Listens to the page, the session and the environment switch. */
  start(): void
  /** Stops listening; a confirmation not yet sent is cancelled (route change). */
  stop(): void
}

export function createConfirmController<T>(deps: ConfirmDeps<T>): ConfirmController {
  const env = deps.env ?? "production"
  const now = deps.now ?? (() => performance.now())
  const elevation = deps.elevation ?? (() => elevationLeft(env))
  const wall = deps.wall ?? (() => Date.now())
  let generation = sessionGeneration(env)
  const blocked =
    deps.blocked ??
    ((): CancelReason | null => {
      if (activeEnv() !== env) return "env"
      return sessionGeneration(env) === generation ? null : "session"
    })

  let snapshot: ConfirmSnapshot = { state: { phase: "idle" }, now: now() }
  const listeners = new Set<() => void>()
  let timer: ReturnType<typeof setInterval> | null = null
  let detach: (() => void) | null = null
  let sent: AbortController | null = null

  let reauthAttempt: symbol | null = null

  const ticking = (state: ConfirmState) => beforeSend(state)

  function dispatch(event: ConfirmEvent): void {
    const prev = snapshot.state
    const next = confirmReducer(prev, event)
    if (next.phase !== "reauth") reauthAttempt = null
    const at = "now" in event ? event.now : now()
    if (next === prev && at === snapshot.now) return
    snapshot = { state: next, now: at }
    if (ticking(next) && timer === null) timer = setInterval(tickNow, TICK_MS)
    if (!ticking(next) && timer !== null) {
      clearInterval(timer)
      timer = null
    }
    if (prev.phase !== "sending" && next.phase === "sending") send()
    listeners.forEach((listener) => listener())
  }

  function send(): void {
    sent = new AbortController()
    deps.submit(sent.signal).then(
      (result) => dispatch({ type: "answered", outcome: "done", result }),
      (err: unknown) => {
        const answer = classifyFailure(err)
        dispatch(answer === "failed" ? { type: "answered", outcome: "failed", error: err } : { type: "answered", outcome: answer })
      },
    )
  }

  function tickNow(): void {
    dispatch({ type: "tick", now: now(), wall: wall(), blocked: blocked(), elevation: elevation() })
  }

  const hidden = () => typeof document !== "undefined" && document.visibilityState === "hidden"

  return {
    env,
    getSnapshot: () => snapshot,
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    open() {
      if (snapshot.state.phase === "idle" || snapshot.state.phase === "cancelled" || snapshot.state.phase === "failed") {
        generation = sessionGeneration(env)
      }
      dispatch({ type: "open", now: now(), elevation: elevation(), hidden: hidden() })
      tickNow()
    },
    confirm: () => dispatch({ type: "confirm", now: now(), wall: wall(), elevation: elevation() }),
    hold: () => dispatch({ type: "hold", now: now() }),
    resume: () => dispatch({ type: "resume", now: now(), wall: wall(), elevation: elevation() }),
    cancel: (reason = "user") => dispatch({ type: "cancel", reason }),
    changed: () => dispatch({ type: "changed", now: now(), hidden: hidden() }),
    beginReauth() {
      if (snapshot.state.phase !== "reauth") return null
      reauthAttempt = Symbol("reauth attempt")
      return reauthAttempt
    },
    elevated(attempt) {
      if (snapshot.state.phase !== "reauth" || reauthAttempt !== attempt) return
      dispatch({ type: "elevated", now: now(), hidden: hidden() })
      tickNow()
    },
    check() {
      if (snapshot.state.phase !== "unknown" || snapshot.state.checking) return
      dispatch({ type: "check" })
      deps.check().then(
        (checked) => dispatch({ type: "checked", landed: checked.landed, result: checked.result }),
        () => dispatch({ type: "checked", landed: null }),
      )
    },
    dismiss: () => dispatch({ type: "dismiss" }),
    start() {
      if (detach) return
      const onVisibility = () => dispatch({ type: hidden() ? "hidden" : "visible", now: now() })
      const onPageHide = () => dispatch({ type: "cancel", reason: "left" })
      const offs = [
        subscribeAdminEnv(tickNow),
        subscribeToSession(tickNow),
        // A switch is refused while the window runs and while the request is out.
        registerUnsaved(() => ["window", "held", "sending"].includes(snapshot.state.phase)),
      ]
      if (typeof document !== "undefined") document.addEventListener("visibilitychange", onVisibility)
      if (typeof window !== "undefined") window.addEventListener("pagehide", onPageHide)
      detach = () => {
        offs.forEach((off) => off())
        if (typeof document !== "undefined") document.removeEventListener("visibilitychange", onVisibility)
        if (typeof window !== "undefined") window.removeEventListener("pagehide", onPageHide)
      }
    },
    stop() {
      dispatch({ type: "cancel", reason: "left" })
      sent?.abort(new DOMException("The screen closed", "AbortError"))
      sent = null
      detach?.()
      detach = null
      if (timer !== null) clearInterval(timer)
      timer = null
    },
  }
}
