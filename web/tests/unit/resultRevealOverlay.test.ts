import { afterAll, afterEach, describe, expect, it, vi } from "vitest"
import type { PaperResult } from "@/lib/paperResultTypes"
import { FakeEvent, byText, find, findAll, installFakeDom, mount, type FakeNode, type Mounted } from "./support/fakeDom"

/*
 * The reveal overlay mounted for real over the in-memory DOM (no jsdom). Reduced motion is on, so the flight
 * places Binny at once and there is no timer to wait on: what is under test is the phase machine and the rule
 * that Binny never lands on the result stack or the button.
 */

const dom = installFakeDom()
Object.assign(dom.document, { oninput: null })

const raf = vi.hoisted(() => ({ calls: 0 }))
vi.stubGlobal("requestAnimationFrame", (cb: () => void) => {
  raf.calls += 1
  return setTimeout(cb, 0)
})
vi.stubGlobal("cancelAnimationFrame", (id: number) => clearTimeout(id))

const scroll = vi.hoisted(() => ({ lock: vi.fn(), release: vi.fn() }))
vi.mock("@/lib/scrollLock", () => ({ lockScroll: () => { scroll.lock(); return scroll.release } }))

vi.mock("@/lib/celebration", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/celebration")>()),
  prefersReducedMotion: () => true,
}))

const { act, createElement: h } = await import("react")
const { freeZone, restPoint } = await import("@/portals/student/screens/result/revealChoreography")
const { RevealOverlay } = await import("@/portals/student/screens/result/RevealOverlay")

const result = {
  attemptId: "a1",
  viewer: "student",
  subjectCode: "0580",
  awardedMarks: 32,
  maxMarks: 40,
  grade: "A",
  questions: [],
} as unknown as PaperResult

let view: Mounted | null = null
afterAll(() => dom.restore())
afterEach(async () => {
  await view?.unmount()
  view = null
})

function setViewport(height: number) {
  Object.assign(window, { innerHeight: height })
}

const holdButton = (root: FakeNode) => find(root, (n) => n.getAttribute("aria-label") === "Hold to reveal your grade")
const flyer = (root: FakeNode) => find(root, (n) => (n.getAttribute("class") ?? "").includes("s1-fly"))

async function reveal(onDocked = () => {}) {
  view = await mount(dom, h(RevealOverlay, { result, onDocked }))
  const root = dom.document.body
  const btn = holdButton(root)!
  await act(async () => {
    const ev = new FakeEvent("keydown")
    Object.assign(ev, { key: "Enter", repeat: false })
    btn.dispatchEvent(ev)
  })
  return root
}

describe("RevealOverlay", () => {
  it("locks scrolling through the shared overlay primitive and releases it on unmount", async () => {
    scroll.lock.mockClear()
    scroll.release.mockClear()
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    expect(scroll.lock).toHaveBeenCalledTimes(1)
    await view.unmount()
    view = null
    expect(scroll.release).toHaveBeenCalledTimes(1)
  })

  it("restores focus to the previously focused control when closed", async () => {
    const previous = dom.document.createElement("button")
    dom.document.body.appendChild(previous)
    previous.focus()
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    await view.unmount()
    view = null
    expect(dom.document.activeElement === previous).toBe(true)
    dom.document.body.removeChild(previous)
  })

  it("keeps keyboard focus in the modal on Tab", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const button = holdButton(dom.document.body)!
    const event = new FakeEvent("keydown")
    Object.assign(event, { key: "Tab", shiftKey: false })
    await act(async () => button.dispatchEvent(event))
    expect(event.defaultPrevented).toBe(true)
    expect(dom.document.activeElement === button).toBe(true)
  })

  it("holds with no Binny, and the result hidden from assistive technology", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    expect(holdButton(root)).not.toBeNull()
    expect(flyer(root) !== null).toBe(false)
    expect(find(root, (n) => n.getAttribute("data-phase") === "hold")).not.toBeNull()
    expect(find(root, (n) => n.getAttribute("class") === "s1-res")?.getAttribute("aria-hidden")).toBe("true")
  })

  it("reveals from the keyboard, then docks through See my result", async () => {
    setViewport(844)
    const onDocked = vi.fn()
    const root = await reveal(onDocked)
    expect(find(root, (n) => n.getAttribute("data-phase") === "ready")).not.toBeNull()
    expect(holdButton(root)?.getAttribute("tabindex")).toBe("-1")
    expect(flyer(root) !== null).toBe(true)
    await act(async () => {
      find(root, byText("button", "See my result"))!.dispatchEvent(new FakeEvent("click"))
      await new Promise((r) => setTimeout(r, 30))
    })
    expect(onDocked).toHaveBeenCalledTimes(1)
  })

  it("keeps the suspense score, the result score and the paper line LTR so RTL cannot reorder them", async () => {
    setViewport(844)
    const root = await reveal()
    const ltr = findAll(root, (n) => n.getAttribute("dir") === "ltr").map((n) => n.getAttribute("class"))
    expect(ltr).toEqual(expect.arrayContaining(["s1-susp", "s1-res-score", "s1-paper-meta"]))
  })

  it("puts no Binny on screen when the viewport leaves him no free zone below the stack", async () => {
    setViewport(500)
    const onDocked = vi.fn()
    const root = await reveal(onDocked)
    expect(flyer(root) !== null).toBe(false)
    // The reveal still completes: the button is reachable and docking does not wait on a Binny who is not there.
    expect(find(root, (n) => n.getAttribute("data-phase") === "ready") !== null).toBe(true)
    await act(async () => {
      find(root, byText("button", "See my result"))!.dispatchEvent(new FakeEvent("click"))
      await new Promise((r) => setTimeout(r, 30))
    })
    expect(onDocked).toHaveBeenCalledTimes(1)
  })

  it("reveals on a click with no pointer behind it (a screen reader's activate)", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    await act(async () => {
      const ev = new FakeEvent("click")
      Object.assign(ev, { detail: 0 })
      holdButton(root)!.dispatchEvent(ev)
    })
    expect(find(root, (n) => n.getAttribute("data-phase") === "ready")).not.toBeNull()
  })

  it("does not reveal on a real click, which is a hold that was too short", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    await act(async () => {
      const ev = new FakeEvent("click")
      Object.assign(ev, { detail: 1 })
      holdButton(root)!.dispatchEvent(ev)
    })
    expect(find(root, (n) => n.getAttribute("data-phase") === "hold")).not.toBeNull()
  })

  it("reveals on Escape, then Escape takes the student to the page", async () => {
    setViewport(844)
    const onDocked = vi.fn()
    view = await mount(dom, h(RevealOverlay, { result, onDocked }))
    const root = dom.document.body
    const dialog = find(root, (n) => n.getAttribute("role") === "dialog")!
    const escape = () => {
      const ev = new FakeEvent("keydown")
      Object.assign(ev, { key: "Escape" })
      return ev
    }
    await act(async () => dialog.dispatchEvent(escape()))
    expect(find(root, (n) => n.getAttribute("data-phase") === "ready")).not.toBeNull()
    await act(async () => {
      dialog.dispatchEvent(escape())
      await new Promise((r) => setTimeout(r, 30))
    })
    expect(onDocked).toHaveBeenCalledTimes(1)
  })

  it("announces the final score once, and only after the count has finished", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    const status = () => find(root, (n) => n.getAttribute("role") === "status")!
    expect(status().textContent).toBe("")
    expect(find(root, (n) => n.getAttribute("class") === "s1-res-score")?.getAttribute("aria-hidden")).toBe("true")
    await act(async () => {
      const ev = new FakeEvent("keydown")
      Object.assign(ev, { key: "Enter", repeat: false })
      holdButton(root)!.dispatchEvent(ev)
    })
    expect(status().textContent).toBe("32 out of 40, grade A")
    expect(find(root, (n) => n.getAttribute("class") === "s1-res")?.getAttribute("aria-hidden")).toBeNull()
  })

  it("ignores a second pointer-down while the hold is running", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const btn = holdButton(dom.document.body)!
    const down = () => {
      const ev = new FakeEvent("pointerdown")
      Object.assign(ev, { pointerId: 1 })
      btn.dispatchEvent(ev)
    }
    let afterFirst = 0
    let afterSecond = 0
    await act(async () => {
      const before = raf.calls
      down()
      afterFirst = raf.calls - before
      down()
      afterSecond = raf.calls - before
    })
    expect(afterFirst).toBe(1)
    expect(afterSecond).toBe(1)
  })

  it("never fires onDocked after it has unmounted", async () => {
    setViewport(844)
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
    try {
      const onDocked = vi.fn()
      const root = await reveal(onDocked)
      await act(async () => {
        find(root, byText("button", "See my result"))!.dispatchEvent(new FakeEvent("click"))
      })
      // The dock timer is now pending; leaving the page must cancel it.
      await view!.unmount()
      view = null
      vi.advanceTimersByTime(1000)
      expect(onDocked).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it("places Binny below the stack as it is when the result shows, not as it was one render before", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    // The stack ends at 640; the unmeasured fallback (440) would rest Binny 20px higher.
    Object.assign(find(root, byText("button", "See my result"))!, { getBoundingClientRect: () => ({ bottom: 640 }) })
    await act(async () => {
      const ev = new FakeEvent("keydown")
      Object.assign(ev, { key: "Enter", repeat: false })
      holdButton(root)!.dispatchEvent(ev)
    })
    const fly = flyer(root)!
    expect(fly).not.toBeNull()
    const y = Number(/translate\([^,]+px,\s*(-?[\d.]+)px\)/.exec(String(fly.style?.transform ?? ""))?.[1])
    const rest = (stackBottom: number) => restPoint(freeZone({ stackBottom, viewportHeight: 844, safeBottom: 0 }), 0).y
    expect(rest(640)).not.toBe(rest(440))
    expect(y).toBe(rest(640))
  })

  it("reveals once: a late Enter or activate after Escape does not restart the celebration", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    const dialog = find(root, (n) => n.getAttribute("role") === "dialog")!
    await act(async () => {
      const ev = new FakeEvent("keydown")
      Object.assign(ev, { key: "Escape" })
      dialog.dispatchEvent(ev)
    })
    expect(find(root, (n) => n.getAttribute("data-phase") === "ready")).not.toBeNull()
    await act(async () => {
      const key = new FakeEvent("keydown")
      Object.assign(key, { key: "Enter", repeat: false })
      holdButton(root)!.dispatchEvent(key)
      const click = new FakeEvent("click")
      Object.assign(click, { detail: 0 })
      holdButton(root)!.dispatchEvent(click)
    })
    expect(find(root, (n) => n.getAttribute("data-phase") === "ready")).not.toBeNull()
    expect(find(root, (n) => n.getAttribute("data-phase") === "celebrate")).toBeNull()
  })

  it("takes the suspense layer out of the tab order and the accessibility tree once revealed", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    const holdui = () => find(root, (n) => n.getAttribute("class") === "s1-holdui")!
    expect(holdui().getAttribute("inert")).toBeNull()
    await act(async () => {
      const ev = new FakeEvent("keydown")
      Object.assign(ev, { key: "Escape" })
      find(root, (n) => n.getAttribute("role") === "dialog")!.dispatchEvent(ev)
    })
    expect(holdui().getAttribute("inert")).not.toBeNull()
  })

  it("makes the page behind inert while it is up and restores it after", async () => {
    setViewport(844)
    const page = dom.document.createElement("div")
    dom.document.body.appendChild(page)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    expect(page.getAttribute("inert")).not.toBeNull()
    const dialog = find(dom.document.body, (n) => n.getAttribute("role") === "dialog")!
    expect(dialog.getAttribute("inert")).toBeNull()
    expect(dialog.getAttribute("tabindex")).toBe("-1")
    await view.unmount()
    view = null
    expect(page.getAttribute("inert")).toBeNull()
    dom.document.body.removeChild(page)
  })
})
