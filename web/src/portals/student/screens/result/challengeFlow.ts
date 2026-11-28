import { ApiError } from "@/lib/api"
import { challengeRefusal } from "@/lib/paperResultApi"
import type { ChallengeInput, PaperResult } from "@/lib/paperResultTypes"
import { QUERY_RATE_LIMITED } from "@/lib/queryFailure"
import { studentSaveFailureMessage } from "@/lib/studentOutcome"
import type { WinRow } from "./resultModel"

/*
 * The challenge flow's decisions (lane L7, S1). What is open, which dialog is up, what a failed send
 * says and where focus lands afterwards all live here as pure functions, so the components render and
 * decide nothing. The send is a mutation: one at a time, a failure is surfaced and never swallowed, and
 * success writes the fresh result to the cache and schedules a refresh.
 */

/** Where focus goes when the dialog that is up closes. A button that is about to change cannot hold it. */
export interface FocusDest {
  rowId: string
  prefer: "trigger" | "row"
}

/**
 * A send that may still commit and could not be found. The draft rides along so a dismissed sheet can
 * reopen with it. The only action offered is Try again, which asks the paper first and posts at most once.
 */
export interface Unresolved {
  rowId: string
  reason: string
  ticked: boolean
  message: string
}

export interface FlowState {
  openId: string | null
  confirmId: string | null
  sheetId: string | null
  selfReviewId: string | null
  error: string | null
  focus: FocusDest | null
  /** A send failed in a way that may have committed, and the paper is being asked what it holds. */
  checking: boolean
  /** Sends that may still land, by answer. Outlives the sheet; ends when the answer resolves one way or the other. */
  unresolved: Record<string, Unresolved>
}

export const INITIAL_FLOW: FlowState = {
  openId: null,
  confirmId: null,
  sheetId: null,
  selfReviewId: null,
  error: null,
  focus: null,
  checking: false,
  unresolved: {},
}

export type FlowEvent =
  | { type: "toggle"; rowId: string }
  | { type: "challenge"; row: WinRow }
  | { type: "keep" }
  | { type: "sure" }
  | { type: "cancel" }
  | { type: "sending" }
  | { type: "checking" }
  | { type: "sent"; rowId: string }
  | { type: "refused"; rowId: string }
  | { type: "failed"; message: string; rowId?: string }
  | ({ type: "unconfirmed" } & Unresolved)
  | { type: "selfReview"; rowId: string }
  | { type: "selfReviewClosed" }
  | { type: "prune"; rowIds: string[]; challengeIds: string[] }

export function flowReducer(state: FlowState, event: FlowEvent): FlowState {
  switch (event.type) {
    case "toggle":
      return { ...state, openId: state.openId === event.rowId ? null : event.rowId }
    case "challenge": {
      if (event.row.action.kind !== "challenge") return state
      const focus: FocusDest = { rowId: event.row.id, prefer: "trigger" }
      const held = state.unresolved[event.row.id]
      if (held) return { ...state, confirmId: null, sheetId: event.row.id, error: held.message, focus }
      return event.row.action.confirm
        ? { ...state, confirmId: event.row.id, sheetId: null, error: null, focus }
        : { ...state, confirmId: null, sheetId: event.row.id, error: null, focus }
    }
    case "keep":
      return { ...state, confirmId: null }
    case "sure":
      return state.confirmId === null ? state : { ...state, sheetId: state.confirmId, confirmId: null }
    case "cancel":
      return { ...state, confirmId: null, sheetId: null, error: null, checking: false }
    case "sending":
      return { ...state, error: null }
    case "checking":
      return { ...state, checking: true }
    case "sent":
    case "refused": {
      const { [event.rowId]: _settled, ...unresolved } = state.unresolved
      return {
        ...state,
        confirmId: null,
        sheetId: null,
        error: null,
        checking: false,
        unresolved,
        focus: { rowId: event.rowId, prefer: "row" },
      }
    }
    case "failed": {
      // A definite no on a held answer settles it: the draft is editable again.
      if (event.rowId === undefined || !(event.rowId in state.unresolved)) return { ...state, error: event.message, checking: false }
      const { [event.rowId]: _settled, ...unresolved } = state.unresolved
      return { ...state, error: event.message, checking: false, unresolved }
    }
    case "unconfirmed": {
      const { type: _type, ...held } = event
      return { ...state, error: event.message, checking: false, unresolved: { ...state.unresolved, [event.rowId]: held } }
    }
    case "selfReview":
      return { ...state, selfReviewId: event.rowId, focus: { rowId: event.rowId, prefer: "trigger" } }
    case "selfReviewClosed":
      return { ...state, selfReviewId: null }
    case "prune": {
      const rows = new Set(event.rowIds)
      const challengeable = new Set(event.challengeIds)
      const unresolvedIds = Object.keys(state.unresolved)
      const stale = unresolvedIds.filter((id) => !challengeable.has(id))
      const next: FlowState = {
        ...state,
        unresolved: stale.length === 0 ? state.unresolved : Object.fromEntries(Object.entries(state.unresolved).filter(([id]) => challengeable.has(id))),
        openId: state.openId !== null && rows.has(state.openId) ? state.openId : null,
        selfReviewId: state.selfReviewId !== null && rows.has(state.selfReviewId) ? state.selfReviewId : null,
        confirmId: state.confirmId !== null && challengeable.has(state.confirmId) ? state.confirmId : null,
        sheetId: state.sheetId !== null && challengeable.has(state.sheetId) ? state.sheetId : null,
      }
      const same =
        next.openId === state.openId &&
        next.selfReviewId === state.selfReviewId &&
        next.confirmId === state.confirmId &&
        next.sheetId === state.sheetId &&
        next.unresolved === state.unresolved
      return same ? state : next
    }
  }
}

/** The sheet cannot be dismissed or sent again while a send is in flight or its outcome is being checked. */
export function sheetPending(flow: FlowState, sending: boolean): boolean {
  return sending || flow.checking
}

/** The live rows decide what is still standing: drop open state that points at a row that has gone. */
export function pruneEvent(rows: WinRow[]): Extract<FlowEvent, { type: "prune" }> {
  return {
    type: "prune",
    rowIds: rows.map((row) => row.id),
    challengeIds: rows.filter((row) => row.action.kind === "challenge").map((row) => row.id),
  }
}

export type ChallengeFailure =
  | { kind: "confirmed" }
  | { kind: "refused"; message: string }
  | { kind: "invalid"; message: string }
  | { kind: "failed"; message: string }

/**
 * An already_sent 409 confirms the challenge exists. Other refusals (409) mean the paper moved on:
 * say the server's sentence once and refresh. A 422 sentence is about this reason, so it stays in the sheet.
 * Other errors use the usual student save copy.
 */
export function challengeFailure(err: unknown): ChallengeFailure {
  const refusal = challengeRefusal(err)
  if (refusal?.code === "already_sent") return { kind: "confirmed" }
  if (refusal) return { kind: "refused", message: refusal.message }
  if (err instanceof ApiError && err.status === 422 && typeof err.detail === "string" && err.detail.trim()) {
    return { kind: "invalid", message: err.detail }
  }
  // Throttled: nothing was written, and sending again at once would be refused too.
  if (err instanceof ApiError && err.status === 429) return { kind: "failed", message: QUERY_RATE_LIMITED }
  return { kind: "failed", message: studentSaveFailureMessage(err) }
}

export const CHALLENGE_RETRY_LABEL = "Try again"
export const CHALLENGE_RETRY_PENDING_LABEL = "Trying again…"

/** Said when a send failed in a way that may have committed and the paper could not be asked either. */
export const UNCONFIRMED_SEND =
  `We can’t tell yet whether your challenge went through. Your reason is kept here. ${CHALLENGE_RETRY_LABEL} in a moment.`

/** Said when the paper last showed no challenge, but a send may still land. */
export const NOT_SEEN_YET =
  `We haven’t seen your challenge yet. Your reason is kept here. ${CHALLENGE_RETRY_LABEL} when you’re ready.`

/**
 * A failure that may have committed anyway: no response, a timeout, any 5xx, or something that is not an
 * answer from the server at all. A client error is the server saying no, so nothing was written.
 */
export function isAmbiguousFailure(err: unknown): boolean {
  if (!(err instanceof ApiError)) return true
  return err.status === 0 || err.status === 408 || err.status >= 500
}

/** Whether the server holds a challenge for this row, in whatever state it is now. */
export function challengeLanded(result: PaperResult, rowId: string): boolean {
  return result.questions.some((question) => question.questionResultId === rowId && question.challenge !== null)
}

export function sentTitle(teacherName: string | null): string {
  return teacherName ? `Challenge sent. ${teacherName} will take a look.` : "Challenge sent."
}

export interface FocusEls<T extends { isConnected: boolean }> {
  trigger: T | null
  row: (rowId: string) => T | null
  heading: () => T | null
}

/** The button that opened the dialog if it is still there and was asked for, else the row, else the heading. */
export function focusTarget<T extends { isConnected: boolean }>(dest: FocusDest | null, els: FocusEls<T>): T | null {
  if (!dest) return els.heading()
  if (dest.prefer === "trigger" && els.trigger?.isConnected) return els.trigger
  return els.row(dest.rowId) ?? els.heading()
}

export interface SubmitDeps {
  attemptId: string
  reviewerName: string | null
  send: (input: ChallengeInput) => Promise<unknown>
  dispatch: (event: FlowEvent) => void
  /** Refresh the cached result after a successful send or a refusal. */
  invalidate: () => void
  /** The server's own result for this exact attempt, fetched again and cached. Rejects when it cannot be fetched. */
  reconcile: () => Promise<PaperResult>
  toast: (title: string) => void
  /** A ref, not state: the second press can land before React has re-rendered the first. */
  guard: { current: boolean }
  /**
   * Answers whose send may still land, checked and added synchronously before the POST. A ref for the same
   * reason as `guard`: the handlers a press runs can be a render old, so the flow state they captured may not
   * know yet that this answer is unresolved. An answer leaves only when it resolves: sent, refused, a
   * definite no, or the paper showing its challenge.
   */
  held: { current: Set<string> }
}

/**
 * Sends one challenge. One at a time: a press while one is in flight does nothing, and an answer whose
 * earlier send is still unresolved is never posted from here again, whatever the screen offered (only
 * `retryChallenge` may, after reading the paper). Exactly one thing
 * tells the student what happened: the sent toast, the refusal toast, or the message inside the sheet.
 */
export async function submitChallenge(deps: SubmitDeps, rowId: string, reason: string, ticked: boolean): Promise<void> {
  if (deps.guard.current || deps.held.current.has(rowId)) return
  deps.guard.current = true
  deps.held.current.add(rowId)
  deps.dispatch({ type: "sending" })
  // Anything not known to have resolved keeps the answer held: a stuck status check beats a second POST.
  let resolved = false
  try {
    // Only the POST is inside this try: what the catch decides is about the send, never about what follows it.
    try {
      await deps.send({ attemptId: deps.attemptId, questionResultId: rowId, reason, comparedWithScheme: ticked })
    } catch (err) {
      const failure = challengeFailure(err)
      if (failure.kind !== "confirmed") {
        if (failure.kind === "refused") {
          resolved = true
          deps.dispatch({ type: "refused", rowId })
          deps.invalidate()
          deps.toast(failure.message)
        } else if (isAmbiguousFailure(err)) {
          resolved = await reconcileSend(deps, { rowId, reason, ticked, message: failure.message })
        } else {
          // A client error is the server saying no: nothing was written, so the student may send again.
          resolved = true
          deps.dispatch({ type: "failed", message: failure.message })
        }
        return
      }
    }
    // It went. A throw from here on is a fault of ours, not a failed send: it propagates, and is never read
    // as "unconfirmed" or answered with a second sent toast.
    resolved = true
    deps.dispatch({ type: "sent", rowId })
    deps.invalidate()
    deps.toast(sentTitle(deps.reviewerName))
  } finally {
    if (resolved) deps.held.current.delete(rowId)
    deps.guard.current = false
  }
}

/** The live rows settle what the paper now shows: an answer that can no longer be challenged is resolved. */
export function releaseSettled(held: Set<string>, rows: WinRow[]): void {
  const challengeable = new Set(pruneEvent(rows).challengeIds)
  for (const id of [...held]) if (!challengeable.has(id)) held.delete(id)
}

/*
 * The request may have committed before the connection or the server gave up. Landed: it was sent, say so.
 * Anything else: the answer becomes unresolved, with the draft kept and Try again as its only action, which
 * reads the paper before it ever posts. The one-at-a-time guard is held throughout.
 */
/** True only when the paper shows the challenge: everything else leaves the answer unresolved. */
async function reconcileSend(deps: SubmitDeps, held: Unresolved): Promise<boolean> {
  deps.dispatch({ type: "checking" })
  let fresh: PaperResult
  try {
    fresh = await deps.reconcile()
  } catch {
    deps.dispatch({ type: "unconfirmed", ...held, message: UNCONFIRMED_SEND })
    return false
  }
  if (challengeLanded(fresh, held.rowId)) {
    deps.dispatch({ type: "sent", rowId: held.rowId })
    deps.toast(sentTitle(deps.reviewerName))
    return true
  }
  deps.dispatch({ type: "unconfirmed", ...held, message: NOT_SEEN_YET })
  return false
}

/**
 * Try again on an unresolved send. The whole operation holds the guard. It reads the paper first: if the
 * challenge is there it was sent and nothing is posted. Otherwise it posts exactly once, with no second
 * read, so an answer can be sent at most once per press. Ambiguous failures and cooldowns keep the hold;
 * other definite failures settle it.
 */
export async function retryChallenge(deps: SubmitDeps, held: Unresolved): Promise<void> {
  if (deps.guard.current) return
  deps.guard.current = true
  try {
    deps.dispatch({ type: "checking" })
    let fresh: PaperResult
    try {
      fresh = await deps.reconcile()
    } catch {
      deps.dispatch({ type: "unconfirmed", ...held, message: UNCONFIRMED_SEND })
      return
    }
    if (challengeLanded(fresh, held.rowId)) {
      deps.dispatch({ type: "sent", rowId: held.rowId })
      deps.toast(sentTitle(deps.reviewerName))
      deps.held.current.delete(held.rowId)
      return
    }
    // Only the POST is inside this try: a throw after the answer went is ours and propagates.
    try {
      await deps.send({ attemptId: deps.attemptId, questionResultId: held.rowId, reason: held.reason, comparedWithScheme: held.ticked })
    } catch (err) {
      const failure = challengeFailure(err)
      if (failure.kind !== "confirmed") {
        if (failure.kind === "refused") {
          deps.dispatch({ type: "refused", rowId: held.rowId })
          deps.invalidate()
          deps.toast(failure.message)
          deps.held.current.delete(held.rowId)
        } else if (err instanceof ApiError && err.status === 429) {
          // The retry was throttled, but the original send may still land.
          deps.dispatch({ type: "unconfirmed", ...held, message: failure.message })
        } else if (isAmbiguousFailure(err)) {
          deps.dispatch({ type: "unconfirmed", ...held, message: NOT_SEEN_YET })
        } else {
          deps.dispatch({ type: "failed", message: failure.message, rowId: held.rowId })
          deps.held.current.delete(held.rowId)
        }
        return
      }
    }
    deps.dispatch({ type: "sent", rowId: held.rowId })
    deps.invalidate()
    deps.toast(sentTitle(deps.reviewerName))
    deps.held.current.delete(held.rowId)
  } finally {
    deps.guard.current = false
  }
}

export interface FlowHandlers {
  onToggle: (rowId: string) => void
  onChallenge: (rowId: string, trigger: HTMLButtonElement) => void
  onPractise: (href: string) => void
  onSelfReview: (rowId: string, trigger: HTMLButtonElement) => void
  onKeep: () => void
  onSure: () => void
  onCancel: () => void
  onSend: (rowId: string, reason: string, ticked: boolean) => void
  onRetry: (rowId: string) => void
  onSelfReviewClose: () => void
}

/**
 * What each control on the section does, as events. The pressed button is remembered before the dialog
 * opens, so focus has somewhere to come back to; a row that is no longer in the list opens nothing.
 */
export function flowHandlers(deps: {
  rows: WinRow[]
  dispatch: (event: FlowEvent) => void
  trigger: { current: HTMLButtonElement | null }
  navigate: (href: string) => void
  send: (rowId: string, reason: string, ticked: boolean) => void
  retry: (held: Unresolved) => void
  unresolved: Record<string, Unresolved>
}): FlowHandlers {
  const { rows, dispatch, trigger, unresolved } = deps
  return {
    onToggle: (rowId) => dispatch({ type: "toggle", rowId }),
    onChallenge: (rowId, button) => {
      const row = rows.find((candidate) => candidate.id === rowId)
      if (!row) return
      trigger.current = button
      dispatch({ type: "challenge", row })
    },
    onPractise: (href) => deps.navigate(href),
    onSelfReview: (rowId, button) => {
      trigger.current = button
      dispatch({ type: "selfReview", rowId })
    },
    onKeep: () => dispatch({ type: "keep" }),
    onSure: () => dispatch({ type: "sure" }),
    onCancel: () => dispatch({ type: "cancel" }),
    // An unresolved answer is never posted from the send handler, whatever the sheet shows: only Try again may.
    onSend: (rowId, reason, ticked) => {
      if (unresolved[rowId]) return
      deps.send(rowId, reason, ticked)
    },
    onRetry: (rowId) => {
      const held = unresolved[rowId]
      if (held) deps.retry(held)
    },
    onSelfReviewClose: () => dispatch({ type: "selfReviewClosed" }),
  }
}
