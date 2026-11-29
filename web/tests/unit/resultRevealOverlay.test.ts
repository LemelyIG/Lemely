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

vi.stubGlobal("requestAnimationFrame", (cb: () => void) => setTimeout(cb, 0))
vi.stubGlobal("cancelAnimationFrame", (id: number) => clearTimeout(id))

const scroll = vi.hoisted(() => ({ lock: vi.fn(), release: vi.fn() }))
vi.mock("@/lib/scrollLock", () => ({ lockScroll: () => { scroll.lock(); return scroll.release } }))

vi.mock("@/lib/celebration", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/celebration")>()),
  prefersReducedMotion: () => true,
}))

const { act, createElement: h } = await import("react")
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

  it("holds with no Binny and no result on screen", async () => {
    setViewport(844)
    view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
    const root = dom.document.body
    expect(holdButton(root)).not.toBeNull()
    expect(flyer(root) !== null).toBe(false)
    expect(find(root, (n) => n.getAttribute("data-phase") === "hold")).not.toBeNull()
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

  it("keeps the score and the grade LTR so RTL cannot reorder them", async () => {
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
})
