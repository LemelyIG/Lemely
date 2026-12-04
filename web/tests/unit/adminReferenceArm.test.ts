import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ARM_RESET_MS, ARM_SETTLE_MS, createArm, stopRepeat } from "@/portals/admin/screens/reference/useArm"

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

function setup() {
  const fire = vi.fn()
  const seen: boolean[] = []
  const arm = createArm((armed) => seen.push(armed))
  return { arm, fire, seen }
}

describe("click again", () => {
  it("fires on the second press only", () => {
    const { arm, fire, seen } = setup()
    arm.press(fire)
    expect(fire).not.toHaveBeenCalled()
    expect(arm.armed()).toBe(true)
    vi.advanceTimersByTime(ARM_SETTLE_MS)
    arm.press(fire)
    expect(fire).toHaveBeenCalledOnce()
    expect(arm.armed()).toBe(false)
    expect(seen).toEqual([true, false])
  })

  it("resets after four seconds", () => {
    const { arm, fire } = setup()
    expect(ARM_RESET_MS).toBe(4000)
    arm.press(fire)
    vi.advanceTimersByTime(ARM_RESET_MS - 1)
    expect(arm.armed()).toBe(true)
    vi.advanceTimersByTime(1)
    expect(arm.armed()).toBe(false)
    arm.press(fire)
    expect(fire).not.toHaveBeenCalled()
  })

  it("resets on blur", () => {
    const { arm, fire } = setup()
    arm.press(fire)
    // Past the settle window, so only reset() can stop the next press firing.
    vi.advanceTimersByTime(ARM_SETTLE_MS)
    arm.reset()
    expect(arm.armed()).toBe(false)
    arm.press(fire)
    expect(fire).not.toHaveBeenCalled()
    expect(arm.armed()).toBe(true)
  })

  it("resets when the selection changes", () => {
    const { arm, fire } = setup()
    arm.watch("a,b")
    arm.press(fire)
    arm.watch("a,b")
    expect(arm.armed()).toBe(true)
    arm.watch("a")
    expect(arm.armed()).toBe(false)
    arm.press(fire)
    expect(fire).not.toHaveBeenCalled()
  })

  it("leaves no timer behind", () => {
    const { arm, fire } = setup()
    arm.press(fire)
    arm.dispose()
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe("a second press that came too soon", () => {
  it("ignores a double click: the second press lands 30 ms after arming", () => {
    const { arm, fire } = setup()
    arm.press(fire)
    vi.advanceTimersByTime(30)
    arm.press(fire)
    expect(fire).not.toHaveBeenCalled()
    expect(arm.armed()).toBe(true)
  })

  it("acts once half a second has passed", () => {
    const { arm, fire } = setup()
    expect(ARM_SETTLE_MS).toBe(500)
    arm.press(fire)
    vi.advanceTimersByTime(ARM_SETTLE_MS - 1)
    arm.press(fire)
    expect(fire).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1)
    arm.press(fire)
    expect(fire).toHaveBeenCalledOnce()
  })

  it("stops a held key from pressing again", () => {
    const held = { repeat: true, preventDefault: vi.fn() }
    const first = { repeat: false, preventDefault: vi.fn() }
    stopRepeat(held)
    stopRepeat(first)
    expect(held.preventDefault).toHaveBeenCalledOnce()
    expect(first.preventDefault).not.toHaveBeenCalled()
  })
})
