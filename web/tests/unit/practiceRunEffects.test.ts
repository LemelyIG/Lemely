import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { PracticeCheck } from "@/lib/practiceRunTypes"
import type { CachedAnswers } from "@/components/quiz/quizTakerData"
import {
  createAutosave,
  createFlagQueue,
  practiceInvalidationKeys,
  checkResultAction,
  startCheckPoll,
  type Timers,
} from "@/portals/student/screens/practice/run/practiceRunEffects"
import { CHECK_POLL_MS } from "@/lib/hooks/usePracticeRunApi"
import { CHECK_TIMEOUT_MS } from "@/portals/student/screens/practice/run/practiceRunModel"

// Literal on purpose: the test must go red if the production constant drifts.
const DEBOUNCE_MS = 600

const timers: Timers = {
  setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimeout: (h) => globalThis.clearTimeout(h as ReturnType<typeof setTimeout>),
}

function check(status: PracticeCheck["status"]): PracticeCheck {
  return { status } as PracticeCheck
}

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

function makeAutosave(save = vi.fn().mockResolvedValue({}), initial: CachedAnswers = {}) {
  const persisted: CachedAnswers[] = []
  const statuses: string[] = []
  const auto = createAutosave({
    initial,
    save,
    persist: (c) => persisted.push(c),
    onStatus: (ref, s) => statuses.push(`${ref}:${s}`),
    timers,
  })
  return { auto, save, persisted, statuses }
}

describe("autosave debounce", () => {
  it("waits 600 ms after the last edit, then saves once with the latest text", async () => {
    const { auto, save } = makeAutosave()
    auto.edit("q1", { answerText: "a", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS - 1)
    auto.edit("q1", { answerText: "ab", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS - 1)
    expect(save).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(save).toHaveBeenCalledTimes(1)
    expect(save).toHaveBeenCalledWith("q1", { answerText: "ab", workingText: null })
  })

  it("marks the entry clean after a successful save", async () => {
    const { auto, statuses } = makeAutosave()
    auto.edit("q1", { answerText: "a", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    expect(auto.cache().q1.dirty).toBe(false)
    expect(statuses).toEqual(["q1:saving", "q1:saved"])
  })

  it("keeps the entry dirty and reports error when the save fails", async () => {
    const { auto, statuses } = makeAutosave(vi.fn().mockRejectedValue(new Error("offline")))
    auto.edit("q1", { answerText: "a", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    expect(auto.cache().q1.dirty).toBe(true)
    expect(statuses.at(-1)).toBe("q1:error")
  })

  it("does not mark clean when the text changed while the save was in flight", async () => {
    let release: () => void = () => undefined
    const save = vi.fn().mockImplementationOnce(() => new Promise<void>((r) => (release = r)))
    save.mockResolvedValue({})
    const { auto } = makeAutosave(save)
    auto.edit("q1", { answerText: "a", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    auto.edit("q1", { answerText: "ab", workingText: null })
    release()
    await vi.advanceTimersByTimeAsync(0)
    expect(auto.cache().q1.dirty).toBe(true)
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    expect(save).toHaveBeenLastCalledWith("q1", { answerText: "ab", workingText: null })
    expect(auto.cache().q1.dirty).toBe(false)
  })

  it("serialises saves per question", async () => {
    const order: string[] = []
    let release: () => void = () => undefined
    const save = vi.fn().mockImplementation((_ref: string, body: { answerText: string | null }) => {
      order.push(`start:${body.answerText}`)
      return new Promise<void>((r) => {
        release = () => {
          order.push(`end:${body.answerText}`)
          r()
        }
      })
    })
    const { auto } = makeAutosave(save)
    auto.edit("q1", { answerText: "a", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    auto.edit("q1", { answerText: "ab", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    expect(order).toEqual(["start:a"])
    release()
    await vi.advanceTimersByTimeAsync(0)
    expect(order).toEqual(["start:a", "end:a", "start:ab"])
  })
})

describe("autosave flush and retry", () => {
  it("flush saves immediately without waiting for the debounce", async () => {
    const { auto, save } = makeAutosave()
    auto.edit("q1", { answerText: "a", workingText: null })
    const ok = await auto.flush()
    expect(ok).toBe(true)
    expect(save).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2)
    expect(save).toHaveBeenCalledTimes(1)
  })

  it("flush reports false when a save fails", async () => {
    const { auto } = makeAutosave(vi.fn().mockRejectedValue(new Error("x")))
    auto.edit("q1", { answerText: "a", workingText: null })
    expect(await auto.flush()).toBe(false)
  })

  it("flush of named refs ignores other dirty questions", async () => {
    const { auto, save } = makeAutosave()
    auto.edit("q1", { answerText: "a", workingText: null })
    auto.edit("q2", { answerText: "b", workingText: null })
    expect(await auto.flush(["q1"])).toBe(true)
    expect(save).toHaveBeenCalledTimes(1)
    expect(save).toHaveBeenCalledWith("q1", expect.anything())
  })

  it("retryDirty resends entries restored dirty from storage", async () => {
    const initial: CachedAnswers = { q1: { answerText: "x", workingText: null, dirty: true } }
    const { auto, save } = makeAutosave(vi.fn().mockResolvedValue({}), initial)
    await auto.retryDirty()
    expect(save).toHaveBeenCalledWith("q1", { answerText: "x", workingText: null })
  })

  it("markClean clears dirty and cancels the pending debounce", async () => {
    const { auto, save } = makeAutosave()
    auto.edit("q1", { answerText: "a", workingText: null })
    auto.markClean("q1", { answerText: "a", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2)
    expect(save).not.toHaveBeenCalled()
    expect(auto.cache().q1.dirty).toBe(false)
  })

  it("does not rewrite drafts or publish status when an in-flight save settles after disposal", async () => {
    let resolve!: () => void
    const { auto, persisted, statuses } = makeAutosave(vi.fn(() => new Promise<void>((done) => { resolve = done })))
    auto.edit("q1", { answerText: "a", workingText: null })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    auto.dispose()
    resolve()
    await vi.advanceTimersByTimeAsync(0)
    expect(persisted).toHaveLength(1)
    expect(auto.cache().q1.dirty).toBe(true)
    expect(statuses).toEqual(["q1:saving"])
  })

  it("dispose cancels pending debounce timers", async () => {
    const { auto, save } = makeAutosave()
    auto.edit("q1", { answerText: "a", workingText: null })
    auto.dispose()
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2)
    expect(save).not.toHaveBeenCalled()
  })
})

describe("check poll", () => {
  function poll(statuses: PracticeCheck["status"][]) {
    const fetchCheck = vi.fn()
    for (const s of statuses) fetchCheck.mockResolvedValueOnce(check(s))
    const onCheck = vi.fn()
    const onTimeout = vi.fn()
    const stop = startCheckPoll({ fetchCheck, onCheck, onTimeout, timers })
    return { fetchCheck, onCheck, onTimeout, stop }
  }

  it("polls once per interval and not before", async () => {
    const { fetchCheck } = poll(["checking", "checking", "checking"])
    await vi.advanceTimersByTimeAsync(CHECK_POLL_MS - 1)
    expect(fetchCheck).toHaveBeenCalledTimes(0)
    await vi.advanceTimersByTimeAsync(1)
    expect(fetchCheck).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(CHECK_POLL_MS)
    expect(fetchCheck).toHaveBeenCalledTimes(2)
  })

  it("delivers the finished check and stops polling", async () => {
    const { fetchCheck, onCheck } = poll(["checking", "checked"])
    await vi.advanceTimersByTimeAsync(CHECK_POLL_MS * 5)
    expect(onCheck).toHaveBeenCalledTimes(1)
    expect(onCheck).toHaveBeenCalledWith(expect.objectContaining({ status: "checked" }))
    expect(fetchCheck).toHaveBeenCalledTimes(2)
  })

  it("keeps polling through a failed request", async () => {
    const fetchCheck = vi.fn().mockRejectedValueOnce(new Error("blip")).mockResolvedValue(check("checked"))
    const onCheck = vi.fn()
    startCheckPoll({ fetchCheck, onCheck, onTimeout: vi.fn(), timers })
    await vi.advanceTimersByTimeAsync(CHECK_POLL_MS * 2)
    expect(onCheck).toHaveBeenCalledTimes(1)
  })

  it("times out after CHECK_TIMEOUT_MS and stops polling", async () => {
    const fetchCheck = vi.fn().mockResolvedValue(check("checking"))
    const onTimeout = vi.fn()
    startCheckPoll({ fetchCheck, onCheck: vi.fn(), onTimeout, timers })
    await vi.advanceTimersByTimeAsync(CHECK_TIMEOUT_MS - 1)
    expect(onTimeout).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(onTimeout).toHaveBeenCalledTimes(1)
    const calls = fetchCheck.mock.calls.length
    await vi.advanceTimersByTimeAsync(CHECK_POLL_MS * 5)
    expect(fetchCheck.mock.calls.length).toBe(calls)
  })

  it("stop cancels both the poll and the timeout", async () => {
    const { fetchCheck, onTimeout, stop } = poll(["checking"])
    stop()
    await vi.advanceTimersByTimeAsync(CHECK_TIMEOUT_MS * 2)
    expect(fetchCheck).not.toHaveBeenCalled()
    expect(onTimeout).not.toHaveBeenCalled()
  })
})

describe("check result and invalidation", () => {
  it("maps a 429 limitReached result to the checkLimitReached action", () => {
    expect(checkResultAction("q1", { limitReached: true })).toEqual({ type: "checkLimitReached", questionRef: "q1" })
  })

  it("maps a check to checkUpdated", () => {
    const c = check("checking")
    expect(checkResultAction("q1", c)).toEqual({ type: "checkUpdated", check: c })
  })

  it("invalidates the run and the summary keys", () => {
    expect(practiceInvalidationKeys("a1")).toEqual([
      ["practice", "run", "a1"],
      ["practice", "summary", "a1"],
    ])
  })
})

describe("autosave markClean guard", () => {
  it("keeps an edit made while a check was in flight, and still saves it", async () => {
    const { auto, save } = makeAutosave()
    const snapshot = { answerText: "a", workingText: null }
    auto.edit("q1", snapshot)
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    auto.edit("q1", { answerText: "ab", workingText: null })
    // The check resolves for the older snapshot.
    auto.markClean("q1", snapshot)
    expect(auto.cache().q1).toEqual({ answerText: "ab", workingText: null, dirty: true })
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS)
    expect(save).toHaveBeenLastCalledWith("q1", { answerText: "ab", workingText: null })
    expect(auto.cache().q1.dirty).toBe(false)
  })

  it("marks clean and cancels the debounce when the entry is unchanged", async () => {
    const { auto, save } = makeAutosave()
    auto.edit("q1", { answerText: "a", workingText: null })
    auto.markClean("q1", { answerText: "a", workingText: null })
    expect(auto.cache().q1.dirty).toBe(false)
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS * 2)
    expect(save).not.toHaveBeenCalled()
  })
})

describe("flag queue", () => {
  function makeFlags(send: (ref: string, flagged: boolean) => Promise<unknown>) {
    const applied: boolean[] = []
    const errors: string[] = []
    const q = createFlagQueue({
      send,
      apply: (_ref, flagged) => applied.push(flagged),
      onError: (ref) => errors.push(ref),
    })
    return { q, applied, errors }
  }

  it("rolls back to the last confirmed value after a double toggle fails", async () => {
    const { q, applied, errors } = makeFlags(vi.fn().mockRejectedValue(new Error("x")))
    q.toggle("q1", true, false)
    q.toggle("q1", false, true)
    await vi.advanceTimersByTimeAsync(0)
    expect(applied.at(-1)).toBe(false)
    expect(errors.length).toBeGreaterThan(0)
  })

  it("rolls back to the first request's value when only the second fails", async () => {
    const send = vi.fn().mockResolvedValueOnce({}).mockRejectedValueOnce(new Error("x"))
    const { q, applied } = makeFlags(send)
    q.toggle("q1", true, false)
    q.toggle("q1", false, true)
    await vi.advanceTimersByTimeAsync(0)
    expect(applied.at(-1)).toBe(true)
  })

  it("sends toggles in order", async () => {
    const send = vi.fn().mockResolvedValue({})
    const { q } = makeFlags(send)
    q.toggle("q1", true, false)
    q.toggle("q1", false, true)
    await vi.advanceTimersByTimeAsync(0)
    expect(send.mock.calls.map((c) => c[1])).toEqual([true, false])
  })
})
