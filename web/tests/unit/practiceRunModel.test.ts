import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import type { PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
import {
  blankPositions,
  blankSheetCopy,
  estimatedMinutes,
  initialRunState,
  keyAction,
  leaveCopy,
  mcqTiles,
  primaryAction,
  progressDots,
  runErrorCopy,
  runReducer,
  runRedirect,
  shouldShowStart,
  startView,
} from "@/portals/student/screens/practice/run/practiceRunModel"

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
    resumeIndex: 0,
    ...over,
  }
}

describe("start and redirect", () => {
  it("shows the start screen only before any answer exists", () => {
    expect(shouldShowStart(run(), null)).toBe(true)
    expect(shouldShowStart(run({ questions: [q(1, { answerText: "x" })] }), null)).toBe(false)
    expect(shouldShowStart(run(), { q1: { answerText: "x", workingText: null, dirty: true } })).toBe(false)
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
  it("starts at the server's resume index with local dirty edits over server answers", () => {
    const state = initialRunState(run({ resumeIndex: 2, questions: [q(1, { answerText: "srv" }), q(2), q(3)] }), {
      q1: { answerText: "local", workingText: null, dirty: true },
    })
    expect(state.index).toBe(2)
    expect(state.answers.q1.answerText).toBe("local")
  })

  it("clamps an out-of-range resume index to the last question", () => {
    expect(initialRunState(run({ resumeIndex: 9 }), null).index).toBe(2)
    expect(initialRunState(run({ resumeIndex: -1 }), null).index).toBe(0)
  })

  it("seeds flags from the server", () => {
    const state = initialRunState(run({ questions: [q(1), q(2, { flagged: true }), q(3)] }), null)
    expect(state.flagged).toEqual({ q2: true })
  })

  it("records answers per field and keeps the other field", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "answer", questionRef: "q1", field: "workingText", value: "2a" })
    state = runReducer(state, { type: "answer", questionRef: "q1", field: "answerText", value: "6" })
    expect(state.answers.q1).toEqual({ answerText: "6", workingText: "2a" })
  })

  it("next and skip move on, and goTo clamps", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "next" })
    expect(state.index).toBe(1)
    state = runReducer(state, { type: "skip" })
    expect(state.index).toBe(2)
    state = runReducer(state, { type: "next" })
    expect(state.index).toBe(2)
    state = runReducer(state, { type: "goTo", index: 99 })
    expect(state.index).toBe(2)
    expect(runReducer(state, { type: "goTo", index: -4 }).index).toBe(0)
  })

  it("toggles a flag", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "flag", questionRef: "q2", flagged: true })
    expect(state.flagged.q2).toBe(true)
    state = runReducer(state, { type: "flag", questionRef: "q2", flagged: false })
    expect(state.flagged.q2).toBe(false)
  })

  it("sheets open and close, and a submit failure closes them with the message until it is cleared", () => {
    let state = initialRunState(run(), null)
    state = runReducer(state, { type: "openSheet", sheet: "leave" })
    expect(state.sheet).toBe("leave")
    state = runReducer(state, { type: "submitFailed", message: "nope" })
    expect(state.sheet).toBeNull()
    expect(state.submitError).toBe("nope")
    expect(runReducer(state, { type: "clearSubmitError" }).submitError).toBeNull()
  })
})

describe("header", () => {
  it("marks the current dot and the answered ones", () => {
    const r = run({ questions: [q(1, { answerText: "6" }), q(2), q(3)] })
    const state = { ...initialRunState(r, null), index: 1 }
    expect(progressDots(r, state).map((d) => d.tone)).toEqual(["done", "now", "todo"])
    expect(progressDots(r, state)[1].label).toBe("Question 2 of 3")
  })

  it("counts a question answered once any field has text, from the live answers", () => {
    const r = run()
    const state = { ...initialRunState(r, null), answers: { q2: { answerText: " ", workingText: null }, q3: { answerText: null, workingText: "2a" } } }
    expect(progressDots(r, state).map((d) => d.tone)).toEqual(["now", "todo", "done"])
  })
})

describe("answering", () => {
  it("labels MCQ tiles A to D and hides a body equal to its letter", () => {
    expect(mcqTiles(["A", "B"])).toEqual([
      { letter: "A", option: "A", body: null },
      { letter: "B", option: "B", body: null },
    ])
    expect(mcqTiles(["(4, -6)"])[0]).toEqual({ letter: "A", option: "(4, -6)", body: "(4, -6)" })
  })
})

describe("primary action", () => {
  it("is Next question on every question but the last, whatever the answer", () => {
    const r = run()
    const state = initialRunState(r, null)
    expect(primaryAction(r, state)).toEqual({ kind: "next", label: "Next question" })
    const typed = { ...state, answers: { q1: { answerText: "x", workingText: null } } }
    expect(primaryAction(r, typed)).toEqual({ kind: "next", label: "Next question" })
    expect(primaryAction(r, { ...typed, index: 1 })).toEqual({ kind: "next", label: "Next question" })
  })

  it("is See my result on the last question, answered or blank", () => {
    const r = run()
    const state = { ...initialRunState(r, null), index: 2 }
    expect(primaryAction(r, state)).toEqual({ kind: "finish", label: "See my result" })
    const typed = { ...state, answers: { q3: { answerText: "x", workingText: null } } }
    expect(primaryAction(r, typed)).toEqual({ kind: "finish", label: "See my result" })
  })

  it("is See my result for a one-question set", () => {
    const r = run({ questions: [q(1)] })
    expect(primaryAction(r, initialRunState(r, null))).toEqual({ kind: "finish", label: "See my result" })
  })

  it("resumes on the server's resume index, so a half-done set offers the right button", () => {
    const r = run({ resumeIndex: 2, questions: [q(1, { answerText: "a" }), q(2, { answerText: "b" }), q(3)] })
    const state = initialRunState(r, null)
    expect(state.index).toBe(2)
    expect(primaryAction(r, state).kind).toBe("finish")
  })
})

describe("sheets and copy", () => {
  it("lists the questions with no answer, from live answers", () => {
    const r = run()
    const state = { ...initialRunState(r, null), answers: { q1: { answerText: "x", workingText: null } } }
    expect(blankPositions(r, state)).toEqual([2, 3])
  })

  it("counts working text alone as an answer, and whitespace as blank", () => {
    const r = run()
    const state = {
      ...initialRunState(r, null),
      answers: { q1: { answerText: null, workingText: "2a = (6, 8)" }, q2: { answerText: "  ", workingText: null } },
    }
    expect(blankPositions(r, state)).toEqual([2, 3])
  })

  it("finds no blank question when every question has an answer", () => {
    const r = run({ questions: [q(1, { answerText: "a" }), q(2, { answerText: "b" })] })
    expect(blankPositions(r, initialRunState(r, null))).toEqual([])
  })

  it("words the blank sheet for one and for many", () => {
    expect(blankSheetCopy([5])).toEqual({ title: "One question left blank", body: "Question 5 has no answer. Blank answers score 0.", go: "Go to question 5" })
    expect(blankSheetCopy([2, 4, 5])).toEqual({ title: "3 questions left blank", body: "Questions 2, 4 and 5 have no answers. Blank answers score 0.", go: "Go to question 2" })
  })

  it("words the leave sheet", () => {
    expect(leaveCopy(4)).toBe("Your answers are saved. Pick up at question 4 any time from Home.")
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
    expect(keyAction("Enter", { ...ctx, blocked: true })).toBeNull()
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
