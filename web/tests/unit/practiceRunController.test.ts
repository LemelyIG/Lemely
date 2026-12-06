// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, createElement } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ApiError } from "@/lib/api"
import { answerCacheKey, readCachedAnswers, writeCachedAnswers } from "@/components/quiz/quizTakerData"
import { practiceRunKeys } from "@/lib/hooks/usePracticeRunApi"
import type { PracticeCheck, PracticeRun, PracticeRunQuestion } from "@/lib/practiceRunTypes"
import { PracticeRun as PracticeRunScreen } from "@/portals/student/screens/practice/run/PracticeRun"
import { PracticeStart } from "@/portals/student/screens/practice/run/PracticeStart"
import { usePracticeRunController } from "@/portals/student/screens/practice/run/usePracticeRunController"
import { CHECK_TIMEOUT_MS } from "@/portals/student/screens/practice/run/practiceRunModel"
import { heldDraftsKey } from "@/portals/student/screens/practice/run/practiceRunEffects"

// Mirrors the server's refusal detail (`quiz_taking_repo.submit`), so the test does not borrow the constant under test.
const SUBMIT_STILL_CHECKING = "An answer is still being checked. Wait for it to finish and try again."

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

  // What the editor shows for q1 at the moment of a save; every save must match it.
  const onScreen = () => ctl.state.answers.q1.answerText

  it("reconciles a check that started before its response timed out", async () => {
    const response = deferred()
    api.check.mockImplementation(() => response.promise.then(() => check("failed")))
    api.fetchRun.mockResolvedValue(run(question("q1", { answerText: "answer", check: check("checking") })))
    await open(run(question("q1", { answerText: "answer" })))
    await act(async () => ctl.onPrimary())
    expect(api.fetchRun).not.toHaveBeenCalled()
    await act(async () => vi.advanceTimersByTimeAsync(CHECK_TIMEOUT_MS))
    expect(api.check.mock.calls[0][3].aborted).toBe(true)
    expect(ctl.state.checks.q1.status).toBe("checking")
    await act(async () => {
      ctl.onPrimary()
      response.release()
    })
    expect(api.check).toHaveBeenCalledTimes(1)
    expect(ctl.state.checks.q1.status).toBe("checking")
  })

  it("does not resend a timed-out check while reconciliation is unavailable", async () => {
    const response = deferred()
    api.check.mockImplementation(() => response.promise.then(() => check("failed")))
    api.fetchRun.mockRejectedValue(new Error("offline"))
    await open(run(question("q1", { answerText: "answer" })))
    await act(async () => ctl.onPrimary())
    await act(async () => vi.advanceTimersByTimeAsync(CHECK_TIMEOUT_MS))
    await act(async () => ctl.onPrimary())
    expect(api.check).toHaveBeenCalledTimes(1)
    api.fetchRun.mockResolvedValue(run(question("q1", { answerText: "answer", check: check("checked") })))
    await act(async () => ctl.onPrimary())
    expect(api.check).toHaveBeenCalledTimes(1)
    expect(ctl.state.checks.q1.status).toBe("checked")
    response.release()
  })

  it("opens blank confirmation from the last question's footer", async () => {
    const snapshot = run(question("q1", { answerText: "answer" }))
    snapshot.questions[1] = question("q2")
    await open(snapshot)
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(ctl.state.sheet).toBe("blank")
    expect(api.submit).not.toHaveBeenCalled()
  })

  it("closes the final reveal after submission fails so the footer can retry", async () => {
    api.submit.mockRejectedValueOnce(new Error("network")).mockResolvedValueOnce({})
    api.check.mockResolvedValue(checkFor("q2", "checked"))
    await open(run(question("q1", { answerText: "answer" })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onPrimary())
    expect(ctl.state.revealRef).toBe("q2")
    await act(async () => ctl.onNext())
    expect(ctl.state.revealRef).toBeNull()
    expect(ctl.state.submitError).toBeTruthy()
    await act(async () => ctl.onPrimary())
    expect(api.submit).toHaveBeenCalledTimes(2)
    expect(api.navigate).toHaveBeenCalled()
  })

  it("R1: after reconcile and a failed check, the draft is back on screen and submit saves only what is shown", async () => {
    await adoptServerAnswer()
    expect(ctl.state.checks.q1.status).toBe("failed")
    expect(onScreen()).toBe("draft")
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(savedBodies()).toEqual(["draft"])
    expect(api.submit).toHaveBeenCalledTimes(1)
  })

  it("R1: after reconcile and a failed check, a retried Check sends what is on screen", async () => {
    await adoptServerAnswer()
    api.check.mockResolvedValue(check("checked"))
    await act(async () => ctl.onPrimary())
    expect(api.check).toHaveBeenCalledWith("a1", "q1", { answerText: onScreen(), workingText: null }, expect.any(AbortSignal))
    expect(savedBodies().every((body) => body === onScreen())).toBe(true)
  })

  it("R1: the discarded draft is still shown while the answer is locked, and the answer cache holds the server answer", async () => {
    api.save.mockRejectedValue(new ApiError(422, LOCKED))
    api.fetchRun.mockResolvedValue(run(question("q1", { answerText: "orig", check: check("checking") })))
    await open(run(question("q1", { answerText: "orig" })))
    await act(async () => ctl.onAnswer("answerText", "draft"))
    await act(async () => ctl.onPrimary())
    expect(ctl.lockedDraft?.answerText).toBe("draft")
    expect(readCachedAnswers(localStorage, answerCacheKey("a1"))?.q1).toEqual({ answerText: "orig", workingText: null, dirty: false })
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

  it("N4: the server's still-being-checked refusal shows its own message", async () => {
    api.submit.mockRejectedValue(new ApiError(422, SUBMIT_STILL_CHECKING, SUBMIT_STILL_CHECKING))
    await open(run(question("q1", { answerText: "saved" })))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(ctl.state.submitError).toBe(SUBMIT_STILL_CHECKING)
  })
})

describe("held drafts (N1, N2)", () => {
  const LOCKED = "Question has been checked; its answer is locked"
  const bodies = () => api.save.mock.calls.map(([arg]) => arg.body)
  const held = () => readCachedAnswers(localStorage, heldDraftsKey("a1"))
  const cached = () => readCachedAnswers(localStorage, answerCacheKey("a1"))
  // Every save and check body must be what the editor showed: the rule N1 enforces.
  const expectSentEqualsScreen = () => {
    const screen = { answerText: ctl.state.answers.q1.answerText, workingText: ctl.state.answers.q1.workingText }
    for (const body of bodies()) expect(body).toEqual(screen)
    for (const [, , body] of api.check.mock.calls) expect(body).toEqual(screen)
  }
  const reloadWithDraftWhileChecking = async () => {
    writeCachedAnswers(localStorage, answerCacheKey("a1"), { q1: { answerText: "draft", workingText: null, dirty: true } })
    api.save.mockImplementation(async ({ body }) => body)
    api.poll.mockResolvedValue(check("failed"))
    await open(run(question("q1", { answerText: "orig", check: check("checking") })))
  }

  it("N1: at mount, a locked question's dirty draft moves to held storage and the cache takes the server answer", async () => {
    api.poll.mockReturnValue(new Promise(() => {}))
    writeCachedAnswers(localStorage, answerCacheKey("a1"), { q1: { answerText: "draft", workingText: null, dirty: true } })
    await open(run(question("q1", { answerText: "orig", check: check("checking") })))
    expect(ctl.state.answers.q1.answerText).toBe("orig")
    expect(ctl.lockedDraft?.answerText).toBe("draft")
    expect(cached()?.q1).toEqual({ answerText: "orig", workingText: null, dirty: false })
    expect(held()?.q1?.answerText).toBe("draft")
  })

  it("N1/P1: after a reload while checking and a failed check, Check sends what the editor shows", async () => {
    await reloadWithDraftWhileChecking()
    await act(async () => vi.advanceTimersByTimeAsync(1500))
    expect(ctl.state.checks.q1.status).toBe("failed")
    expect(ctl.state.answers.q1.answerText).toBe("draft")
    expect(ctl.lockedDraft).toBeNull()
    api.check.mockResolvedValue(check("checked"))
    await act(async () => ctl.onPrimary())
    expect(api.check).toHaveBeenCalledTimes(1)
    expectSentEqualsScreen()
  })

  it("N1/P2: after a reload while checking and a failed check, submit saves only what the editor shows", async () => {
    await reloadWithDraftWhileChecking()
    await act(async () => vi.advanceTimersByTimeAsync(1500))
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(api.submit).toHaveBeenCalledTimes(1)
    expectSentEqualsScreen()
  })

  it("N1/P3: after a reload while checking and a failed check, a working-only edit saves the shown answer", async () => {
    await reloadWithDraftWhileChecking()
    await act(async () => vi.advanceTimersByTimeAsync(1500))
    api.save.mockClear()
    await act(async () => ctl.onAnswer("workingText", "w"))
    await act(async () => vi.advanceTimersByTimeAsync(1000))
    expect(bodies()).toHaveLength(1)
    expectSentEqualsScreen()
  })

  it("N1/P4: after a reload while checking and the client timeout, Check sends what the editor shows", async () => {
    writeCachedAnswers(localStorage, answerCacheKey("a1"), { q1: { answerText: "draft", workingText: null, dirty: true } })
    api.save.mockImplementation(async ({ body }) => body)
    api.poll.mockResolvedValue(check("checking"))
    await open(run(question("q1", { answerText: "orig", check: check("checking") })))
    await act(async () => vi.advanceTimersByTimeAsync(61_000))
    api.check.mockResolvedValue(check("checked"))
    await act(async () => ctl.onPrimary())
    expect(ctl.state.checks.q1.status).toBe("checked")
    expectSentEqualsScreen()
  })

  const reconcile = async () => {
    api.save.mockRejectedValue(new ApiError(422, LOCKED))
    api.fetchRun.mockResolvedValue(run(question("q1", { answerText: "orig", check: check("checking") })))
    await open(run(question("q1", { answerText: "orig" })))
    await act(async () => ctl.onAnswer("answerText", "draft"))
    await act(async () => ctl.onPrimary())
  }

  it("N2/P5: the draft held by reconcile is stored on this device and survives a reload while still checking", async () => {
    await reconcile()
    expect(held()?.q1?.answerText).toBe("draft")
    await close()
    api.poll.mockReturnValue(new Promise(() => {}))
    await open(run(question("q1", { answerText: "orig", check: check("checking") })))
    expect(ctl.lockedDraft?.answerText).toBe("draft")
    expect(ctl.state.answers.q1.answerText).toBe("orig")
  })

  it("N2/P6: when the check fails, the held draft goes back in the editor and is saved", async () => {
    await reconcile()
    api.save.mockImplementation(async ({ body }) => body)
    api.poll.mockResolvedValue(check("failed"))
    await act(async () => vi.advanceTimersByTimeAsync(1500))
    expect(ctl.state.checks.q1.status).toBe("failed")
    expect(ctl.state.answers.q1.answerText).toBe("draft")
    expect(ctl.lockedDraft).toBeNull()
    await act(async () => vi.advanceTimersByTimeAsync(1000))
    expect(bodies()).toContainEqual({ answerText: "draft", workingText: null })
    expect(cached()?.q1).toEqual({ answerText: "draft", workingText: null, dirty: false })
    expect(held()?.q1).toBeUndefined()
  })

  it("N2: a held draft found after a reload once the check has failed goes back in the editor", async () => {
    writeCachedAnswers(localStorage, heldDraftsKey("a1"), { q1: { answerText: "draft", workingText: "work", dirty: true } })
    api.save.mockImplementation(async ({ body }) => body)
    await open(run(question("q1", { answerText: "orig", check: check("failed") })))
    expect(ctl.state.answers.q1).toEqual({ answerText: "draft", workingText: "work" })
    expect(held()?.q1).toBeUndefined()
    expect(cached()?.q1?.answerText).toBe("draft")
  })

  it("I1a: a successful submit removes the held drafts and the answer cache from this device", async () => {
    writeCachedAnswers(localStorage, answerCacheKey("a1"), { q1: { answerText: "draft", workingText: null, dirty: true } })
    await open(run(question("q1", { answerText: "orig", check: check("checked") })))
    expect(localStorage.getItem(heldDraftsKey("a1"))).not.toBeNull()
    await act(async () => ctl.onGoTo(1))
    await act(async () => ctl.onNext())
    expect(api.submit).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem(heldDraftsKey("a1"))).toBeNull()
    expect(localStorage.getItem(answerCacheKey("a1"))).toBeNull()
  })

  it("I1b: a draft held for one assignment does not appear in another assignment's run", async () => {
    const entry = { q1: { answerText: "draft", workingText: null, dirty: true } }
    writeCachedAnswers(localStorage, heldDraftsKey("a1"), entry)
    api.poll.mockReturnValue(new Promise(() => {}))
    await open({ ...run(question("q1", { answerText: "orig", check: check("checking") })), assignmentId: "a2" })
    expect(ctl.lockedDraft).toBeNull()
    expect(ctl.state.answers.q1.answerText).toBe("orig")
    expect(readCachedAnswers(localStorage, heldDraftsKey("a1"))).toEqual(entry)
  })

  it("I1c: a newer unsaved edit wins over the older held draft when the lock lifts", async () => {
    writeCachedAnswers(localStorage, heldDraftsKey("a1"), { q1: { answerText: "draft", workingText: null, dirty: true } })
    writeCachedAnswers(localStorage, answerCacheKey("a1"), { q1: { answerText: "newer", workingText: null, dirty: true } })
    api.save.mockImplementation(async ({ body }) => body)
    await open(run(question("q1", { answerText: "orig", check: check("failed") })))
    expect(ctl.state.answers.q1.answerText).toBe("newer")
    await act(async () => vi.advanceTimersByTimeAsync(1000))
    expect(bodies()).toContainEqual({ answerText: "newer", workingText: null })
    expect(bodies().some((body) => body.answerText === "draft")).toBe(false)
    expect(cached()?.q1?.answerText).toBe("newer")
    expect(held()?.q1).toBeUndefined()
  })
})
