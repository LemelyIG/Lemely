import { ApiError } from "@/lib/api"
import { challengeRefusal } from "@/lib/paperResultApi"
import type { ChallengeInput, PaperResult } from "@/lib/paperResultTypes"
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

export interface FlowState {
  openId: string | null
  confirmId: string | null
  sheetId: string | null
  selfReviewId: string | null
  error: string | null
  focus: FocusDest | null
  /** A send failed in a way that may have committed, and the paper is being asked what it holds. */
  checking: boolean
}

export const INITIAL_FLOW: FlowState = {
  openId: null,
  confirmId: null,
  sheetId: null,
  selfReviewId: null,
  error: null,
  focus: null,
  checking: false,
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
  | { type: "failed"; message: string }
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
    case "refused":
      return {
        ...state,
        confirmId: null,
        sheetId: null,
        error: null,
        checking: false,
        focus: { rowId: event.rowId, prefer: "row" },
      }
    case "failed":
      return { ...state, error: event.message, checking: false }
    case "selfReview":
      return { ...state, selfReviewId: event.rowId, focus: { rowId: event.rowId, prefer: "trigger" } }
    case "selfReviewClosed":
      return { ...state, selfReviewId: null }
    case "prune": {
      const rows = new Set(event.rowIds)
      const challengeable = new Set(event.challengeIds)
      const next: FlowState = {
        ...state,
        openId: state.openId !== null && rows.has(state.openId) ? state.openId : null,
        selfReviewId: state.selfReviewId !== null && rows.has(state.selfReviewId) ? state.selfReviewId : null,
        confirmId: state.confirmId !== null && challengeable.has(state.confirmId) ? state.confirmId : null,
        sheetId: state.sheetId !== null && challengeable.has(state.sheetId) ? state.sheetId : null,
      }
      const same =
        next.openId === state.openId &&
        next.selfReviewId === state.selfReviewId &&
        next.confirmId === state.confirmId &&
        next.sheetId === state.sheetId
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
  | { kind: "refused"; message: string }
  | { kind: "invalid"; message: string }
  | { kind: "failed"; message: string }

/**
 * A refusal (409) is the server saying the paper moved on under the student: say its sentence once and
 * refresh. A 422 sentence is about this reason, so it stays in the sheet. Anything else is a failure
 * that names the problem (no connection, our side) and never claims the challenge went.
 */
export function challengeFailure(err: unknown): ChallengeFailure {
  const refusal = challengeRefusal(err)
  if (refusal) return { kind: "refused", message: refusal.message }
  if (err instanceof ApiError && err.status === 422 && typeof err.detail === "string" && err.detail.trim()) {
    return { kind: "invalid", message: err.detail }
  }
  return { kind: "failed", message: studentSaveFailureMessage(err) }
}

/** Said when a send failed in a way that may have committed and the paper could not be asked either. */
export const UNCONFIRMED_SEND =
  "We couldn’t confirm that your challenge went through. Your reason is kept here. Check this answer before sending again."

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
}

/**
 * Sends one challenge. One at a time: a press while one is in flight does nothing. Exactly one thing
 * tells the student what happened: the sent toast, the refusal toast, or the message inside the sheet.
 */
export async function submitChallenge(deps: SubmitDeps, rowId: string, reason: string, ticked: boolean): Promise<void> {
  if (deps.guard.current) return
  deps.guard.current = true
  deps.dispatch({ type: "sending" })
  try {
    await deps.send({ attemptId: deps.attemptId, questionResultId: rowId, reason, comparedWithScheme: ticked })
    deps.dispatch({ type: "sent", rowId })
    deps.invalidate()
    deps.toast(sentTitle(deps.reviewerName))
  } catch (err) {
    const failure = challengeFailure(err)
    if (failure.kind === "refused") {
      deps.dispatch({ type: "refused", rowId })
      deps.invalidate()
      deps.toast(failure.message)
    } else if (isAmbiguousFailure(err)) {
      await reconcileSend(deps, rowId, failure.message)
    } else {
      deps.dispatch({ type: "failed", message: failure.message })
    }
  } finally {
    deps.guard.current = false
  }
}

/*
 * The request may have committed before the connection or the server gave up, so a failure here says
 * nothing about the challenge. Ask the paper. Landed: it was sent, say so. Not there: the failure's own
 * message, because trying again is now known to be safe. Could not ask: keep the sheet and the draft and
 * say we cannot tell, without inviting a second send. The one-at-a-time guard is held throughout.
 */
async function reconcileSend(deps: SubmitDeps, rowId: string, failureMessage: string): Promise<void> {
  deps.dispatch({ type: "checking" })
  let fresh: PaperResult
  try {
    fresh = await deps.reconcile()
  } catch {
    deps.dispatch({ type: "failed", message: UNCONFIRMED_SEND })
    return
  }
  if (challengeLanded(fresh, rowId)) {
    deps.dispatch({ type: "sent", rowId })
    deps.toast(sentTitle(deps.reviewerName))
  } else {
    deps.dispatch({ type: "failed", message: failureMessage })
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
}): FlowHandlers {
  const { rows, dispatch, trigger } = deps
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
    onSend: (rowId, reason, ticked) => deps.send(rowId, reason, ticked),
    onSelfReviewClose: () => dispatch({ type: "selfReviewClosed" }),
  }
}
