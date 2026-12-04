import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import type { PracticeCheck, PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
import {
  blankPositions,
  blankSheetCopy,
  canCheck,
  checkIsFullMarks,
  enterTarget,
  estimatedMinutes,
  initialRunState,
  keyAction,
  leaveCopy,
  limitRevealView,
  marksLabel,
  mcqTiles,
  primaryAction,
  progressDots,
  revealView,
  runErrorCopy,
  runReducer,
  runRedirect,
  shouldShowStart,
  startView,
  wonMeta,
  holdLockedDrafts,
  releasableDrafts,
  submitFailureMessage,
  SUBMIT_STILL_CHECKING,
} from "@/portals/student/screens/practice/run/practiceRunModel"
import { studentSaveFailureMessage } from "@/lib/studentOutcome"

function q(position: number, over: Partial<PracticeRunQuestion> = {}): PracticeRunQuestion {
  return {
    questionRef: `q${position}`,
    position,
    topic: "Vectors",
    questionType: "calculation",
    prompt: `Prompt ${position}`,
    totalMarks: 2,
    mcqOptions: null,
    answerText: null,
    workingText: null,
    flagged: false,
    check: null,
    ...over,
  }
}

function check(ref: string, awarded: number | null, max: number, over: Partial<PracticeCheck> = {}): PracticeCheck {
  return {
    questionRef: ref,
    status: "checked",
    awardedMarks: awarded,
    maximumMarks: max,
    points: [],
    correctOption: null,
    feedback: null,
    needsTeacherReview: false,
    error: null,
    combo: 0,
    bestCombo: 0,
    wonMarks: 0,
    ...over,
  }
}

function run(over: Partial<PracticeRun> = {}): PracticeRun {
  return {
    assignmentId: "a1",
    subjectCode: "0580",
    title: "Mathematics practice",
    focusTopic: "Vectors",
    includedTopics: ["Vectors"],
    submissionStatus: "in_progress",
    marksToWin: 9,
    totalMarks: 13,
    questions: [q(1), q(2), q(3)],
    combo: 0,
    bestCombo: 0,
    wonMarks: 0,
    resumeIndex: 0,
    ...over,
  }
}

describe("start and redirect", () => {
  it("shows the start screen only before any answer or check exists", () => {
    expect(shouldShowStart(run(), null)).toBe(true)
    expect(shouldShowStart(run({ questions: [q(1, { answerText: "x" })] }), null)).toBe(false)
    expect(shouldShowStart(run(), { q1: { answerText: "x", workingText: null, dirty: true } })).toBe(false)
    expect(shouldShowStart(run({ questions: [q(1, { check: check("q1", 1, 2) })] }), null)).toBe(false)
    expect(shouldShowStart(run({ submissionStatus: "submitted" }), null)).toBe(false)
  })

  it("sends a submitted or marked run to its result", () => {
    expect(runRedirect(run({ submissionStatus: "submitted" }))).toBe("result")
    expect(runRedirect(run({ submissionStatus: "marked" }))).toBe("result")
    expect(runRedirect(run())).toBeNull()
  })

  it("estimates minutes from marks and builds the start copy", () => {
    expect(estimatedMinutes([q(1, { totalMarks: 13 })])).toBe(10)
    expect(estimatedMinutes([q(1, { totalMarks: 1 })])).toBe(1)
    const view = startView(run(), "Mathematics")
    expect(view.title).toBe("Vectors")
    expect(view.sub).toBe("Mathematics · 3 questions · about 5 min")
    expect(view.goal).toEqual({ value: "+9", title: "marks to win back", sub: "What Vectors cost you on your last paper" })
    expect(view.covers).toEqual(["Vectors"])
    expect(startView(run({ focusTopic: null, marksToWin: null }), "Mathematics").title).toBe("Mathematics")
    expect(startView(run({ marksToWin: null }), "Mathematics").goal).toBeNull()
  })
})

describe("reducer", () => {
  it("starts at the server's resume index with server answers under dirty local edits", () => {
    const state = initialRunState(run({ resumeIndex: 2, questions: [q(1, { answerText: "srv" }), q(2), q(3)] }), {
      q1: { answerText: "local", workingText: null, dirty: true },
    })
    expect(state.index).toBe(2)
    expect(state.answers.q1.answerText).toBe("local")
  })

  it("records a check, opens the reveal, and takes combo and won marks from the server", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "checkUpdated", check: check("q1", 2, 2, { combo: 1, bestCombo: 1, wonMarks: 2 }) })
    expect(state.revealRef).toBe("q1")
    expect([state.combo, state.bestCombo, state.wonMarks]).toEqual([1, 1, 2])
    state = runReducer(state, { type: "next" })
    expect(state.revealRef).toBeNull()
    expect(state.index).toBe(1)
  })

  it("keeps the newer totals when an older check response arrives later", () => {
    const state = initialRunState(run(), null)
    const newer = runReducer(state, { type: "checkUpdated", check: check("q2", 2, 2, { combo: 2, bestCombo: 2, wonMarks: 4 }) })
    const older = check("q1", 2, 2, { combo: 1, bestCombo: 1, wonMarks: 2 })
    const result = runReducer(newer, { type: "checkUpdated", check: older })
    expect([result.combo, result.bestCombo, result.wonMarks]).toEqual([2, 2, 4])
    expect(result.checks.q1).toEqual(older)
  })

  it("a timed-out check reads as failed locally", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "checkUpdated", check: check("q1", null, 2, { status: "checking" }) })
    state = runReducer(state, { type: "checkTimedOut", questionRef: "q1" })
    expect(state.checks.q1.status).toBe("failed")
  })

  it("R6: the still-being-checked refusal clears when a check settles or times out", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "checkUpdated", check: check("q1", null, 2, { status: "checking" }) })
    state = runReducer(state, { type: "submitFailed", message: SUBMIT_STILL_CHECKING })
    const timedOut = runReducer(state, { type: "checkTimedOut", questionRef: "q1" })
    expect(timedOut.submitError).toBeNull()
    const settled = runReducer(state, { type: "checkUpdated", check: check("q1", 2, 2) })
    expect(settled.submitError).toBeNull()
  })

  it("N4: a settling check keeps an unrelated submit error", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "checkUpdated", check: check("q1", null, 2, { status: "checking" }) })
    state = runReducer(state, { type: "submitFailed", message: "We couldn't save that." })
    expect(runReducer(state, { type: "checkTimedOut", questionRef: "q1" }).submitError).toBe("We couldn't save that.")
    expect(runReducer(state, { type: "checkUpdated", check: check("q1", 2, 2) }).submitError).toBe("We couldn't save that.")
  })

  it("N4: the server's still-being-checked 422 gets its own message; other failures keep the generic one", () => {
    expect(submitFailureMessage(new ApiError(422, SUBMIT_STILL_CHECKING, SUBMIT_STILL_CHECKING))).toBe(SUBMIT_STILL_CHECKING)
    expect(submitFailureMessage(new ApiError(422, "Submission is already submitted", "Submission is already submitted")))
      .toBe(studentSaveFailureMessage(new ApiError(422, "x")))
    expect(submitFailureMessage(new Error("boom"))).toBe(studentSaveFailureMessage(new Error("boom")))
  })

  it("N2: restoreDraft puts a whole held draft back as the question's answer", () => {
    const state = runReducer(initialRunState(run(), null), { type: "restoreDraft", questionRef: "q1", answer: { answerText: "draft", workingText: "w" } })
    expect(state.answers.q1).toEqual({ answerText: "draft", workingText: "w" })
  })

  it("skip moves on without a check, and goTo clamps", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "skip" })
    expect(state.index).toBe(1)
    state = runReducer(state, { type: "goTo", index: 99 })
    expect(state.index).toBe(2)
  })

  it("sheets open and close, and a submit failure closes them with the message", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "openSheet", sheet: "leave" })
    expect(state.sheet).toBe("leave")
    state = runReducer(state, { type: "submitFailed", message: "nope" })
    expect(state.sheet).toBeNull()
    expect(state.submitError).toBe("nope")
  })
})

describe("header", () => {
  it("colours dots by result and marks the current one", () => {
    const r = run({ questions: [q(1, { check: check("q1", 2, 2) }), q(2, { check: check("q2", 1, 2) }), q(3, { check: check("q3", 0, 2) })] })
    const state = { ...initialRunState(r, null), index: 1 }
    expect(progressDots(r, state).map((d) => d.tone)).toEqual(["ok", "now", "no"])
    expect(progressDots(r, state)[1].label).toBe("Question 2 of 3")
  })

  it("counts marks won against the target, or against the set when there is none", () => {
    const state = { ...initialRunState(run(), null), wonMarks: 4 }
    expect(wonMeta(run(), state)).toEqual({ won: 4, target: 9, pct: 4 / 9, suffix: "of 9 marks back" })
    expect(wonMeta(run({ marksToWin: null }), state).suffix).toBe("of 13 marks")
    expect(wonMeta(run({ marksToWin: 2 }), state).pct).toBe(1)
  })
})

describe("answering", () => {
  it("picks the input kind and when Check is enabled", () => {
    expect(canCheck(q(1), { answerText: " ", workingText: null })).toBe(false)
    expect(canCheck(q(1), { answerText: null, workingText: "2a = (6, 8)" })).toBe(true)
  })

  it("labels MCQ tiles A to D and hides a body equal to its letter", () => {
    expect(mcqTiles(["A", "B"])).toEqual([
      { letter: "A", option: "A", body: null },
      { letter: "B", option: "B", body: null },
    ])
    expect(mcqTiles(["(4, -6)"])[0]).toEqual({ letter: "A", option: "(4, -6)", body: "(4, -6)" })
  })

  it("chooses the footer action", () => {
    const r = run()
    const state = initialRunState(r, null)
    expect(primaryAction(r, state, true)).toEqual({ kind: "check", label: "Check", disabled: true })
    const typed = { ...state, answers: { q1: { answerText: "x", workingText: null } } }
    expect(primaryAction(r, typed, true)).toEqual({ kind: "check", label: "Check", disabled: false })
    expect(primaryAction(r, typed, false)).toEqual({ kind: "waitOnline", label: "Check when online", disabled: true })
    const checked = { ...typed, checks: { q1: check("q1", 1, 2) } }
    expect(primaryAction(r, checked, true)).toEqual({ kind: "next", label: "Next question", disabled: false })
    const last = { ...checked, index: 2, checks: { ...checked.checks, q3: check("q3", 1, 2) } }
    expect(primaryAction(r, last, true)).toEqual({ kind: "finish", label: "See my result", disabled: false })
    const failed = { ...typed, checks: { q1: check("q1", null, 2, { status: "failed" }) } }
    expect(primaryAction(r, failed, true)).toEqual({ kind: "check", label: "Try again", disabled: false })
  })
})

describe("reveal", () => {
  it("right, with a combo line only from 2 in a row", () => {
    expect(revealView(check("q1", 1, 1, { combo: 3 }), "mcq")).toMatchObject({
      kind: "ok", title: "Spot on", marks: "+1 mark", comboLine: "3 in a row", mood: "happy",
    })
    expect(revealView(check("q1", 2, 2, { combo: 1 }), "calculation")).toMatchObject({ comboLine: null, mood: null })
  })

  it("part marks, no marks, checking and failed", () => {
    expect(revealView(check("q1", 2, 3), "calculation")).toMatchObject({ kind: "part", title: "So close", badge: "2/3", marks: "+2 marks", showChallenge: true })
    expect(revealView(check("q1", 0, 1, { correctOption: "C" }), "mcq")).toMatchObject({ kind: "zero", title: "No marks this time", badge: "0/1", answerLine: "The answer is C" })
    expect(revealView(check("q1", null, 3, { status: "checking" }), "calculation")).toMatchObject({ kind: "wait", title: "Checking your working…", mood: "thinking" })
    expect(revealView(check("q1", null, 3, { status: "failed" }), "calculation")).toMatchObject({ kind: "failed", title: "Couldn't check this one" })
  })

  it("says when a teacher will look again", () => {
    expect(revealView(check("q1", 1, 3, { needsTeacherReview: true }), "calculation")?.reviewLine).toBe("Teacher will check this one")
  })
})

describe("sheets and copy", () => {
  it("lists blank questions that were never checked", () => {
    const r = run()
    const state = { ...initialRunState(r, null), answers: { q1: { answerText: "x", workingText: null } }, checks: { q1: check("q1", 1, 2) } }
    expect(blankPositions(r, state)).toEqual([2, 3])
  })

  it("words the blank sheet for one and for many", () => {
    expect(blankSheetCopy([5])).toEqual({ title: "One question left blank", body: "Question 5 has no answer. Blank answers score 0.", go: "Go to question 5" })
    expect(blankSheetCopy([2, 4, 5])).toEqual({ title: "3 questions left blank", body: "Questions 2, 4 and 5 have no answers. Blank answers score 0.", go: "Go to question 2" })
  })

  it("words the leave sheet and pluralises marks", () => {
    expect(leaveCopy(4)).toBe("Your answers are saved. Pick up at question 4 any time from Home.")
    expect(marksLabel(1)).toBe("+1 mark")
    expect(marksLabel(0)).toBe("+0 marks")
  })
})

describe("keyboard", () => {
  const ctx = { kind: "mcq" as const, optionCount: 4, blocked: false, inTextField: false, inTextarea: false }
  it("maps A–D to options and Enter to the primary action", () => {
    expect(keyAction("b", ctx)).toEqual({ type: "choose", index: 1 })
    expect(keyAction("E", ctx)).toBeNull()
    expect(keyAction("Enter", ctx)).toEqual({ type: "primary" })
  })
  it("ignores letters while typing, Enter in a textarea, and everything while a sheet is open", () => {
    expect(keyAction("a", { ...ctx, inTextField: true })).toBeNull()
    expect(keyAction("Enter", { ...ctx, inTextField: true })).toEqual({ type: "primary" })
    expect(keyAction("Enter", { ...ctx, inTextField: true, inTextarea: true })).toBeNull()
    expect(keyAction("a", { ...ctx, blocked: true })).toBeNull()
  })
})

describe("Enter while the reveal is open", () => {
  it("retries a failed check instead of skipping it", () => {
    expect(enterTarget("failed", false)).toBe("retry")
  })
  it("moves on from a marked or limited reveal", () => {
    for (const kind of ["ok", "part", "zero", "limit"] as const) expect(enterTarget(kind, false)).toBe("next")
  })
  it("leaves a focused button to its own click, so Check it later stays reachable", () => {
    for (const kind of [null, "wait", "ok", "part", "zero", "limit", "failed"] as const) expect(enterTarget(kind, true)).toBe("native")
  })
  it("keeps the primary action while waiting or with no reveal", () => {
    expect(enterTarget("wait", false)).toBe("primary")
    expect(enterTarget(null, false)).toBe("primary")
  })
})

describe("full-marks check (the right tile turns green)", () => {
  it("is true only for a checked answer that earned every mark", () => {
    expect(checkIsFullMarks(check("q1", 1, 1))).toBe(true)
    expect(checkIsFullMarks(check("q1", 2, 3))).toBe(false)
    expect(checkIsFullMarks(check("q1", 0, 1))).toBe(false)
    expect(checkIsFullMarks(check("q1", null, 1, { status: "checking" }))).toBe(false)
    expect(checkIsFullMarks(check("q1", 1, 1, { status: "failed" }))).toBe(false)
    expect(checkIsFullMarks(undefined)).toBe(false)
  })
})

describe("errors", () => {
  it("maps 403, 404 and anything else to the ER frame copy", () => {
    expect(runErrorCopy(new ApiError(403, "x"))).toMatchObject({ title: "This set isn't yours", retry: false })
    expect(runErrorCopy(new ApiError(404, "x"))).toMatchObject({ title: "We couldn't find this set", retry: false })
    expect(runErrorCopy(new Error("boom"))).toMatchObject({
      title: "We couldn't load this set",
      body: "Check your connection, then try again. Nothing you answered is lost.",
      retry: true,
    })
  })
})

describe("check limit reached", () => {
  it("records the refusal, opens the reveal, and leaves the check state alone", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "checkLimitReached", questionRef: "q1" })
    expect(state.limited.q1).toBe(true)
    expect(state.revealRef).toBe("q1")
    expect(state.checks.q1).toBeUndefined()
  })

  it("says to try this one later and lets the student move on", () => {
    const r = run()
    const state = runReducer(initialRunState(r, null), { type: "checkLimitReached", questionRef: "q1" })
    expect(limitRevealView()).toMatchObject({ kind: "limit", title: "Try this one later" })
    expect(primaryAction(r, state, true)).toEqual({ kind: "next", label: "Next question", disabled: false })
    const last = { ...state, index: 2, limited: { q3: true as const } }
    expect(primaryAction(r, last, true)).toEqual({ kind: "finish", label: "See my result", disabled: false })
  })

  it("a later successful check clears the limit", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "checkLimitReached", questionRef: "q1" })
    state = runReducer(state, { type: "checkUpdated", check: check("q1", 1, 2) })
    expect(state.limited.q1).toBeUndefined()
  })
})

describe("held drafts (N1, N2)", () => {
  const draft = (answerText: string, dirty = true) => ({ answerText, workingText: null, dirty })
  const locked = run({
    questions: [
      q(1, { answerText: "srv1", check: check("q1", null, 2, { status: "checking" }) }),
      q(2, { answerText: "srv2", check: check("q2", 1, 2) }),
      q(3, { answerText: "srv3" }),
    ],
  })

  it("moves a locked question's dirty draft to held and gives the cache the server answer", () => {
    const out = holdLockedDrafts(locked, { q1: draft("d1"), q2: draft("d2"), q3: draft("d3") }, {})
    expect(out.cache).toEqual({ q1: draft("srv1", false), q2: draft("srv2", false), q3: draft("d3") })
    expect(out.held).toEqual({ q1: draft("d1"), q2: draft("d2") })
  })

  it("leaves clean entries and unlocked drafts alone, returning the same objects when nothing moves", () => {
    const cache = { q1: draft("srv1", false), q3: draft("d3") }
    const held = { q1: draft("older") }
    const out = holdLockedDrafts(locked, cache, held)
    expect(out.cache).toBe(cache)
    expect(out.held).toBe(held)
  })

  it("a newer dirty draft replaces an older held one", () => {
    expect(holdLockedDrafts(locked, { q1: draft("newer") }, { q1: draft("older") }).held).toEqual({ q1: draft("newer") })
  })

  it("only drafts whose question is no longer checking or checked can be released", () => {
    const checks = {
      q1: check("q1", null, 2, { status: "checking" }),
      q2: check("q2", 1, 2),
      q3: check("q3", null, 2, { status: "failed" }),
    }
    expect(releasableDrafts({ q1: draft("a"), q2: draft("b"), q3: draft("c"), q4: draft("d") }, checks)).toEqual(["q3", "q4"])
  })
})
