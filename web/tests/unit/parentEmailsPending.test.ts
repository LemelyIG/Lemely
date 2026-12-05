import { describe, expect, it, vi } from "vitest"
import { runGuardedSave } from "@/portals/parent/screens/model/pendingSaves"
import { rowChecked } from "@/portals/parent/screens/model/emailsModel"

const hooks = () => ({ onStart: vi.fn(), onError: vi.fn(), onSettled: vi.fn() })

describe("runGuardedSave", () => {
  it("a double press on one key sends one request", async () => {
    const inflight = new Set<string>()
    let release: () => void = () => {}
    const send = vi.fn(() => new Promise<void>((r) => (release = r)))
    const h = hooks()
    const first = runGuardedSave(inflight, "k", send, h)
    const second = await runGuardedSave(inflight, "k", send, h)
    expect(second).toBe(false)
    release()
    expect(await first).toBe(true)
    expect(send).toHaveBeenCalledTimes(1)
    expect(h.onStart).toHaveBeenCalledTimes(1)
    expect(h.onSettled).toHaveBeenCalledTimes(1)
  })
  it("other keys are not blocked, and a key is free again after it settles", async () => {
    const inflight = new Set<string>()
    const send = vi.fn(() => Promise.resolve())
    await runGuardedSave(inflight, "a", send, hooks())
    await runGuardedSave(inflight, "b", send, hooks())
    await runGuardedSave(inflight, "a", send, hooks())
    expect(send).toHaveBeenCalledTimes(3)
    expect(inflight.size).toBe(0)
  })
  it("a failure reports the error, settles, and the row reverts to the cached value", async () => {
    const inflight = new Set<string>()
    const h = hooks()
    const err = new Error("boom")
    await runGuardedSave(inflight, "k", () => Promise.reject(err), h)
    expect(h.onError).toHaveBeenCalledWith(err)
    expect(h.onSettled).toHaveBeenCalledTimes(1)
    expect(inflight.has("k")).toBe(false)
    expect(rowChecked({ key: "k", checked: false }, new Map([["k", true]]))).toBe(true)
    expect(rowChecked({ key: "k", checked: false }, new Map())).toBe(false)
  })
})
