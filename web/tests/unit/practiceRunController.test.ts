// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, createElement } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import { answerCacheKey, readCachedAnswers } from "@/components/quiz/quizTakerData"
import { practiceRunKeys } from "@/lib/hooks/usePracticeRunApi"
import { studentSaveFailureMessage } from "@/lib/studentOutcome"
import type { PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
import { PracticeRun as PracticeRunScreen } from "@/portals/student/screens/practice/run/PracticeRun"
import { PracticeStart } from "@/portals/student/screens/practice/run/PracticeStart"
import { usePracticeRunController } from "@/portals/student/screens/practice/run/usePracticeRunController"

const api = vi.hoisted(() => ({ save: vi.fn(), submit: vi.fn(), flag: vi.fn(), toast: vi.fn(), navigate: vi.fn(), fetchRun: vi.fn() }))
vi.mock("react-router-dom", () => ({ useNavigate: () => api.navigate }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: api.toast }) }))
vi.mock("@/lib/online", () => ({ useOnlineStatus: () => true }))
vi.mock("@/lib/hooks/usePlacementApi", () => ({
  useSaveQuizAnswer: () => ({ mutateAsync: api.save }),
  useSubmitQuiz: () => ({ mutateAsync: api.submit }),
}))
vi.mock("@/lib/practiceRunApi", () => ({ putPracticeFlag: api.flag, fetchPracticeRun: api.fetchRun, fetchPracticeSummary: vi.fn() }))

function deferred() {
  let release!: () => void
  const promise = new Promise<void>((resolve) => { release = resolve })
  return { release, promise }
}

const question = (questionRef: string, overrides?: Partial<PracticeRunQuestion>): PracticeRunQuestion => ({
  questionRef, position: questionRef === "q1" ? 1 : 2, topic: null, questionType: "calculation", prompt: "Question", totalMarks: 1,
  mcqOptions: null, answerText: null, workingText: null, flagged: false, ...overrides,
})
const run = (q1 = question("q1")): PracticeRun => ({
  assignmentId: "a1", subjectCode: "math", title: "Practice", focusTopic: null, includedTopics: [],
  submissionStatus: "in_progress", marksToWin: null, totalMarks: 2, questions: [q1, question("q2", { answerText: "second" })],
  resumeIndex: 0,
})

let ctl: ReturnType<typeof usePracticeRunController>
function Probe({ snapshot }: { snapshot: PracticeRun }) {
  ctl = usePracticeRunController(snapshot)
  return null
}
let root: ReturnType<typeof createRoot>
let client: QueryClient
async function open(snapshot = client.getQueryData<PracticeRun>(practiceRunKeys.run("a1"))!) {
  await act(async () => root.render(createElement(QueryClientProvider, { client }, createElement(Probe, { snapshot }))))
}
async function close() {
  await act(async () => root.render(null))
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  vi.useFakeTimers()
  const storage = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
    removeItem: (key: string) => storage.delete(key),
  })
  root = createRoot(document.body.appendChild(document.createElement("div")))
  client = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } })
  client.setQueryData(practiceRunKeys.run("a1"), run())
})
afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  document.body.replaceChildren()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const savedBodies = () => api.save.mock.calls.map(([arg]) => arg.body.answerText)

describe("practice keyboard interaction", () => {
  it("I4: arrows select and focus the next Start radio", async () => {
    await act(async () => root.render(createElement(PracticeStart, { run: run(), subjectName: "Math", onStart: vi.fn(), onPrint: vi.fn(), onClose: vi.fn() })))
    const radios = document.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    radios[0].focus()
    await act(async () => { radios[0].dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true })) })
    expect(radios[1].getAttribute("aria-checked")).toBe("true")
    expect(document.activeElement).toBe(radios[1])
  })

  it("I4: ignores letters pressed outside the MCQ and focuses the new prompt after Next question", async () => {
    const snapshot = run(question("q1", { questionType: "mcq", mcqOptions: ["A", "B"] }))
    api.save.mockImplementation(({ body }) => body)
    const outside = document.body.appendChild(document.createElement("button"))
    await act(async () => root.render(createElement(QueryClientProvider, { client }, createElement(PracticeRunScreen, { run: snapshot }))))
    outside.focus()
    await act(async () => { outside.dispatchEvent(new KeyboardEvent("keydown", { key: "a", bubbles: true })) })
    const radios = document.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    expect(radios[0].getAttribute("aria-checked")).toBe("false")
    await act(async () => { radios[0].dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true })) })
    expect(radios[1].getAttribute("aria-checked")).toBe("true")
    const button = (label: string) => [...document.querySelectorAll("button")].find((b) => b.textContent?.startsWith(label))!
    expect(button("Check")).toBeUndefined()
    const next = button("Next question")
    next.focus()
    await act(async () => { next.click() })
    expect(document.activeElement?.textContent).toContain("Question 2 · 1 mark")
    expect(button("See my result")).toBeDefined()
    expect(button("Next question")).toBeUndefined()
  })

  it("Enter in the answer field moves on to the next question", async () => {
    api.save.mockImplementation(({ body }) => body)
    await act(async () => root.render(createElement(QueryClientProvider, { client }, createElement(PracticeRunScreen, { run: run() }))))
    const field = document.querySelector<HTMLInputElement>("input")!
    field.focus()
    await act(async () => { field.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true })) })
    expect(document.activeElement?.textContent).toContain("Question 2 · 1 mark")
    expect(api.submit).not.toHaveBeenCalled()
  })
})

describe("practice run flow", () => {
  it("offers Next question, then See my result on the last question, whatever is typed", async () => {
    await open()
    expect(ctl.primary).toEqual({ kind: "next", label: "Next question" })
    await act(async () => ctl.onPrimary())
    expect(ctl.state.index).toBe(1)
    expect(ctl.primary).toEqual({ kind: "finish", label: "See my result" })
    expect(api.submit).not.toHaveBeenCalled()
  })

  it("moves on from a blank question without a sheet or a submit", async () => {
    await open()
    await act(async () => ctl.onPrimary())
    expect(ctl.state.index).toBe(1)
    expect(ctl.state.sheet).toBeNull()
    expect(api.submit).not.toHaveBeenCalled()
  })

  it("resumes on the server's resume index", async () => {
    await open({ ...run(question("q1", { answerText: "a" })), resumeIndex: 1 })
    expect(ctl.state.index).toBe(1)
    expect(ctl.primary.kind).toBe("finish")
  })

  it("See my result saves what was just typed before it submits, then goes to the result", async () => {
    api.save.mockImplementation(async ({ body }) => body)
    await open()
    await act(async () => ctl.onAnswer("answerText", "typed"))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(savedBodies()).toEqual(["typed"])
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(api.save.mock.invocationCallOrder[0]).toBeLessThan(api.submit.mock.invocationCallOrder[0])
    expect(api.navigate).toHaveBeenCalledWith("/student/practice/result/a1", { state: { justSubmitted: true } })
    expect(localStorage.getItem(answerCacheKey("a1"))).toBeNull()
  })

  it("does not submit when the last save fails, and says so", async () => {
    api.save.mockRejectedValue(new Error("offline"))
    await open()
    await act(async () => ctl.onAnswer("answerText", "typed"))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(api.submit).not.toHaveBeenCalled()
    expect(ctl.state.submitError).toContain("haven't submitted yet")
    expect(readCachedAnswers(localStorage, answerCacheKey("a1"))?.q1?.answerText).toBe("typed")
  })

  it("opens blank confirmation from the last question's footer, and Finish anyway submits", async () => {
    const snapshot = run(question("q1", { answerText: "answer" }))
    snapshot.questions[1] = question("q2")
    await open(snapshot)
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(ctl.state.sheet).toBe("blank")
    expect(api.submit).not.toHaveBeenCalled()
    await act(async () => ctl.finishAnyway())
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(api.navigate).toHaveBeenCalled()
  })

  it("Go to question from the blank sheet lands on the first blank one", async () => {
    const snapshot = run(question("q1"))
    snapshot.questions[1] = question("q2", { answerText: "done" })
    await open(snapshot)
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(ctl.state.sheet).toBe("blank")
    await act(async () => ctl.goToBlank())
    expect(ctl.state.index).toBe(0)
    expect(ctl.state.sheet).toBeNull()
  })

  it("keeps the footer able to retry after a submit fails", async () => {
    api.submit.mockRejectedValueOnce(new Error("network")).mockResolvedValueOnce({})
    await open(run(question("q1", { answerText: "answer" })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(ctl.state.submitError).toBe(studentSaveFailureMessage(new Error("network")))
    expect(ctl.submitting).toBe(false)
    await act(async () => ctl.onPrimary())
    expect(api.submit).toHaveBeenCalledTimes(2)
    expect(ctl.state.submitError).toBeNull()
    expect(api.navigate).toHaveBeenCalledTimes(1)
  })

  it("shows the server's refusal as a save failure like any other submit error", async () => {
    const refusal = new ApiError(422, "Submission is already submitted", "Submission is already submitted")
    api.submit.mockRejectedValue(refusal)
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(ctl.state.submitError).toBe(studentSaveFailureMessage(refusal))
  })

  describe("a submit the server already recorded", () => {
    const recorded = (status: PracticeRun["submissionStatus"]): PracticeRun => ({ ...run(question("q1", { answerText: "saved" })), submissionStatus: status })
    const toLastQuestion = async () => {
      await open(run(question("q1", { answerText: "saved" })))
      await act(async () => ctl.onGoTo(1))
    }

    it("goes to the result when the submit timed out after the server recorded it", async () => {
      api.submit.mockRejectedValue(new ApiError(0, "Failed to fetch"))
      api.fetchRun.mockResolvedValue(recorded("submitted"))
      await toLastQuestion()
      await act(async () => ctl.onPrimary())
      expect(api.submit).toHaveBeenCalledTimes(1)
      expect(api.navigate).toHaveBeenCalledWith("/student/practice/result/a1", { state: { justSubmitted: true } })
      expect(ctl.state.submitError).toBeNull()
      expect(ctl.submitting).toBe(true)
      expect(localStorage.getItem(answerCacheKey("a1"))).toBeNull()
    })

    it("goes to the result when marking already finished", async () => {
      api.submit.mockRejectedValue(new ApiError(504, "Gateway Timeout"))
      api.fetchRun.mockResolvedValue(recorded("marked"))
      await toLastQuestion()
      await act(async () => ctl.onPrimary())
      expect(api.navigate).toHaveBeenCalledWith("/student/practice/result/a1", { state: { justSubmitted: true } })
    })

    it("a retry the server refuses as already submitted goes to the result instead of failing again", async () => {
      api.submit
        .mockRejectedValueOnce(new ApiError(0, "Failed to fetch"))
        .mockRejectedValueOnce(new ApiError(422, "Submission is already submitted"))
      api.fetchRun.mockResolvedValueOnce(recorded("in_progress")).mockResolvedValueOnce(recorded("submitted"))
      await toLastQuestion()
      await act(async () => ctl.onPrimary())
      expect(ctl.state.submitError).toBe(studentSaveFailureMessage(new ApiError(0, "Failed to fetch")))
      expect(api.navigate).not.toHaveBeenCalled()
      await act(async () => ctl.onPrimary())
      expect(api.submit).toHaveBeenCalledTimes(2)
      expect(api.navigate).toHaveBeenCalledWith("/student/practice/result/a1", { state: { justSubmitted: true } })
      expect(ctl.state.submitError).toBeNull()
    })

    it("preserves unsaved edits if a save is refused after an uncertain submit", async () => {
      await open(run(question("q1", { answerText: "saved" })))
      await act(async () => ctl.onAnswer("answerText", "late"))
      await act(async () => ctl.onGoTo(1))
      api.save.mockRejectedValue(new ApiError(422, "Submission is already submitted"))
      api.fetchRun.mockResolvedValue(recorded("submitted"))
      await act(async () => ctl.onPrimary())
      expect(api.submit).not.toHaveBeenCalled()
      expect(api.navigate).not.toHaveBeenCalled()
      expect(readCachedAnswers(localStorage, answerCacheKey("a1"))?.q1).toMatchObject({ answerText: "late", dirty: true })
    })

    it("keeps the error and the retry when the server has not recorded a submit", async () => {
      api.submit.mockRejectedValue(new ApiError(504, "Gateway Timeout"))
      api.fetchRun.mockResolvedValue(recorded("in_progress"))
      await toLastQuestion()
      await act(async () => ctl.onPrimary())
      expect(ctl.state.submitError).toBe(studentSaveFailureMessage(new ApiError(504, "Gateway Timeout")))
      expect(ctl.submitting).toBe(false)
      expect(api.navigate).not.toHaveBeenCalled()
    })

    it("keeps the error when the server cannot be asked either", async () => {
      api.submit.mockRejectedValue(new ApiError(0, "Failed to fetch"))
      api.fetchRun.mockRejectedValue(new ApiError(0, "Failed to fetch"))
      await toLastQuestion()
      await act(async () => ctl.onPrimary())
      expect(ctl.state.submitError).toBe(studentSaveFailureMessage(new ApiError(0, "Failed to fetch")))
      expect(ctl.submitting).toBe(false)
      expect(api.navigate).not.toHaveBeenCalled()
    })
  })

  it("R8: stays disabled after a successful submit, so a second tap sends nothing", async () => {
    api.submit.mockResolvedValue(undefined)
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(ctl.submitting).toBe(true)
    await act(async () => ctl.onPrimary())
    expect(api.submit).toHaveBeenCalledTimes(1)
  })

  it("accepts edits on every question, including one already visited", async () => {
    api.save.mockImplementation(async ({ body }) => body)
    await open()
    await act(async () => ctl.onAnswer("answerText", "first"))
    await act(async () => ctl.onPrimary())
    await act(async () => ctl.onGoTo(0))
    await act(async () => ctl.onAnswer("answerText", "changed my mind"))
    expect(ctl.state.answers.q1.answerText).toBe("changed my mind")
    await act(async () => vi.advanceTimersByTimeAsync(600))
    expect(savedBodies().at(-1)).toBe("changed my mind")
  })

  it("ignores edits once the submit is under way", async () => {
    const submit = deferred()
    api.submit.mockImplementation(() => submit.promise)
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    await act(async () => ctl.onAnswer("answerText", "late"))
    expect(ctl.state.answers.q2.answerText).toBe("second")
    expect(ctl.locked).toBe(true)
    await act(async () => submit.release())
  })
})

describe("practice run races", () => {
  it("C1: reopens with an in-flight save acknowledged after leaving", async () => {
    const save = deferred()
    api.save.mockImplementation(async ({ body }) => { await save.promise; return { ...body, questionRef: "q1" } })
    await open()
    await act(async () => ctl.onAnswer("answerText", "saved"))
    await act(async () => vi.advanceTimersByTimeAsync(600))
    expect(api.save).toHaveBeenCalledTimes(1)
    await close()
    await act(async () => save.release())
    await open()
    expect(ctl.state.answers.q1.answerText).toBe("saved")
  })

  it("C1: reopens with the local draft when its save has not landed", async () => {
    api.save.mockRejectedValue(new Error("offline"))
    await open()
    await act(async () => ctl.onAnswer("answerText", "draft"))
    await close()
    await open()
    expect(ctl.state.answers.q1.answerText).toBe("draft")
  })

  it("a dirty cached draft stays the live answer after a reload (nothing locks it away)", async () => {
    api.save.mockRejectedValue(new Error("offline"))
    await open(run(question("q1", { answerText: "server" })))
    await act(async () => ctl.onAnswer("answerText", "draft"))
    await close()
    api.save.mockReset()
    api.save.mockImplementation(async ({ body }) => body)
    await open(run(question("q1", { answerText: "server" })))
    expect(ctl.state.answers.q1.answerText).toBe("draft")
    await act(async () => vi.advanceTimersByTimeAsync(0))
    expect(savedBodies()).toEqual(["draft"])
  })
})

describe("flags", () => {
  it("I2: submits only after the pending flag is accepted", async () => {
    const flag = deferred()
    let submitted = false
    api.flag.mockImplementation(async (_id, questionRef, flagged) => {
      await flag.promise
      if (submitted) throw new ApiError(422, "not_open")
      return { questionRef, flagged }
    })
    api.submit.mockImplementation(() => { submitted = true })
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => ctl.onToggleFlag())
    expect(ctl.state.flagged.q1).toBe(true)
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(submitted).toBe(false)
    await act(async () => flag.release())
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(api.flag).toHaveBeenCalledWith("a1", "q1", true)
  })

  it("C1c: a flag change is patched into the cached run snapshot", async () => {
    api.flag.mockImplementation(async (_id, questionRef, flagged) => ({ questionRef, flagged }))
    await open()
    await act(async () => ctl.onToggleFlag())
    expect(client.getQueryData<PracticeRun>(practiceRunKeys.run("a1"))!.questions[0].flagged).toBe(true)
  })

  it("unflags a question the server already holds flagged", async () => {
    api.flag.mockImplementation(async (_id, questionRef, flagged) => ({ questionRef, flagged }))
    await open(run(question("q1", { flagged: true })))
    expect(ctl.state.flagged.q1).toBe(true)
    await act(async () => ctl.onToggleFlag())
    expect(ctl.state.flagged.q1).toBe(false)
    expect(api.flag).toHaveBeenCalledWith("a1", "q1", false)
  })

  it("rolls the flag back and says so when it cannot be saved", async () => {
    api.flag.mockRejectedValue(new Error("nope"))
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => ctl.onToggleFlag())
    await act(async () => vi.advanceTimersByTimeAsync(0))
    expect(ctl.state.flagged.q1).toBe(false)
    expect(api.toast).toHaveBeenCalledWith(expect.objectContaining({ variant: "error", title: "Couldn't save the flag" }))
  })
})
