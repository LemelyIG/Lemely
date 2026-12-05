import { readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { NavigationType } from "react-router-dom"
import { describe, expect, it } from "vitest"
import { FOCUS_HEADING_STATE, focusHeadingWhenReady, shouldFocusHeading, wantsHeadingFocus, type HeadingLike } from "@/lib/focusHeading"

/*
 * Task 3 fix round (I1): choosing a child navigates, and on subject, tutoring, tutor-access and session
 * routes the old page unmounts, so focus fell to BODY. The switch now moves focus to the new page's h1.
 * No jsdom in this suite, so the focus logic is driven through a fake root and environment.
 */

const SRC = join(fileURLToPath(new URL(".", import.meta.url)), "../../../src")
const read = (p: string) => readFileSync(join(SRC, p), "utf8")

type FakeHeading = HeadingLike & { attrs: Record<string, string>; focusCount: number; focusArgs: unknown[] }

function heading(): FakeHeading {
  const attrs: Record<string, string> = {}
  const h: FakeHeading = {
    attrs,
    focusCount: 0,
    focusArgs: [],
    isConnected: true,
    hasAttribute: (n) => n in attrs,
    setAttribute: (n, v) => void (attrs[n] = v),
    focus(options) {
      h.focusArgs.push(options)
      h.focusCount += 1
      env.activeEl = h
    },
  }
  return h
}

const BODY = { body: true }
const env = {
  activeEl: BODY as unknown,
  focusChanges: [] as (() => void)[],
  changes: [] as (() => void)[],
  timeouts: [] as (() => void)[],
  cancelled: false,
  api: {
    body: BODY as unknown,
    active: () => env.activeEl,
    watch(onChange: () => void) {
      env.changes.push(onChange)
      return () => void (env.cancelled = true)
    },
    watchFocus(onFocus: () => void) {
      env.focusChanges.push(onFocus)
      return () => void (env.focusChanges = [])
    },
    after(fn: () => void) {
      env.timeouts.push(fn)
      return () => void (env.cancelled = true)
    },
  },
}
function reset() {
  env.activeEl = BODY
  env.changes = []
  env.focusChanges = []
  env.timeouts = []
  env.cancelled = false
}

describe("the child switch carries a focus request", () => {
  it("wantsHeadingFocus reads only the explicit flag", () => {
    expect(wantsHeadingFocus(FOCUS_HEADING_STATE)).toBe(true)
    expect(wantsHeadingFocus(null)).toBe(false)
    expect(wantsHeadingFocus(undefined)).toBe(false)
    expect(wantsHeadingFocus({ navDirection: "back" })).toBe(false)
    expect(wantsHeadingFocus("focusHeading")).toBe(false)
  })
  it("I1-new: only a PUSH carrying the flag moves focus; Back, Forward and reload (POP) and REPLACE never do", () => {
    expect(shouldFocusHeading(NavigationType.Push, FOCUS_HEADING_STATE)).toBe(true)
    // history.state.usr carries the flag back on Back/Forward/reload, as a POP.
    expect(shouldFocusHeading(NavigationType.Pop, FOCUS_HEADING_STATE)).toBe(false)
    expect(shouldFocusHeading(NavigationType.Replace, FOCUS_HEADING_STATE)).toBe(false)
    expect(shouldFocusHeading(NavigationType.Push, null)).toBe(false)
    expect(shouldFocusHeading(NavigationType.Push, { navDirection: "back" })).toBe(false)
  })
  it("ChildSwitcher navigates with the flag, and the parent shell acts on it", () => {
    expect(read("portals/parent/ChildSwitcher.tsx")).toMatch(/navigate\(switchChildPath\(.*\), \{ state: FOCUS_HEADING_STATE \}\)/)
    expect(read("portals/parent/shell.tsx")).toContain("useFocusHeadingAfterSwitch()")
  })
})

describe("focusHeadingWhenReady", () => {
  it("focuses the h1 at once and makes it focusable", () => {
    reset()
    const h1 = heading()
    focusHeadingWhenReady({ querySelector: () => h1 }, env.api)
    expect(h1.focusCount).toBe(1)
    expect(h1.attrs.tabindex).toBe("-1")
    expect(env.activeEl).toBe(h1)
  })
  it("I1-new: focuses without scrolling, so ScrollRestoration is not undone", () => {
    reset()
    const h1 = heading()
    focusHeadingWhenReady({ querySelector: () => h1 }, env.api)
    expect(h1.focusArgs).toEqual([{ preventScroll: true }])
  })
  it("keeps an h1 that is already focusable as it is", () => {
    reset()
    const h1 = heading()
    h1.setAttribute("tabindex", "0")
    focusHeadingWhenReady({ querySelector: () => h1 }, env.api)
    expect(h1.attrs.tabindex).toBe("0")
  })
  it("waits for an h1 that is not there yet, then focuses it once", () => {
    reset()
    let current: ReturnType<typeof heading> | null = null
    focusHeadingWhenReady({ querySelector: () => current }, env.api)
    expect(env.activeEl).toBe(BODY)
    current = heading()
    env.changes.forEach((fn) => fn())
    env.changes.forEach((fn) => fn())
    expect(current.focusCount).toBe(1)
  })
  it("leaves focus alone after the user focuses another control while waiting", () => {
    reset()
    let current: ReturnType<typeof heading> | null = null
    focusHeadingWhenReady({ querySelector: () => current }, env.api)
    env.activeEl = { link: true }
    env.focusChanges.forEach((fn) => fn())
    // The control can disappear too, but that must not revive the focus request.
    env.activeEl = BODY
    current = heading()
    env.changes.forEach((fn) => fn())
    expect(current.focusCount).toBe(0)
  })
  it("follows a loading h1 that is replaced by the loaded one", () => {
    reset()
    const loading = heading()
    let current = loading
    focusHeadingWhenReady({ querySelector: () => current }, env.api)
    expect(env.activeEl).toBe(loading)
    loading.isConnected = false
    env.activeEl = BODY
    current = heading()
    env.changes.forEach((fn) => fn())
    expect(current.focusCount).toBe(1)
    expect(env.activeEl).toBe(current)
  })
  it("does not take focus back from a control the user moved to", () => {
    reset()
    const loading = heading()
    let current = loading
    focusHeadingWhenReady({ querySelector: () => current }, env.api)
    const elsewhere = { link: true }
    loading.isConnected = false
    env.activeEl = elsewhere
    current = heading()
    env.changes.forEach((fn) => fn())
    expect(current.focusCount).toBe(0)
    expect(env.activeEl).toBe(elsewhere)
  })
  it("stops watching when cancelled or when the window ends", () => {
    reset()
    const cancel = focusHeadingWhenReady({ querySelector: () => null }, env.api)
    cancel()
    expect(env.cancelled).toBe(true)
    reset()
    focusHeadingWhenReady({ querySelector: () => null }, env.api)
    env.timeouts.forEach((fn) => fn())
    expect(env.cancelled).toBe(true)
  })
})
