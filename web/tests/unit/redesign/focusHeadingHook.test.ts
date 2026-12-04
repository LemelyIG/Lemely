import { beforeEach, describe, expect, it, vi } from "vitest"
import { NavigationType } from "react-router-dom"

/*
 * The shell hook and its DOM wiring, driven without a renderer or a DOM: React's effect runs at once,
 * the router hooks return what the test sets, and `document`/`window` are fakes that record how they
 * are used. This is what catches a wrong root id, a missing `subtree`, or an effect keyed on the wrong value.
 */

const router = vi.hoisted(() => ({ location: { key: "k1", state: null as unknown }, type: "PUSH" as string }))
const effects = vi.hoisted(() => ({ deps: undefined as unknown[] | undefined, cleanup: undefined as (() => void) | void }))

vi.mock("react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react")>()),
  useEffect: (fn: () => (() => void) | void, deps?: unknown[]) => {
    effects.deps = deps
    effects.cleanup = fn()
  },
}))
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useLocation: () => router.location,
  useNavigationType: () => router.type,
}))

import { MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { FOCUS_HEADING_STATE, useFocusHeadingAfterSwitch } from "@/lib/focusHeading"

interface Fake {
  focused: unknown[]
  observed: { target: unknown; options: unknown }[]
  disconnected: number
  timers: { ms: number; cleared: boolean }[]
  lookedUp: string[]
  fire: () => void
}

function install(rootId: string): Fake {
  const BODY = { tag: "body" }
  const fake: Fake = { focused: [], observed: [], disconnected: 0, timers: [], lookedUp: [], fire: () => {} }
  const h1 = {
    isConnected: true,
    hasAttribute: () => false,
    setAttribute: () => {},
    focus: (options: unknown) => void fake.focused.push(options),
  }
  const main = { querySelector: (sel: string) => (sel === "h1" ? h1 : null) }
  vi.stubGlobal("document", {
    body: BODY,
    activeElement: BODY,
    getElementById: (id: string) => {
      fake.lookedUp.push(id)
      return id === rootId ? main : null
    },
  })
  class FakeObserver {
    constructor(cb: () => void) {
      fake.fire = cb
    }
    observe(target: unknown, options: unknown) {
      fake.observed.push({ target, options })
    }
    disconnect() {
      fake.disconnected += 1
    }
  }
  vi.stubGlobal("window", {
    MutationObserver: FakeObserver,
    setTimeout: (_fn: () => void, ms: number) => fake.timers.push({ ms, cleared: false }),
    clearTimeout: (id: number) => void (fake.timers[id - 1]!.cleared = true),
  })
  return fake
}

beforeEach(() => {
  vi.unstubAllGlobals()
  router.location = { key: "k1", state: FOCUS_HEADING_STATE }
  router.type = NavigationType.Push
  effects.deps = undefined
  effects.cleanup = undefined
})

describe("useFocusHeadingAfterSwitch", () => {
  it("on a flagged PUSH it looks up #main, watches its subtree, focuses the h1 without scrolling, and cleans up", () => {
    const fake = install(MAIN_CONTENT_ID)
    useFocusHeadingAfterSwitch()
    expect(fake.lookedUp).toEqual([MAIN_CONTENT_ID])
    expect(fake.focused).toEqual([{ preventScroll: true }])
    expect(fake.observed).toHaveLength(1)
    expect(fake.observed[0]!.options).toEqual({ childList: true, subtree: true })
    expect(fake.timers).toHaveLength(1)
    effects.cleanup?.()
    expect(fake.disconnected).toBeGreaterThan(0)
    expect(fake.timers[0]!.cleared).toBe(true)
  })
  it("does nothing on POP (Back, Forward, reload) even though the flag is in location.state", () => {
    const fake = install(MAIN_CONTENT_ID)
    router.type = NavigationType.Pop
    useFocusHeadingAfterSwitch()
    expect(fake.lookedUp).toEqual([])
    expect(fake.focused).toEqual([])
  })
  it("does nothing on REPLACE, or on a PUSH without the flag", () => {
    const fake = install(MAIN_CONTENT_ID)
    router.type = NavigationType.Replace
    useFocusHeadingAfterSwitch()
    router.type = NavigationType.Push
    router.location = { key: "k2", state: null }
    useFocusHeadingAfterSwitch()
    expect(fake.focused).toEqual([])
  })
  it("is keyed on the location key, so each navigation gets its own run", () => {
    install(MAIN_CONTENT_ID)
    useFocusHeadingAfterSwitch()
    expect(effects.deps).toEqual(["k1"])
  })
  it("a root that is not #main is not focused into (the wrong id would leave focus at BODY)", () => {
    const fake = install("some-other-root")
    useFocusHeadingAfterSwitch()
    expect(fake.focused).toEqual([])
  })
})
