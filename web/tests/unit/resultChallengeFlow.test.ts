import { describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import {
  INITIAL_FLOW,
  NOT_SEEN_YET,
  UNCONFIRMED_SEND,
  challengeFailure,
  challengeLanded,
  retryChallenge,
  releaseSettled,
  flowHandlers,
  flowReducer,
  focusTarget,
  isAmbiguousFailure,
  pruneEvent,
  sentTitle,
  sheetPending,
  submitChallenge,
  type FlowEvent,
  type FlowState,
  type SubmitDeps,
} from "@/portals/student/screens/result/challengeFlow"
import { winRows, type WinRow } from "@/portals/student/screens/result/resultModel"

function q(over: Partial<ResultQuestion> = {}): ResultQuestion {
  return {
    questionResultId: "qr-" + (over.questionId ?? "1"),
    questionId: "8",
    topic: "Algebra · units",
    awardedMarks: 2,
    maxMarks: 5,
    lostMarks: 3,
    confidence: 0.64,
    feedback: "Sign error",
    schemeText: null,
    hasCrop: true,
    markerScored: true,
    pendingTeacher: false,
    selfReviewable: false,
    challenge: null,
    canChallenge: true,
    challengeBlock: null,
    confirmChallenge: false,
    minReasonChars: 20,
    needsSchemeTick: false,
    ...over,
  }
}

function result(questions: ResultQuestion[]): PaperResult {
  return {
    attemptId: "a1",
    viewer: "student",
    subjectCode: "0580",
    subjectName: "Mathematics",
    paperNumber: 4,
    paperVariant: 2,
    sessionLabel: "May/Jun 2025",
    awardedMarks: 61,
    maxMarks: 80,
    percentage: 76,
    grade: "B",
    gradeNote: null,
    boundaryEstimated: false,
    nextGrade: "A",
    marksToNextGrade: 4,
    deltaVsLast: 4,
    isFirstPaper: false,
    recordedAt: "2026-11-15T10:00:00Z",
    questions,
    challengeLimit: 3,
    challengesUsed: 0,
    reviewer: { teacherName: "Ms. Hanna", className: "10B" },
  } as PaperResult
}

const lowRow: WinRow = winRows(result([q({ questionId: "8" })]))[0]
const confidentRow: WinRow = winRows(result([q({ questionId: "7", confirmChallenge: true, confidence: 0.82, minReasonChars: 40, needsSchemeTick: true })]))[0]
const sentRow: WinRow = winRows(result([q({ questionId: "5", canChallenge: false, challenge: { state: "open" } as ResultQuestion["challenge"] })]))[0]

const run = (state: FlowState, ...events: FlowEvent[]) => events.reduce(flowReducer, state)

describe("flowReducer: which row is open, which dialog is up", () => {
  it("opens a row, closes it on a second press, and switches rows", () => {
    const open = run(INITIAL_FLOW, { type: "toggle", rowId: "a" })
    expect(open.openId).toBe("a")
    expect(run(open, { type: "toggle", rowId: "a" }).openId).toBeNull()
    expect(run(open, { type: "toggle", rowId: "b" }).openId).toBe("b")
  })

  it("a low-confidence mark goes straight to the sheet, and focus will come back to the button", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: lowRow })
    expect(next.sheetId).toBe(lowRow.id)
    expect(next.confirmId).toBeNull()
    expect(next.focus).toEqual({ rowId: lowRow.id, prefer: "trigger" })
  })

  it("a confident mark asks first: the confirm, not the sheet", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: confidentRow })
    expect(next.confirmId).toBe(confidentRow.id)
    expect(next.sheetId).toBeNull()
  })

  it("a row that offers no challenge opens nothing", () => {
    expect(run(INITIAL_FLOW, { type: "challenge", row: sentRow })).toBe(INITIAL_FLOW)
  })

  it("keeping the mark closes the confirm and opens no sheet", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: confidentRow }, { type: "keep" })
    expect(next.confirmId).toBeNull()
    expect(next.sheetId).toBeNull()
  })

  it("yes, challenge hands the same row from the confirm to the sheet", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: confidentRow }, { type: "sure" })
    expect(next.confirmId).toBeNull()
    expect(next.sheetId).toBe(confidentRow.id)
  })

  it("yes, challenge with no confirm up changes nothing", () => {
    expect(run(INITIAL_FLOW, { type: "sure" })).toBe(INITIAL_FLOW)
  })

  it("cancel closes the sheet and forgets the error", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: lowRow }, { type: "failed", message: "no" }, { type: "cancel" })
    expect(next.sheetId).toBeNull()
    expect(next.error).toBeNull()
  })

  it("a failed send keeps the sheet open and shows the message; sending again clears it", () => {
    const failed = run(INITIAL_FLOW, { type: "challenge", row: lowRow }, { type: "failed", message: "Try again" })
    expect(failed.sheetId).toBe(lowRow.id)
    expect(failed.error).toBe("Try again")
    expect(run(failed, { type: "sending" }).error).toBeNull()
  })

  it("a sent challenge closes everything and sends focus to the row, not the button that is about to change", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: lowRow }, { type: "sent", rowId: lowRow.id })
    expect(next.sheetId).toBeNull()
    expect(next.error).toBeNull()
    expect(next.focus).toEqual({ rowId: lowRow.id, prefer: "row" })
  })

  it("a refusal closes everything and sends focus to the row", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: lowRow }, { type: "refused", rowId: lowRow.id })
    expect(next.sheetId).toBeNull()
    expect(next.focus).toEqual({ rowId: lowRow.id, prefer: "row" })
  })

  it("keeping the mark leaves focus aimed at the button that opened the confirm", () => {
    const next = run(INITIAL_FLOW, { type: "challenge", row: confidentRow }, { type: "keep" })
    expect(next.focus).toEqual({ rowId: confidentRow.id, prefer: "trigger" })
    const opener = { isConnected: true }
    const els = { trigger: opener, row: () => ({ isConnected: true }), heading: () => ({ isConnected: true }) }
    expect(focusTarget(next.focus, els)).toBe(opener)
  })

  it("Escape or Cancel on the sheet, and closing self-review, leave focus aimed at the button that opened them", () => {
    const opener = { isConnected: true }
    const els = { trigger: opener, row: () => ({ isConnected: true }), heading: () => ({ isConnected: true }) }
    const cancelled = run(INITIAL_FLOW, { type: "challenge", row: lowRow }, { type: "cancel" })
    expect(cancelled.sheetId).toBeNull()
    expect(focusTarget(cancelled.focus, els)).toBe(opener)
    const closed = run(INITIAL_FLOW, { type: "selfReview", rowId: "a" }, { type: "selfReviewClosed" })
    expect(closed.selfReviewId).toBeNull()
    expect(focusTarget(closed.focus, els)).toBe(opener)
  })

  it("the sheet is held pending for the send and for the check that follows a failed one", () => {
    expect(sheetPending(INITIAL_FLOW, false)).toBe(false)
    expect(sheetPending(INITIAL_FLOW, true)).toBe(true)
    expect(sheetPending({ ...INITIAL_FLOW, checking: true }, false)).toBe(true)
  })

  it("checking whether a send landed holds the sheet in its sending state until it is settled", () => {
    const checking = run(INITIAL_FLOW, { type: "challenge", row: lowRow }, { type: "sending" }, { type: "checking" })
    expect(checking.checking).toBe(true)
    expect(checking.sheetId).toBe(lowRow.id)
    for (const settled of [
      { type: "sent", rowId: lowRow.id },
      { type: "refused", rowId: lowRow.id },
      { type: "failed", message: "no" },
      { type: "cancel" },
    ] as const) {
      expect(run(checking, settled).checking, settled.type).toBe(false)
    }
    expect(INITIAL_FLOW.checking).toBe(false)
  })

  it("opens and closes the self-review sheet for a row", () => {
    const open = run(INITIAL_FLOW, { type: "selfReview", rowId: "a" })
    expect(open.selfReviewId).toBe("a")
    expect(open.focus).toEqual({ rowId: "a", prefer: "trigger" })
    expect(run(open, { type: "selfReviewClosed" }).selfReviewId).toBeNull()
  })

  it("prune drops state that points at a row that is gone, or no longer challengeable", () => {
    const state: FlowState = { ...INITIAL_FLOW, openId: "a", confirmId: "b", sheetId: "c", selfReviewId: "d" }
    const gone = run(state, { type: "prune", rowIds: ["x"], challengeIds: [] })
    expect(gone).toMatchObject({ openId: null, confirmId: null, sheetId: null, selfReviewId: null })
    const kept = run(state, { type: "prune", rowIds: ["a", "b", "c", "d"], challengeIds: ["b", "c"] })
    expect(kept).toMatchObject({ openId: "a", confirmId: "b", sheetId: "c", selfReviewId: "d" })
    const noLongerChallengeable = run(state, { type: "prune", rowIds: ["a", "b", "c", "d"], challengeIds: [] })
    expect(noLongerChallengeable).toMatchObject({ openId: "a", confirmId: null, sheetId: null, selfReviewId: "d" })
  })

  it("prune returns the same state when nothing is stale, so React does not re-render", () => {
    const state: FlowState = { ...INITIAL_FLOW, openId: "a" }
    expect(flowReducer(state, { type: "prune", rowIds: ["a"], challengeIds: [] })).toBe(state)
  })

  it("pruneEvent reads the live rows: every id, and the ones that can still be challenged", () => {
    expect(pruneEvent([lowRow, sentRow, confidentRow])).toEqual({
      type: "prune",
      rowIds: [lowRow.id, sentRow.id, confidentRow.id],
      challengeIds: [lowRow.id, confidentRow.id],
    })
  })
})

describe("challengeFailure: what each failed send says and does", () => {
  it("a 409 refusal is a refusal, with the server's own sentence", () => {
    const err = new ApiError(409, "conflict")
    err.detail = { code: "limit", message: "You have used all 3 challenges on this paper." }
    expect(challengeFailure(err)).toEqual({ kind: "refused", message: "You have used all 3 challenges on this paper." })
  })

  it("a 422 with a sentence shows that sentence inline", () => {
    const err = new ApiError(422, "unprocessable")
    err.detail = "Say a little more about why."
    expect(challengeFailure(err)).toEqual({ kind: "invalid", message: "Say a little more about why." })
  })

  it("a 409 that is not a refusal is a plain failure, not a refusal", () => {
    const err = new ApiError(409, "conflict")
    err.detail = "something else"
    expect(challengeFailure(err).kind).toBe("failed")
  })

  it("no response says to check the connection and does not claim anything was sent", () => {
    const f = challengeFailure(new ApiError(0, "TypeError: Failed to fetch"))
    expect(f).toMatchObject({ kind: "failed", message: expect.stringMatching(/connection/i) })
    expect(f).not.toMatchObject({ message: expect.stringMatching(/was sent|has been sent/i) })
  })

  it("a 429 asks the student to wait, not that trying again now is safe", () => {
    const f = challengeFailure(new ApiError(429, "Too many requests"))
    expect(f).toEqual({ kind: "failed", message: "Slow down for a moment. Wait a little, then try again." })
  })

  it("anything else is a failure that says trying again is safe or says nothing wrong about the student", () => {
    const f = challengeFailure(new Error("boom"))
    expect(f).toEqual({ kind: "failed", message: "Something went wrong on our side. Trying again is safe." })
  })
})

describe("sentTitle", () => {
  it("names the teacher when there is one", () => {
    expect(sentTitle("Ms. Hanna")).toBe("Challenge sent. Ms. Hanna will take a look.")
  })
  it("does not invent a teacher when there is none", () => {
    expect(sentTitle(null)).toBe("Challenge sent.")
  })
})

describe("focusTarget: where focus lands once a dialog is gone", () => {
  const el = (connected: boolean) => ({ isConnected: connected })
  const trigger = el(true)
  const row = el(true)
  const heading = el(true)
  const els = (over: Partial<{ trigger: { isConnected: boolean } | null; row: { isConnected: boolean } | null }> = {}) => ({
    trigger: "trigger" in over ? (over.trigger ?? null) : trigger,
    row: () => ("row" in over ? (over.row ?? null) : row),
    heading: () => heading,
  })

  it("prefers the button that opened the dialog when it is still on the page", () => {
    expect(focusTarget({ rowId: "a", prefer: "trigger" }, els())).toBe(trigger)
  })
  it("falls back to the row when that button has gone", () => {
    expect(focusTarget({ rowId: "a", prefer: "trigger" }, els({ trigger: el(false) }))).toBe(row)
    expect(focusTarget({ rowId: "a", prefer: "trigger" }, els({ trigger: null }))).toBe(row)
  })
  it("goes to the row when asked, even if the old button is still there", () => {
    expect(focusTarget({ rowId: "a", prefer: "row" }, els())).toBe(row)
  })
  it("falls back to the section heading when the row is gone too, and when there is nowhere recorded", () => {
    expect(focusTarget({ rowId: "a", prefer: "row" }, els({ row: null }))).toBe(heading)
    expect(focusTarget(null, els())).toBe(heading)
  })
})

/* What the server says about the paper when a send's outcome is being checked. */
const serverSays = (challenge: ResultQuestion["challenge"]) =>
  result([q({ questionId: "8", challenge, canChallenge: challenge === null })])

function deps(over: Partial<SubmitDeps> = {}) {
  const spies = {
    send: vi.fn().mockResolvedValue({}),
    dispatch: vi.fn(),
    invalidate: vi.fn(),
    toast: vi.fn(),
    reconcile: vi.fn().mockResolvedValue(serverSays(null)),
  }
  const d: SubmitDeps = {
    attemptId: "a1",
    reviewerName: "Ms. Hanna",
    guard: { current: false },
    held: { current: new Set<string>() },
    ...spies,
    ...over,
  }
  return { d, spies }
}

describe("submitChallenge: the mutation", () => {
  it("sends the trimmed-by-caller reason once, then closes, moves focus and says so once", async () => {
    const { d, spies } = deps()
    await submitChallenge(d, "qr-8", "I showed the unit", true)
    expect(spies.send).toHaveBeenCalledTimes(1)
    expect(spies.send).toHaveBeenCalledWith({
      attemptId: "a1",
      questionResultId: "qr-8",
      reason: "I showed the unit",
      comparedWithScheme: true,
    })
    expect(spies.dispatch.mock.calls.map((c) => c[0].type)).toEqual(["sending", "sent"])
    expect(spies.dispatch).toHaveBeenCalledWith({ type: "sent", rowId: "qr-8" })
    expect(spies.toast).toHaveBeenCalledTimes(1)
    expect(spies.toast).toHaveBeenCalledWith("Challenge sent. Ms. Hanna will take a look.")
    expect(d.guard.current).toBe(false)
  })

  it("success invalidates the result after the fresh response is cached", async () => {
    const { d, spies } = deps()
    await submitChallenge(d, "qr-8", "reason", false)
    expect(spies.invalidate).toHaveBeenCalledTimes(1)
  })

  it("a second press while the first is in flight sends nothing", async () => {
    let finish: (v: unknown) => void = () => {}
    const send = vi.fn(() => new Promise((resolve) => { finish = resolve }))
    const { d, spies } = deps({ send })
    const first = submitChallenge(d, "qr-8", "reason", false)
    const second = submitChallenge(d, "qr-8", "reason", false)
    expect(send).toHaveBeenCalledTimes(1)
    expect(spies.dispatch.mock.calls.map((c) => c[0].type)).toEqual(["sending"])
    finish({})
    await Promise.all([first, second])
    expect(spies.toast).toHaveBeenCalledTimes(1)
  })

  it("once the first has finished, the guard is open again", async () => {
    const { d, spies } = deps()
    await submitChallenge(d, "qr-8", "reason", false)
    await submitChallenge(d, "qr-9", "reason", false)
    expect(spies.send).toHaveBeenCalledTimes(2)
  })

  it("a refusal closes the sheet, refreshes the stale result, and says the server's sentence once", async () => {
    const err = new ApiError(409, "conflict")
    err.detail = { code: "limit", message: "You have used all 3 challenges on this paper." }
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(err) })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "refused", rowId: "qr-8" })
    expect(spies.invalidate).toHaveBeenCalledTimes(1)
    expect(spies.toast).toHaveBeenCalledTimes(1)
    expect(spies.toast).toHaveBeenCalledWith("You have used all 3 challenges on this paper.")
    expect(spies.reconcile).not.toHaveBeenCalled()
    expect(d.guard.current).toBe(false)
  })

  it("a validation sentence stays in the sheet: surfaced once inline, no toast, no refresh", async () => {
    const err = new ApiError(422, "unprocessable")
    err.detail = "Say a little more about why."
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(err) })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "failed", message: "Say a little more about why." })
    expect(spies.toast).not.toHaveBeenCalled()
    expect(spies.invalidate).not.toHaveBeenCalled()
    expect(spies.reconcile).not.toHaveBeenCalled()
  })

  it("a definite client error is surfaced inline, never swallowed, and the student can send again", async () => {
    const send = vi.fn().mockRejectedValueOnce(new ApiError(400, "bad request")).mockResolvedValueOnce({})
    const { d, spies } = deps({ send })
    await submitChallenge(d, "qr-8", "reason", false)
    const last = spies.dispatch.mock.calls.at(-1)?.[0]
    expect(last.type).toBe("failed")
    expect(spies.reconcile).not.toHaveBeenCalled()
    expect(spies.toast).not.toHaveBeenCalled()
    expect(d.guard.current).toBe(false)
    await submitChallenge(d, "qr-8", "reason", false)
    expect(send).toHaveBeenCalledTimes(2)
    expect(spies.toast).toHaveBeenCalledTimes(1)
  })

  it("a send that never names a reviewer still says it was sent", async () => {
    const { d, spies } = deps({ reviewerName: null })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(spies.toast).toHaveBeenCalledWith("Challenge sent.")
  })
})

describe("submitChallenge: a throw after the send went is not a failed send", () => {
  it("a refresh that throws after a sent challenge never asks the paper and never shows unconfirmed", async () => {
    // The paper would read as nothing there yet: had the throw been taken for the send failing, this shows "unconfirmed".
    const invalidate = vi.fn(() => {
      throw new Error("cache blew up")
    })
    const { d, spies } = deps({ invalidate })
    await expect(submitChallenge(d, "qr-8", "reason", false)).rejects.toThrow("cache blew up")
    expect(spies.send).toHaveBeenCalledTimes(1)
    expect(spies.reconcile).not.toHaveBeenCalled()
    expect(spies.dispatch.mock.calls.map((c) => c[0].type)).toEqual(["sending", "sent"])
    expect(d.held.current.has("qr-8")).toBe(false)
    expect(d.guard.current).toBe(false)
  })

  it("a toast that throws after a sent challenge is not retried as a second sent toast", async () => {
    // The paper shows the challenge: had the throw been taken for the send failing, the read says sent again.
    const toast = vi.fn(() => {
      throw new Error("toaster gone")
    })
    const reconcile = vi.fn().mockResolvedValue(serverSays({ state: "open" } as ResultQuestion["challenge"]))
    const { d, spies } = deps({ toast, reconcile })
    await expect(submitChallenge(d, "qr-8", "reason", false)).rejects.toThrow("toaster gone")
    expect(toast).toHaveBeenCalledTimes(1)
    expect(reconcile).not.toHaveBeenCalled()
    expect(spies.dispatch.mock.calls.map((c) => c[0].type)).toEqual(["sending", "sent"])
    expect(d.held.current.has("qr-8")).toBe(false)
    expect(d.guard.current).toBe(false)
  })
})

describe("isAmbiguousFailure: when a failed send may still have been committed", () => {
  it("no response, a timeout and any 5xx might have landed", () => {
    for (const status of [0, 408, 500, 502, 503, 504]) expect(isAmbiguousFailure(new ApiError(status, "x")), String(status)).toBe(true)
  })
  it("a failure that is not an API answer at all might have landed too", () => {
    expect(isAmbiguousFailure(new Error("aborted"))).toBe(true)
  })
  it("a client error is the server saying no, so nothing was committed", () => {
    for (const status of [400, 401, 403, 404, 409, 410, 422, 429]) expect(isAmbiguousFailure(new ApiError(status, "x")), String(status)).toBe(false)
  })
})

describe("challengeLanded: does the server hold this row's challenge", () => {
  it("is true when the fresh result shows a challenge on that row, in any state", () => {
    for (const state of ["open", "kept", "changed"] as const) {
      expect(challengeLanded(serverSays({ state } as ResultQuestion["challenge"]), "qr-8"), state).toBe(true)
    }
  })
  it("is false when that row has none, or the row is not in the result", () => {
    expect(challengeLanded(serverSays(null), "qr-8")).toBe(false)
    expect(challengeLanded(serverSays({ state: "open" } as ResultQuestion["challenge"]), "qr-other")).toBe(false)
  })
})

describe("submitChallenge: a send whose outcome is not known", () => {
  const types = (spies: { dispatch: ReturnType<typeof vi.fn> }) => spies.dispatch.mock.calls.map((c) => c[0].type)

  it("looks at the exact paper again, and if the challenge landed says it was sent, once, and closes", async () => {
    const reconcile = vi.fn().mockResolvedValue(serverSays({ state: "open" } as ResultQuestion["challenge"]))
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(new ApiError(503, "bad gateway")), reconcile })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(reconcile).toHaveBeenCalledTimes(1)
    expect(types(spies)).toEqual(["sending", "checking", "sent"])
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "sent", rowId: "qr-8" })
    expect(spies.toast).toHaveBeenCalledTimes(1)
    expect(spies.toast).toHaveBeenCalledWith("Challenge sent. Ms. Hanna will take a look.")
    expect(d.guard.current).toBe(false)
  })

  it("a dropped connection is checked the same way", async () => {
    const reconcile = vi.fn().mockResolvedValue(serverSays({ state: "open" } as ResultQuestion["challenge"]))
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(new ApiError(0, "Failed to fetch")), reconcile })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(types(spies)).toEqual(["sending", "checking", "sent"])
  })

  it("if the challenge is not there yet, it stays unresolved: the draft is kept, nothing is announced as sent, and the note offers trying again", async () => {
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(new ApiError(503, "bad gateway")) })
    await submitChallenge(d, "qr-8", "reason", false)
    const last = spies.dispatch.mock.calls.at(-1)?.[0]
    expect(types(spies)).toEqual(["sending", "checking", "unconfirmed"])
    expect(last).toEqual({ type: "unconfirmed", rowId: "qr-8", reason: "reason", ticked: false, message: NOT_SEEN_YET })
    expect(NOT_SEEN_YET).toMatch(/try again/i)
    expect(NOT_SEEN_YET).toMatch(/reason is kept/i)
    expect(NOT_SEEN_YET).not.toMatch(/was sent|has been sent/i)
    for (const closing of ["sent", "refused", "cancel", "failed"]) expect(types(spies)).not.toContain(closing)
    expect(spies.toast).not.toHaveBeenCalled()
    expect(d.guard.current).toBe(false)
  })

  it("if the check itself fails, it says it cannot tell, keeps the sheet and draft, and offers trying again", async () => {
    const reconcile = vi.fn().mockRejectedValue(new ApiError(0, "Failed to fetch"))
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(new ApiError(504, "timeout")), reconcile })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(types(spies)).toEqual(["sending", "checking", "unconfirmed"])
    expect(spies.dispatch).toHaveBeenLastCalledWith({
      type: "unconfirmed", rowId: "qr-8", reason: "reason", ticked: false, message: UNCONFIRMED_SEND,
    })
    expect(UNCONFIRMED_SEND).toMatch(/try again/i)
    expect(UNCONFIRMED_SEND).toMatch(/reason is kept/i)
    expect(UNCONFIRMED_SEND).not.toMatch(/was sent|has been sent|did not go/i)
    expect(spies.toast).not.toHaveBeenCalled()
    expect(d.guard.current).toBe(false)
  })

  it("holds the one-at-a-time guard while it checks: a second press sends nothing", async () => {
    let finish: (v: unknown) => void = () => {}
    const reconcile = vi.fn(() => new Promise((resolve) => { finish = resolve }))
    const send = vi.fn().mockRejectedValue(new ApiError(503, "x"))
    const { d } = deps({ send, reconcile: reconcile as unknown as SubmitDeps["reconcile"] })
    const first = submitChallenge(d, "qr-8", "reason", false)
    await vi.waitFor(() => expect(reconcile).toHaveBeenCalledTimes(1))
    await submitChallenge(d, "qr-8", "reason", false)
    expect(send).toHaveBeenCalledTimes(1)
    finish(serverSays(null))
    await first
    expect(d.guard.current).toBe(false)
  })
})

describe("submitChallenge: the per-answer hold, checked inside the send itself", () => {
  it("an answer left unresolved is never posted again by Send, even with the one-at-a-time guard open", async () => {
    const send = vi.fn().mockRejectedValue(new ApiError(504, "timeout"))
    const { d, spies } = deps({ send })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(d.guard.current).toBe(false)
    expect(d.held.current.has("qr-8")).toBe(true)
    spies.dispatch.mockClear()
    await submitChallenge(d, "qr-8", "reason", false)
    expect(send).toHaveBeenCalledTimes(1)
    expect(spies.dispatch).not.toHaveBeenCalled()
  })

  it("another answer is not held by it", async () => {
    const send = vi.fn().mockRejectedValueOnce(new ApiError(504, "timeout")).mockResolvedValueOnce({})
    const { d } = deps({ send })
    await submitChallenge(d, "qr-8", "reason", false)
    await submitChallenge(d, "qr-9", "reason", false)
    expect(send).toHaveBeenCalledTimes(2)
    expect([...d.held.current]).toEqual(["qr-8"])
  })

  it("is let go when the answer resolves: sent, refused, a definite no, or a retry that finds it", async () => {
    const refusal = new ApiError(409, "conflict")
    refusal.detail = { code: "limit", message: "No challenges left." }
    for (const outcome of [undefined, refusal, new ApiError(400, "bad")]) {
      const { d } = deps({ send: outcome ? vi.fn().mockRejectedValue(outcome) : vi.fn().mockResolvedValue({}) })
      await submitChallenge(d, "qr-8", "reason", false)
      expect(d.held.current.size, String(outcome)).toBe(0)
    }
    const reconcile = vi.fn().mockResolvedValueOnce(serverSays(null)).mockResolvedValueOnce(serverSays({ state: "open" } as ResultQuestion["challenge"]))
    const { d } = deps({ send: vi.fn().mockRejectedValue(new ApiError(503, "x")), reconcile })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(d.held.current.has("qr-8")).toBe(true)
    await retryChallenge(d, { rowId: "qr-8", reason: "reason", ticked: false, message: NOT_SEEN_YET })
    expect(d.held.current.has("qr-8")).toBe(false)
  })

  it("a retry that cannot ask the paper, or whose resend fails the same way, keeps it held", async () => {
    const reconcile = vi.fn().mockResolvedValueOnce(serverSays(null)).mockRejectedValueOnce(new ApiError(0, "x")).mockResolvedValueOnce(serverSays(null))
    const send = vi.fn().mockRejectedValue(new ApiError(503, "x"))
    const { d } = deps({ send, reconcile })
    await submitChallenge(d, "qr-8", "reason", false)
    await retryChallenge(d, { rowId: "qr-8", reason: "reason", ticked: false, message: NOT_SEEN_YET })
    expect(d.held.current.has("qr-8")).toBe(true)
    expect(send).toHaveBeenCalledTimes(1)
    await retryChallenge(d, { rowId: "qr-8", reason: "reason", ticked: false, message: NOT_SEEN_YET })
    expect(send).toHaveBeenCalledTimes(2)
    expect(d.held.current.has("qr-8")).toBe(true)
  })

  it("a retry whose resend gets a definite no lets it go, so the student can change the reason and send", async () => {
    const invalid = new ApiError(422, "unprocessable")
    invalid.detail = "Say a little more about why."
    const send = vi.fn().mockRejectedValueOnce(new ApiError(503, "x")).mockRejectedValueOnce(invalid).mockResolvedValueOnce({})
    const { d, spies } = deps({ send })
    await submitChallenge(d, "qr-8", "reason", false)
    await retryChallenge(d, { rowId: "qr-8", reason: "reason", ticked: false, message: NOT_SEEN_YET })
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "failed", message: "Say a little more about why.", rowId: "qr-8" })
    expect(d.held.current.has("qr-8")).toBe(false)
    await submitChallenge(d, "qr-8", "a longer reason", false)
    expect(send).toHaveBeenCalledTimes(3)
  })

  it("releaseSettled lets go of an answer the live rows no longer offer to challenge, and only that", () => {
    const held = new Set([lowRow.id, "qr-gone"])
    releaseSettled(held, [lowRow, confidentRow])
    expect([...held]).toEqual([lowRow.id])
  })
})

describe("flowHandlers: what each control does", () => {
  const setup = (rows: WinRow[] = [lowRow, confidentRow]) => {
    const dispatch = vi.fn()
    const navigate = vi.fn()
    const send = vi.fn()
    const check = vi.fn()
    const trigger: { current: HTMLButtonElement | null } = { current: null }
    return {
      dispatch, navigate, send, check, trigger,
      handlers: flowHandlers({ rows, dispatch, trigger, navigate, send, retry: check, unresolved: {} }),
    }
  }
  const button = { tagName: "BUTTON" } as unknown as HTMLButtonElement

  it("toggle opens or closes the row it names", () => {
    const { handlers, dispatch } = setup()
    handlers.onToggle("qr-8")
    expect(dispatch).toHaveBeenCalledWith({ type: "toggle", rowId: "qr-8" })
  })

  it("challenge remembers the pressed button, then opens that row's dialog", () => {
    const { handlers, dispatch, trigger } = setup()
    handlers.onChallenge(confidentRow.id, button)
    expect(trigger.current).toBe(button)
    expect(dispatch).toHaveBeenCalledWith({ type: "challenge", row: confidentRow })
  })

  it("challenge for a row that is no longer listed opens nothing and keeps the old button", () => {
    const { handlers, dispatch, trigger } = setup()
    handlers.onChallenge("gone", button)
    expect(dispatch).not.toHaveBeenCalled()
    expect(trigger.current).toBeNull()
  })

  it("self-review remembers the pressed button, then opens that row's sheet", () => {
    const { handlers, dispatch, trigger } = setup()
    handlers.onSelfReview("qr-8", button)
    expect(trigger.current).toBe(button)
    expect(dispatch).toHaveBeenCalledWith({ type: "selfReview", rowId: "qr-8" })
  })

  it("keep, yes, cancel and self-review close are their own events", () => {
    const { handlers, dispatch } = setup()
    handlers.onKeep()
    handlers.onSure()
    handlers.onCancel()
    handlers.onSelfReviewClose()
    expect(dispatch.mock.calls.map((c) => c[0].type)).toEqual(["keep", "sure", "cancel", "selfReviewClosed"])
  })

  it("practise navigates to the href it is given, and nothing else happens", () => {
    const { handlers, navigate, dispatch, send } = setup()
    handlers.onPractise("/student/practice/0580?topic=Algebra")
    expect(navigate).toHaveBeenCalledWith("/student/practice/0580?topic=Algebra")
    expect(dispatch).not.toHaveBeenCalled()
    expect(send).not.toHaveBeenCalled()
  })

  it("send hands the row, the reason and the tick to the mutation", () => {
    const { handlers, send, dispatch } = setup()
    handlers.onSend("qr-8", "because", true)
    expect(send).toHaveBeenCalledWith("qr-8", "because", true)
    expect(dispatch).not.toHaveBeenCalled()
  })
})

describe("an unresolved send: the challenge may still land, so Send is off and the only action asks the paper first", () => {
  const unresolved = { rowId: "qr-8", reason: "I showed the working", ticked: true, message: NOT_SEEN_YET }
  const held = run(
    INITIAL_FLOW,
    { type: "challenge", row: lowRow },
    { type: "sending" },
    { type: "checking" },
    { type: "unconfirmed", ...unresolved },
  )

  it("keeps the sheet, the message and the draft, and stops checking", () => {
    expect(held.sheetId).toBe(lowRow.id)
    expect(held.error).toBe(NOT_SEEN_YET)
    expect(held.checking).toBe(false)
    expect(held.unresolved).toEqual({ "qr-8": unresolved })
    expect(INITIAL_FLOW.unresolved).toEqual({})
  })

  it("dismissing the sheet does not forget it", () => {
    const closed = run(held, { type: "cancel" })
    expect(closed.sheetId).toBeNull()
    expect(closed.unresolved).toEqual({ "qr-8": unresolved })
  })

  it("pressing Challenge on that answer again opens the sheet straight away, with the message, even for a confirm row", () => {
    const confirmRow = { ...lowRow, action: { ...lowRow.action, confirm: true } } as WinRow
    const reopened = run(held, { type: "cancel" }, { type: "challenge", row: confirmRow })
    expect(reopened.confirmId).toBeNull()
    expect(reopened.sheetId).toBe(lowRow.id)
    expect(reopened.error).toBe(NOT_SEEN_YET)
  })

  it("another answer is unaffected: it opens fresh, with no message", () => {
    const other = run(held, { type: "cancel" }, { type: "challenge", row: confidentRow })
    expect(other.confirmId).toBe(confidentRow.id)
    expect(other.error).toBeNull()
  })

  it("is settled by the challenge landing or being refused, and by the row going away", () => {
    expect(run(held, { type: "sent", rowId: "qr-8" }).unresolved).toEqual({})
    expect(run(held, { type: "refused", rowId: "qr-8" }).unresolved).toEqual({})
    expect(run(held, { type: "prune", rowIds: ["x"], challengeIds: [] }).unresolved).toEqual({})
    expect(run(held, { type: "prune", rowIds: ["qr-8"], challengeIds: ["qr-8"] }).unresolved).toEqual({ "qr-8": unresolved })
  })

  it("a definite no on a resend ends the hold but keeps the sheet up with the message, ready to edit", () => {
    const failed = run(held, { type: "checking" }, { type: "failed", message: "Say a little more about why.", rowId: "qr-8" })
    expect(failed.unresolved).toEqual({})
    expect(failed.sheetId).toBe(lowRow.id)
    expect(failed.error).toBe("Say a little more about why.")
    expect(failed.checking).toBe(false)
    // Without a row it is the first send failing: nobody's hold is touched.
    expect(run(held, { type: "failed", message: "x" }).unresolved).toEqual({ "qr-8": unresolved })
  })

  it("onSend does nothing for an unresolved answer, and onRetry hands the kept draft to the retry", () => {
    const dispatch = vi.fn()
    const send = vi.fn()
    const check = vi.fn()
    const handlers = flowHandlers({
      rows: [lowRow], dispatch, navigate: vi.fn(), send, retry: check,
      trigger: { current: null }, unresolved: { "qr-8": unresolved },
    })
    handlers.onSend("qr-8", "I showed the working", true)
    expect(send).not.toHaveBeenCalled()
    handlers.onRetry("qr-8")
    expect(check).toHaveBeenCalledWith(unresolved)
    handlers.onSend("qr-other", "reason", false)
    expect(send).toHaveBeenCalledWith("qr-other", "reason", false)
  })

  it("onRetry for an answer that is not unresolved does nothing", () => {
    const check = vi.fn()
    const handlers = flowHandlers({
      rows: [lowRow], dispatch: vi.fn(), navigate: vi.fn(), send: vi.fn(), retry: check,
      trigger: { current: null }, unresolved: {},
    })
    handlers.onRetry("qr-8")
    expect(check).not.toHaveBeenCalled()
  })
})

describe("retryChallenge: asks the paper first, then sends again only if the challenge is not there", () => {
  const u = { rowId: "qr-8", reason: "I showed the working", ticked: true, message: NOT_SEEN_YET }
  const types = (spies: { dispatch: ReturnType<typeof vi.fn> }) => spies.dispatch.mock.calls.map((c) => c[0].type)
  const landed = serverSays({ state: "open" } as ResultQuestion["challenge"])
  const refusal = (code: string, message: string) => {
    const err = new ApiError(409, "conflict")
    err.detail = { code, message }
    return err
  }

  it("a challenge that has landed since is announced as sent, once, and nothing is posted", async () => {
    const reconcile = vi.fn().mockResolvedValue(landed)
    const { d, spies } = deps({ reconcile })
    d.held.current.add("qr-8")
    await retryChallenge(d, u)
    expect(types(spies)).toEqual(["checking", "sent"])
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "sent", rowId: "qr-8" })
    expect(spies.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
    expect(spies.send).not.toHaveBeenCalled()
    expect(d.held.current.has("qr-8")).toBe(false)
    expect(d.guard.current).toBe(false)
  })

  it("not there: sends the kept draft once, after the read, and says sent once", async () => {
    const order: string[] = []
    const reconcile = vi.fn(async () => { order.push("read"); return serverSays(null) })
    const send = vi.fn(async () => { order.push("post"); return {} })
    const { d, spies } = deps({ reconcile, send })
    d.held.current.add("qr-8")
    await retryChallenge(d, u)
    expect(order).toEqual(["read", "post"])
    expect(send).toHaveBeenCalledWith({ attemptId: "a1", questionResultId: "qr-8", reason: "I showed the working", comparedWithScheme: true })
    expect(types(spies)).toEqual(["checking", "sent"])
    expect(spies.invalidate).toHaveBeenCalledTimes(1)
    expect(spies.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
    expect(d.held.current.has("qr-8")).toBe(false)
    expect(d.guard.current).toBe(false)
  })

  it("cannot ask: says it cannot tell, stays unresolved and never posts blind", async () => {
    const { d, spies } = deps({ reconcile: vi.fn().mockRejectedValue(new ApiError(0, "Failed to fetch")) })
    d.held.current.add("qr-8")
    await retryChallenge(d, u)
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "unconfirmed", ...u, message: UNCONFIRMED_SEND })
    expect(spies.send).not.toHaveBeenCalled()
    expect(d.held.current.has("qr-8")).toBe(true)
    expect(d.guard.current).toBe(false)
  })

  it("the resend told 'already sent' counts as sent: the sent toast, never the refusal sentence", async () => {
    const send = vi.fn().mockRejectedValue(refusal("already_sent", "You have already challenged this answer."))
    const { d, spies } = deps({ send })
    d.held.current.add("qr-8")
    await retryChallenge(d, u)
    expect(send).toHaveBeenCalledTimes(1)
    expect(types(spies)).toEqual(["checking", "sent"])
    expect(spies.invalidate).toHaveBeenCalledTimes(1)
    expect(spies.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
    expect(d.held.current.has("qr-8")).toBe(false)
  })

  it("the first send told 'already sent' also confirms the challenge", async () => {
    const send = vi.fn().mockRejectedValue(refusal("already_sent", "You have already challenged this answer."))
    const { d, spies } = deps({ send })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(types(spies)).toEqual(["sending", "sent"])
    expect(spies.invalidate).toHaveBeenCalledTimes(1)
    expect(spies.reconcile).not.toHaveBeenCalled()
    expect(spies.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
    expect(d.held.current.has("qr-8")).toBe(false)
  })

  it("any other refusal on the resend closes the sheet and says the server's sentence", async () => {
    const send = vi.fn().mockRejectedValue(refusal("limit", "You have used all 3 challenges on this paper."))
    const { d, spies } = deps({ send })
    d.held.current.add("qr-8")
    await retryChallenge(d, u)
    expect(types(spies)).toEqual(["checking", "refused"])
    expect(spies.invalidate).toHaveBeenCalledTimes(1)
    expect(spies.toast.mock.calls).toEqual([["You have used all 3 challenges on this paper."]])
    expect(d.held.current.has("qr-8")).toBe(false)
  })

  it.each([0, 408, 500, 503])("a resend that fails with %s stays unresolved with the draft, and is not read again or posted again", async (status) => {
    const send = vi.fn().mockRejectedValue(new ApiError(status, "x"))
    const { d, spies } = deps({ send })
    d.held.current.add("qr-8")
    await retryChallenge(d, u)
    expect(send).toHaveBeenCalledTimes(1)
    expect(spies.reconcile).toHaveBeenCalledTimes(1)
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "unconfirmed", ...u, message: NOT_SEEN_YET })
    expect(spies.toast).not.toHaveBeenCalled()
    expect(d.held.current.has("qr-8")).toBe(true)
    expect(d.guard.current).toBe(false)
  })

  it("a cooldown (429) on the resend keeps the hold with the same sentence a first send gets", async () => {
    const first = deps({ send: vi.fn().mockRejectedValue(new ApiError(429, "slow down")) })
    await submitChallenge(first.d, "qr-8", "reason", false)
    const sentence = first.spies.dispatch.mock.calls.at(-1)?.[0].message as string
    const send = vi.fn().mockRejectedValue(new ApiError(429, "slow down"))
    const { d, spies } = deps({ send })
    d.held.current.add("qr-8")
    await retryChallenge(d, u)
    expect(sentence).toBe("Slow down for a moment. Wait a little, then try again.")
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "unconfirmed", ...u, message: sentence })
    expect(spies.toast).not.toHaveBeenCalled()
    expect(d.held.current.has("qr-8")).toBe(true)
    expect(d.guard.current).toBe(false)
    await submitChallenge(d, u.rowId, u.reason, u.ticked)
    expect(send).toHaveBeenCalledTimes(1)
  })

  it("is one at a time: a press while a check or send is in flight does nothing", async () => {
    const { d, spies } = deps()
    d.guard.current = true
    await retryChallenge(d, u)
    expect(spies.reconcile).not.toHaveBeenCalled()
    expect(spies.send).not.toHaveBeenCalled()
    expect(spies.dispatch).not.toHaveBeenCalled()
  })

  it("rapid presses: three presses during the read, and more during the post, make one read and one post", async () => {
    let finishRead: (v: PaperResult) => void = () => {}
    let finishPost: (v: unknown) => void = () => {}
    const reconcile = vi.fn(() => new Promise<PaperResult>((resolve) => { finishRead = resolve }))
    const send = vi.fn(() => new Promise((resolve) => { finishPost = resolve }))
    const { d, spies } = deps({ reconcile, send })
    d.held.current.add("qr-8")
    const presses = [retryChallenge(d, u), retryChallenge(d, u), retryChallenge(d, u)]
    expect(reconcile).toHaveBeenCalledTimes(1)
    finishRead(serverSays(null))
    await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(1))
    presses.push(retryChallenge(d, u), submitChallenge(d, "qr-8", "I showed the working", true))
    finishPost({})
    await Promise.all(presses)
    expect(reconcile).toHaveBeenCalledTimes(1)
    expect(send).toHaveBeenCalledTimes(1)
    expect(spies.toast).toHaveBeenCalledTimes(1)
    expect(d.guard.current).toBe(false)
  })

  it("a throw after the resend went is a fault of ours: it propagates and is not read as a failed send", async () => {
    const toast = vi.fn(() => { throw new Error("toaster gone") })
    const { d, spies } = deps({ toast })
    d.held.current.add("qr-8")
    await expect(retryChallenge(d, u)).rejects.toThrow("toaster gone")
    expect(spies.send).toHaveBeenCalledTimes(1)
    expect(types(spies)).toEqual(["checking", "sent"])
    expect(d.guard.current).toBe(false)
  })
})

describe("regression: dismiss and reopen the same answer while its send is unresolved", () => {
  /* The real reducer, handlers, submit and check wired together the way WinRows wires them. */
  function session(reconcileResults: Array<ResultQuestion["challenge"] | Error>, send = vi.fn().mockRejectedValue(new ApiError(504, "gateway timeout"))) {
    let state = INITIAL_FLOW
    const rows = [lowRow]
    const guard = { current: false }
    const toast = vi.fn()
    const queue = [...reconcileResults]
    const reconcile = vi.fn(async () => {
      const next = queue.shift()
      if (next instanceof Error) throw next
      return serverSays(next ?? null)
    })
    const dispatch = (event: FlowEvent) => { state = flowReducer(state, event) }
    const held = { current: new Set<string>() }
    const d: SubmitDeps = { attemptId: "a1", reviewerName: "Ms. Hanna", send, dispatch, invalidate: vi.fn(), reconcile, toast, guard, held }
    const handlers = () =>
      flowHandlers({
        rows, dispatch, navigate: vi.fn(), trigger: { current: null }, unresolved: state.unresolved,
        send: (rowId, reason, ticked) => void submitChallenge(d, rowId, reason, ticked),
        retry: (u) => void retryChallenge(d, u),
      })
    return { get state() { return state }, handlers, send, reconcile, toast, d }
  }
  const button = { tagName: "BUTTON" } as unknown as HTMLButtonElement

  it("keeps the draft and Send stays off; the first send having landed late is found by the retry's read, with no second post", async () => {
    const s = session([null, { state: "open" } as ResultQuestion["challenge"]])
    s.handlers().onChallenge(lowRow.id, button)
    s.handlers().onSend(lowRow.id, "I showed the working", true)
    await vi.waitFor(() => expect(s.state.unresolved[lowRow.id]).toBeDefined())
    expect(s.state.unresolved[lowRow.id]).toMatchObject({ reason: "I showed the working", ticked: true })

    s.handlers().onCancel()
    expect(s.state.sheetId).toBeNull()
    s.handlers().onChallenge(lowRow.id, button)
    expect(s.state.sheetId).toBe(lowRow.id)
    expect(s.state.error).toBe(NOT_SEEN_YET)
    expect(s.state.unresolved[lowRow.id]).toMatchObject({ reason: "I showed the working", ticked: true })

    s.handlers().onSend(lowRow.id, "I showed the working", true)
    expect(s.send).toHaveBeenCalledTimes(1)

    s.handlers().onRetry(lowRow.id)
    await vi.waitFor(() => expect(s.state.unresolved[lowRow.id]).toBeUndefined())
    expect(s.state.sheetId).toBeNull()
    expect(s.send).toHaveBeenCalledTimes(1)
    expect(s.toast).toHaveBeenCalledTimes(1)
    expect(s.toast).toHaveBeenCalledWith("Challenge sent. Ms. Hanna will take a look.")
  })

  it("a retry that cannot read the paper leaves it unresolved and never posts", async () => {
    const s = session([new ApiError(0, "Failed to fetch"), new ApiError(0, "Failed to fetch")])
    s.handlers().onChallenge(lowRow.id, button)
    s.handlers().onSend(lowRow.id, "reason", false)
    await vi.waitFor(() => expect(s.state.unresolved[lowRow.id]?.message).toBe(UNCONFIRMED_SEND))
    s.handlers().onCancel()
    s.handlers().onChallenge(lowRow.id, button)
    s.handlers().onRetry(lowRow.id)
    await vi.waitFor(() => expect(s.reconcile).toHaveBeenCalledTimes(2))
    await vi.waitFor(() => expect(s.state.checking).toBe(false))
    expect(s.state.unresolved[lowRow.id]).toBeDefined()
    expect(s.send).toHaveBeenCalledTimes(1)
  })

  it("a 5xx whose send never landed: Try again reads, posts the kept draft once more, and that one is sent", async () => {
    const send = vi.fn().mockRejectedValueOnce(new ApiError(503, "unavailable")).mockResolvedValueOnce({})
    const s = session([null, null], send)
    s.handlers().onChallenge(lowRow.id, button)
    s.handlers().onSend(lowRow.id, "I showed the working", true)
    await vi.waitFor(() => expect(s.state.unresolved[lowRow.id]).toBeDefined())
    expect(s.state.sheetId).toBe(lowRow.id)
    expect(s.state.unresolved[lowRow.id]).toMatchObject({ reason: "I showed the working", ticked: true })

    s.handlers().onRetry(lowRow.id)
    s.handlers().onRetry(lowRow.id)
    await vi.waitFor(() => expect(s.state.unresolved[lowRow.id]).toBeUndefined())
    expect(s.reconcile).toHaveBeenCalledTimes(2)
    expect(send).toHaveBeenCalledTimes(2)
    expect(send.mock.calls[1][0]).toEqual(send.mock.calls[0][0])
    expect(s.state.sheetId).toBeNull()
    expect(s.toast.mock.calls).toEqual([["Challenge sent. Ms. Hanna will take a look."]])
  })
})
