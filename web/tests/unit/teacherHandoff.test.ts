import { createElement } from "react"
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { byTag, find, installFakeDom, mount, type FakeDom } from "./support/fakeDom"
import { installPointer, pickFiles, type PointerDom } from "./support/pointerDom"
import { MarkClassSet } from "@/portals/teacher/home/MarkClassSet"

/*
 * The teacher home hands picked PDFs to the upload screen after a 1.7 s tick. On a phone the
 * hand-off must survive a pointer change and must die with the page.
 */
let dom: FakeDom
let pointer: PointerDom
const pdf = new File(["x"], "paper.pdf", { type: "application/pdf" })

beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())
beforeEach(() => { vi.useFakeTimers(); pointer = installPointer(dom, true) })
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

async function pickOnPhone(coarse = true) {
  pointer = installPointer(dom, coarse)
  const onFiles = vi.fn()
  const view = await mount(dom, createElement(MarkClassSet, { lastUpload: null, onFiles }))
  const input = find(view.container, byTag("input"))
  if (!input) throw new Error("no file input")
  await pickFiles(input, [pdf])
  return { onFiles, view }
}
const tick = async (ms: number) => { const { act } = await import("react"); await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }

describe("MarkClassSet hand-off on a touch screen", () => {
  it("hands the picked files over after the delay", async () => {
    const { onFiles, view } = await pickOnPhone()
    expect(onFiles).not.toHaveBeenCalled()
    await tick(2000)
    expect(onFiles).toHaveBeenCalledWith([pdf])
    await view.unmount()
  })

  it.each([true, false])("keeps the queued files when the pointer changes inside the window (starting coarse: %s)", async (coarse) => {
    const { onFiles, view } = await pickOnPhone(coarse)
    await tick(800)
    await pointer.flip(!coarse)
    await tick(1500)
    expect(onFiles).toHaveBeenCalledTimes(1)
    expect(onFiles).toHaveBeenCalledWith([pdf])
    await view.unmount()
  })

  it("cancels the hand-off when the page is left inside the window", async () => {
    const { onFiles, view } = await pickOnPhone()
    await tick(800)
    await view.unmount()
    await tick(2000)
    expect(onFiles).not.toHaveBeenCalled()
  })
})

describe("TeacherSetup on a touch screen", () => {
  it("clears the Copied timer when the page is left", async () => {
    const { MemoryRouter } = await import("react-router-dom")
    const { TeacherSetup } = await import("@/portals/teacher/home/TeacherSetup")
    const { byText, click } = await import("./support/fakeDom")
    pointer = installPointer(dom, true)
    vi.stubGlobal("requestAnimationFrame", (fn: () => void) => setTimeout(fn, 16))
    vi.stubGlobal("cancelAnimationFrame", (id: number) => clearTimeout(id))
    const progress = { created: true, uploaded: false, reviewed: false, done: 1, complete: false }
    const firstClass = { id: "c", label: "Year 10", studentCount: 3, joinCode: "ABC123" } as never
    const view = await mount(dom, createElement(MemoryRouter, null, createElement(TeacherSetup, { progress, firstClass, unlocks: [], onFiles: () => undefined })))
    const copy = find(view.container, byText("button", "Copy"))
    if (!copy) throw new Error("no Copy button")
    await click(copy)
    expect(vi.getTimerCount()).toBeGreaterThan(0)
    await view.unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})

describe("page-wide drops are for a fine pointer only", () => {
  async function withWindow(coarse: boolean) {
    pointer = installPointer(dom, coarse)
    const handlers = new Map<string, (e: unknown) => void>()
    const view = dom.document.defaultView as Record<string, unknown>
    view.addEventListener = (type: string, fn: (e: unknown) => void) => { handlers.set(type, fn) }
    view.removeEventListener = (type: string) => { handlers.delete(type) }
    const doc = dom.document as unknown as Record<string, unknown>
    doc.querySelector = () => null
    ;(dom.document.body as unknown as Record<string, unknown>).style = { position: "" }
    const { act } = await import("react")
    const drop = async () => {
      const prevented = vi.fn()
      await act(async () => handlers.get("drop")?.({ dataTransfer: { types: ["Files"], files: [pdf] }, preventDefault: prevented }))
      return prevented
    }
    return { drop }
  }
  const progress = { created: true, uploaded: false, reviewed: false, done: 1, complete: false }

  it.each([[false, 1], [true, 0]])("MarkClassSet (coarse pointer: %s) takes a dropped file %i time(s)", async (coarse, times) => {
    const s = await withWindow(coarse)
    const onFiles = vi.fn()
    const view = await mount(dom, createElement(MarkClassSet, { lastUpload: null, onFiles }))
    await s.drop()
    await tick(2000)
    expect(onFiles).toHaveBeenCalledTimes(times)
    await view.unmount()
  })

  it.each([[false, 1], [true, 0]])("TeacherSetup (coarse pointer: %s) takes a dropped file %i time(s)", async (coarse, times) => {
    const { MemoryRouter } = await import("react-router-dom")
    const { TeacherSetup } = await import("@/portals/teacher/home/TeacherSetup")
    vi.stubGlobal("requestAnimationFrame", (fn: () => void) => setTimeout(fn, 16))
    vi.stubGlobal("cancelAnimationFrame", (id: number) => clearTimeout(id))
    const s = await withWindow(coarse)
    const onFiles = vi.fn()
    const view = await mount(dom, createElement(MemoryRouter, null, createElement(TeacherSetup, { progress, firstClass: null, unlocks: [], onFiles })))
    await s.drop()
    expect(onFiles).toHaveBeenCalledTimes(times)
    await view.unmount()
  })

  it("a file dragged onto a touch screen is still kept from navigating the page away", async () => {
    const s = await withWindow(true)
    const view = await mount(dom, createElement(MarkClassSet, { lastUpload: null, onFiles: () => undefined }))
    expect(await s.drop()).toHaveBeenCalled()
    await view.unmount()
  })
})
