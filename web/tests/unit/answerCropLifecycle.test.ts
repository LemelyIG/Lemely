import { afterEach, describe, expect, it, vi } from "vitest"

/*
 * Browser-free harness for `useAnswerCrop`'s object-URL lifecycle. React's
 * state, ref and effect hooks are replaced with a minimal single-instance
 * runtime: `useEffect` queues its callback when the dependencies changed, and
 * `flush()` runs the previous cleanup and then the queued effect, the way a
 * commit would. No test dependencies are added.
 */
const hooks = vi.hoisted(() => {
  let state: unknown = null
  let ref: { current: unknown } = { current: null }
  let queued: (() => void | (() => void)) | undefined
  let cleanup: (() => void) | undefined
  let committedDeps: unknown[] | undefined
  let queuedDeps: unknown[] = []
  return {
    useState: () => [
      state,
      (next: unknown) => {
        state = typeof next === "function" ? (next as (value: unknown) => unknown)(state) : next
      },
    ],
    useRef: () => ref,
    useEffect: (effect: () => void | (() => void), deps: unknown[]) => {
      if (!committedDeps || deps.some((value, index) => value !== committedDeps?.[index])) {
        queued = effect
        queuedDeps = deps
      }
    },
    flush: () => {
      if (!queued) return
      cleanup?.()
      cleanup = queued() || undefined
      queued = undefined
      committedDeps = queuedDeps
    },
    unmount: () => {
      cleanup?.()
      cleanup = undefined
    },
    reset: () => {
      state = null
      ref = { current: null }
      queued = undefined
      cleanup = undefined
      committedDeps = undefined
    },
  }
})

vi.mock("react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react")>()),
  useState: hooks.useState,
  useRef: hooks.useRef,
  useEffect: hooks.useEffect,
}))
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  fetchBlobUrl: vi.fn(),
}))

import { fetchBlobUrl } from "@/lib/api"
import { useAnswerCrop } from "@/lib/hooks/usePaperResultApi"

const fetchMock = vi.mocked(fetchBlobUrl)
// The harness stands in for a component render, so the hook is called here on purpose.
const render = (question = "q1", enabled = true) =>
  // eslint-disable-next-line react-hooks/rules-of-hooks
  useAnswerCrop("a1", question, enabled)
const settle = async () => {
  await Promise.resolve()
  await Promise.resolve()
}

afterEach(() => {
  hooks.unmount()
  hooks.reset()
  vi.restoreAllMocks()
  fetchMock.mockReset()
})

describe("answer crop lifecycle", () => {
  it("revokes a failed decode immediately and only once", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {})
    fetchMock.mockResolvedValueOnce("blob:first")
    render()
    hooks.flush()
    await settle()
    const crop = render()
    expect(crop.url).toBe("blob:first")
    crop.onDecodeError()
    expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:first")
    expect(render().url).toBeNull()
    hooks.unmount()
    expect(revoke).toHaveBeenCalledTimes(1)
  })

  it("keeps a newer crop when an old decode error arrives", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {})
    fetchMock.mockResolvedValueOnce("blob:first").mockResolvedValueOnce("blob:second")
    render()
    hooks.flush()
    await settle()
    const old = render()
    render("q2")
    hooks.flush()
    await settle()
    expect(render("q2").url).toBe("blob:second")
    old.onDecodeError()
    expect(render("q2").url).toBe("blob:second")
    expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:first")
    hooks.unmount()
    expect(revoke).toHaveBeenLastCalledWith("blob:second")
  })

  it("revokes a stale request after a dependency change", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {})
    let resolveFirst: (url: string) => void = () => {
      throw new Error("request not started")
    }
    fetchMock
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveFirst = resolve
        }),
      )
      .mockResolvedValueOnce("blob:second")
    render()
    hooks.flush()
    render("q2")
    hooks.flush()
    await settle()
    resolveFirst("blob:stale")
    await settle()
    expect(render("q2").url).toBe("blob:second")
    expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:stale")
    hooks.unmount()
    expect(revoke).toHaveBeenLastCalledWith("blob:second")
  })
})
