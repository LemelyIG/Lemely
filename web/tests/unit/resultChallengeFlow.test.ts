import { describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import {
  INITIAL_FLOW,
  UNCONFIRMED_SEND,
  challengeFailure,
  challengeLanded,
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
    expect(f.kind).toBe("failed")
    expect(f.message).toMatch(/connection/i)
    expect(f.message).not.toMatch(/was sent|has been sent/i)
  })

  it("anything else is a failure that says trying again is safe or says nothing wrong about the student", () => {
    const f = challengeFailure(new Error("boom"))
    expect(f.kind).toBe("failed")
    expect(f.message).not.toContain("boom")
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

  it("a network failure is surfaced inline, never swallowed, and the student can send again", async () => {
    const send = vi.fn().mockRejectedValueOnce(new ApiError(0, "Failed to fetch")).mockResolvedValueOnce({})
    const { d, spies } = deps({ send })
    await submitChallenge(d, "qr-8", "reason", false)
    const last = spies.dispatch.mock.calls.at(-1)?.[0]
    expect(last.type).toBe("failed")
    expect(last.message).toMatch(/connection/i)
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

  it("if the challenge did not land, the sheet stays open with the message, nothing is announced as sent, and the draft is kept", async () => {
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(new ApiError(503, "bad gateway")) })
    await submitChallenge(d, "qr-8", "reason", false)
    const last = spies.dispatch.mock.calls.at(-1)?.[0]
    expect(types(spies)).toEqual(["sending", "checking", "failed"])
    expect(last.message).toBe(challengeFailure(new ApiError(503, "bad gateway")).message)
    for (const closing of ["sent", "refused", "cancel"]) expect(types(spies)).not.toContain(closing)
    expect(spies.toast).not.toHaveBeenCalled()
    expect(d.guard.current).toBe(false)
  })

  it("if the check itself fails, it says it cannot tell, keeps the sheet and draft, and does not invite a second send", async () => {
    const reconcile = vi.fn().mockRejectedValue(new ApiError(0, "Failed to fetch"))
    const { d, spies } = deps({ send: vi.fn().mockRejectedValue(new ApiError(504, "timeout")), reconcile })
    await submitChallenge(d, "qr-8", "reason", false)
    expect(types(spies)).toEqual(["sending", "checking", "failed"])
    expect(spies.dispatch).toHaveBeenLastCalledWith({ type: "failed", message: UNCONFIRMED_SEND })
    expect(UNCONFIRMED_SEND).not.toMatch(/try again/i)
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

describe("flowHandlers: what each control does", () => {
  const setup = (rows: WinRow[] = [lowRow, confidentRow]) => {
    const dispatch = vi.fn()
    const navigate = vi.fn()
    const send = vi.fn()
    const trigger: { current: HTMLButtonElement | null } = { current: null }
    return { dispatch, navigate, send, trigger, handlers: flowHandlers({ rows, dispatch, trigger, navigate, send }) }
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
