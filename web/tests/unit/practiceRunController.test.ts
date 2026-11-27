// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, createElement } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import { practiceRunKeys } from "@/lib/hooks/usePracticeRunApi"
import type { PracticeCheck, PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
import { PracticeRun as PracticeRunScreen } from "@/portals/student/screens/practice/run/PracticeRun"
import { PracticeStart } from "@/portals/student/screens/practice/run/PracticeStart"
import { usePracticeRunController } from "@/portals/student/screens/practice/run/usePracticeRunController"

const api = vi.hoisted(() => ({ save: vi.fn(), submit: vi.fn(), check: vi.fn(), poll: vi.fn(), flag: vi.fn(), toast: vi.fn(), navigate: vi.fn() }))
vi.mock("react-router-dom", () => ({ useNavigate: () => api.navigate }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: api.toast }) }))
vi.mock("@/lib/online", () => ({ useOnlineStatus: () => true }))
vi.mock("@/lib/hooks/usePlacementApi", () => ({
  useSaveQuizAnswer: () => ({ mutateAsync: api.save }),
  useSubmitQuiz: () => ({ mutateAsync: api.submit }),
}))
vi.mock("@/lib/practiceRunApi", () => ({ postPracticeCheck: api.check, fetchPracticeCheck: api.poll, putPracticeFlag: api.flag }))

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
    await act(async () => ctl.onPrimary())
    expect(api.save).toHaveBeenCalledTimes(1)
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
})
