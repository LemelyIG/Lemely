// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, createElement } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import { answerCacheKey, writeCachedAnswers } from "@/components/quiz/quizTakerData"
import { practiceRunKeys } from "@/lib/hooks/usePracticeRunApi"
import type { PracticeCheck, PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
import { PracticeRun as PracticeRunScreen } from "@/portals/student/screens/practice/run/PracticeRun"
import { PracticeStart } from "@/portals/student/screens/practice/run/PracticeStart"
import { usePracticeRunController } from "@/portals/student/screens/practice/run/usePracticeRunController"

const api = vi.hoisted(() => ({ save: vi.fn(), submit: vi.fn(), check: vi.fn(), poll: vi.fn(), flag: vi.fn(), fetchRun: vi.fn(), toast: vi.fn(), navigate: vi.fn() }))
vi.mock("react-router-dom", () => ({ useNavigate: () => api.navigate }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: api.toast }) }))
vi.mock("@/lib/online", () => ({ useOnlineStatus: () => true }))
vi.mock("@/lib/hooks/usePlacementApi", () => ({
  useSaveQuizAnswer: () => ({ mutateAsync: api.save }),
  useSubmitQuiz: () => ({ mutateAsync: api.submit }),
}))
vi.mock("@/lib/practiceRunApi", () => ({ postPracticeCheck: api.check, fetchPracticeCheck: api.poll, putPracticeFlag: api.flag, fetchPracticeRun: api.fetchRun }))

function deferred() {
  let release!: () => void
  const promise = new Promise<void>((resolve) => { release = resolve })
  return { release, promise }
}

const check = (status: PracticeCheck["status"]): PracticeCheck => ({
  questionRef: "q1", status, maximumMarks: 1, awardedMarks: status === "checked" ? 1 : null,
  points: [], correctOption: null, feedback: null, needsTeacherReview: false, error: null,
  combo: 0, bestCombo: 0, wonMarks: 0,
})
const checkFor = (questionRef: string, status: PracticeCheck["status"]): PracticeCheck => ({ ...check(status), questionRef })
const question = (questionRef: string, overrides?: Partial<PracticeRunQuestion>): PracticeRunQuestion => ({
  questionRef, position: questionRef === "q1" ? 1 : 2, topic: null, questionType: "calculation", prompt: "Question", totalMarks: 1,
  mcqOptions: null, answerText: null, workingText: null, flagged: false, check: null, ...overrides,
})
const run = (q1 = question("q1")): PracticeRun => ({
  assignmentId: "a1", subjectCode: "math", title: "Practice", focusTopic: null, includedTopics: [],
  submissionStatus: "in_progress", marksToWin: null, totalMarks: 2, questions: [q1, question("q2", { answerText: "second" })],
  combo: 0, bestCombo: 0, wonMarks: 0, resumeIndex: 0,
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
  api.fetchRun.mockResolvedValue(null)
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

describe("practice keyboard interaction", () => {
  it("I4: arrows select and focus the next Start radio", async () => {
    await act(async () => root.render(createElement(PracticeStart, { run: run(), subjectName: "Math", onStart: vi.fn(), onPrint: vi.fn(), onClose: vi.fn() })))
    const radios = document.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    radios[0].focus()
    await act(async () => { radios[0].dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true })) })
    expect(radios[1].getAttribute("aria-checked")).toBe("true")
    expect(document.activeElement).toBe(radios[1])
  })

  it("I4: ignores letters pressed outside the MCQ and focuses the new prompt after reveal", async () => {
    const snapshot = run(question("q1", { questionType: "mcq", mcqOptions: ["A", "B"] }))
    api.save.mockImplementation(({ body }) => body)
    api.check.mockResolvedValue(check("checked"))
    const outside = document.body.appendChild(document.createElement("button"))
    await act(async () => root.render(createElement(QueryClientProvider, { client }, createElement(PracticeRunScreen, { run: snapshot }))))
    outside.focus()
    await act(async () => { outside.dispatchEvent(new KeyboardEvent("keydown", { key: "a", bubbles: true })) })
    const radios = document.querySelectorAll<HTMLButtonElement>('[role="radio"]')
    expect(radios[0].getAttribute("aria-checked")).toBe("false")
    await act(async () => { radios[0].dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true })) })
    expect(radios[1].getAttribute("aria-checked")).toBe("true")
    const button = (label: string) => [...document.querySelectorAll("button")].find((b) => b.textContent?.startsWith(label))!
    await act(async () => { button("Check").click() })
    const next = button("Next question")
    next.focus()
    await act(async () => { next.click() })
    expect(document.activeElement?.textContent).toContain("Question 2 · 1 mark")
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

  it("C2: settles a check resumed from a reload without revealing it on another question", async () => {
    const poll = deferred()
    api.poll.mockImplementation(async () => { await poll.promise; return check("checked") })
    await open(run(question("q1", { answerText: "saved", check: check("checking") })))
    await act(async () => vi.advanceTimersByTimeAsync(1500))
    await act(async () => ctl.onGoTo(1))
    await act(async () => poll.release())
    expect(ctl.state.checks.q1.status).toBe("checked")
    expect(ctl.state.revealRef).toBeNull()
    await act(async () => ctl.onGoTo(0))
    expect(ctl.primary.kind).not.toBe("checking")
  })

  it("C3: blocks edits and duplicate checks before the save settles, allowing submit after lock", async () => {
    const save = deferred()
    let locked = false
    api.save.mockImplementation(async ({ body }) => {
      if (locked) throw new ApiError(422, "Question has been checked; its answer is locked")
      await save.promise
      return { ...body, questionRef: "q1" }
    })
    api.check.mockImplementation(() => { locked = true; return check("checked") })
    await open()
    await act(async () => ctl.onAnswer("answerText", "checked answer"))
    const press = ctl.onPrimary
    await act(async () => press())
    expect(api.save).toHaveBeenCalledTimes(1)
    await act(async () => press())
    await act(async () => ctl.onAnswer("answerText", "late edit"))
    await act(async () => save.release())
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(api.check).toHaveBeenCalledTimes(1)
    expect(ctl.state.answers.q1.answerText).toBe("checked answer")
  })

  it("I2: submits only after the pending flag is accepted", async () => {
    const flag = deferred()
    let submitted = false
    api.flag.mockImplementation(async ({ questionRef, flagged }) => {
      await flag.promise
      if (submitted) throw new ApiError(422, "not_open")
      return { questionRef, flagged }
    })
    api.submit.mockImplementation(() => { submitted = true })
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => { void ctl.onChallenge() })
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    const premature = submitted || api.toast.mock.calls.some(([toast]) => toast.variant === "success")
    await act(async () => flag.release())
    expect(premature).toBe(false)
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(api.toast).toHaveBeenCalledWith(expect.objectContaining({ variant: "success" }))
  })

  const LOCKED = "Question has been checked; its answer is locked"
  const adoptServerAnswer = async () => {
    api.save.mockRejectedValue(new ApiError(422, LOCKED))
    api.fetchRun.mockResolvedValue(run(question("q1", { answerText: "orig", check: check("checking") })))
    await open(run(question("q1", { answerText: "orig" })))
    await act(async () => ctl.onAnswer("answerText", "draft"))
    await act(async () => ctl.onPrimary())
    api.save.mockClear()
    api.poll.mockResolvedValue(check("failed"))
    api.save.mockImplementation(async ({ body }) => body)
    await act(async () => vi.advanceTimersByTimeAsync(1500))
  }
  const savedBodies = () => api.save.mock.calls.map(([arg]) => arg.body.answerText)

  it("R1: after reconcile adopts the server answer, submit never saves the hidden draft", async () => {
    await adoptServerAnswer()
    expect(ctl.state.checks.q1.status).toBe("failed")
    expect(ctl.state.answers.q1.answerText).toBe("orig")
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(savedBodies()).not.toContain("draft")
    expect(api.submit).toHaveBeenCalledTimes(1)
  })

  it("R1: after reconcile adopts the server answer, a retried Check sends what is on screen", async () => {
    await adoptServerAnswer()
    api.check.mockResolvedValue(check("checked"))
    await act(async () => ctl.onPrimary())
    expect(api.check).toHaveBeenCalledWith("a1", "q1", { answerText: "orig", workingText: null })
    expect(savedBodies()).not.toContain("draft")
  })

  it("R1: the discarded draft is still shown while the answer is locked", async () => {
    api.save.mockRejectedValue(new ApiError(422, LOCKED))
    api.fetchRun.mockResolvedValue(run(question("q1", { answerText: "orig", check: check("checking") })))
    await open(run(question("q1", { answerText: "orig" })))
    await act(async () => ctl.onAnswer("answerText", "draft"))
    await act(async () => ctl.onPrimary())
    expect(ctl.lockedDraft?.answerText).toBe("draft")
    expect(client.getQueryData<PracticeRun>(practiceRunKeys.run("a1"))!.questions[0].check?.status).toBe("checking")
  })

  it("C1b/RET/I2y: a locked question keeps the server answer and its cached draft is never saved", async () => {
    writeCachedAnswers(localStorage, answerCacheKey("a1"), { q1: { answerText: "draft", workingText: null, dirty: true } })
    api.save.mockImplementation(async ({ body }) => body)
    await open(run(question("q1", { answerText: "server", check: check("checked") })))
    expect(ctl.state.answers.q1.answerText).toBe("server")
    expect(ctl.lockedDraft?.answerText).toBe("draft")
    expect(api.save).not.toHaveBeenCalled()
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(savedBodies()).not.toContain("draft")
    expect(api.submit).toHaveBeenCalledTimes(1)
  })

  it("C1c: a flag change is patched into the cached run snapshot", async () => {
    api.flag.mockImplementation(async (_id, questionRef, flagged) => ({ questionRef, flagged }))
    await open()
    await act(async () => { void ctl.onChallenge() })
    expect(client.getQueryData<PracticeRun>(practiceRunKeys.run("a1"))!.questions[0].flagged).toBe(true)
  })

  it("C2a: polls a checking question that is not the current one", async () => {
    api.poll.mockImplementation(async (_id, ref) => checkFor(ref, "checked"))
    const snapshot = run(question("q1"))
    snapshot.questions[1] = question("q2", { answerText: "second", check: checkFor("q2", "checking") })
    await open(snapshot)
    await act(async () => vi.advanceTimersByTimeAsync(1500))
    expect(api.poll).toHaveBeenCalledWith("a1", "q2")
    expect(ctl.state.checks.q2.status).toBe("checked")
  })

  it("I2x: refuses to submit while a check is still running", async () => {
    api.poll.mockReturnValue(new Promise(() => {}))
    await open(run(question("q1", { answerText: "saved", check: check("checking") })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(api.submit).not.toHaveBeenCalled()
    expect(ctl.state.submitError).toContain("still being checked")
  })

  it("R8: stays disabled after a successful submit, so a second tap sends nothing", async () => {
    api.submit.mockResolvedValue(undefined)
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(ctl.submitting).toBe(true)
    await act(async () => ctl.onNext())
    expect(api.submit).toHaveBeenCalledTimes(1)
  })
})
