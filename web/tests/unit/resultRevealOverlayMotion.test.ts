import { afterAll, afterEach, describe, expect, it, vi } from "vitest"
import type { PaperResult } from "@/lib/paperResultTypes"
import { FakeEvent, FakeNode, byText, find, installFakeDom, mount, type Mounted } from "./support/fakeDom"

/* The overlay with full motion: Binny hops, then onSettled moves the phase on. Escape mid-flight skips the hops. */

const dom = installFakeDom()
Object.assign(dom.document, { oninput: null })
Object.assign(FakeNode.prototype, { animate: () => ({ finished: Promise.resolve(), cancel() {} }) })
vi.stubGlobal("requestAnimationFrame", (cb: () => void) => setTimeout(cb, 0))
vi.stubGlobal("cancelAnimationFrame", (id: number) => clearTimeout(id))
vi.mock("@/lib/scrollLock", () => ({ lockScroll: () => () => {} }))
vi.mock("@/lib/celebration", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/celebration")>()),
  prefersReducedMotion: () => false,
}))

const { act, createElement: h } = await import("react")
const { RevealOverlay } = await import("@/portals/student/screens/result/RevealOverlay")

const result = {
  attemptId: "a1", viewer: "student", subjectCode: "0580", awardedMarks: 32, maxMarks: 40, grade: "A", questions: [],
} as unknown as PaperResult

let view: Mounted | null = null
afterAll(() => dom.restore())
afterEach(async () => {
  vi.useRealTimers()
  await view?.unmount()
  view = null
})

const phase = (root: FakeNode, name: string) => find(root, (n) => n.getAttribute("data-phase") === name) !== null
const key = (name: string) => Object.assign(new FakeEvent("keydown"), { key: name, repeat: false })

async function startReveal() {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] })
  Object.assign(window, { innerHeight: 844 })
  view = await mount(dom, h(RevealOverlay, { result, onDocked: () => {} }))
  const root = dom.document.body
  await act(async () => {
    find(root, (n) => n.getAttribute("aria-label") === "Hold to reveal your grade")!.dispatchEvent(key("Enter"))
  })
  return root
}

describe("RevealOverlay with full motion", () => {
  it("celebrates while Binny hops, then settles into ready", async () => {
    const root = await startReveal()
    expect(phase(root, "celebrate")).toBe(true)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000)
    })
    expect(phase(root, "ready")).toBe(true)
    expect(find(root, byText("button", "See my result"))).not.toBeNull()
  })

  it("Escape during the celebration skips the hops and shows the result", async () => {
    const root = await startReveal()
    expect(phase(root, "celebrate")).toBe(true)
    await act(async () => {
      find(root, (n) => n.getAttribute("role") === "dialog")!.dispatchEvent(key("Escape"))
    })
    expect(phase(root, "ready")).toBe(true)
    // The count loop is cancelled by the phase change: the number on screen must still be the final one.
    expect(find(root, (n) => n.getAttribute("class") === "s1-res-score")!.textContent).toBe("32/40")
  })

  it("keeps focus inside the dialog when the hold layer goes inert, so Escape still reaches it", async () => {
    const root = await startReveal()
    const dialog = find(root, (n) => n.getAttribute("role") === "dialog")!
    expect(dom.document.activeElement === dialog).toBe(true)
  })
})
