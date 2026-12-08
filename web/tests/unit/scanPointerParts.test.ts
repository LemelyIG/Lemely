import { createElement } from "react"
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { act } from "react"
import { byText, click, find, installFakeDom, mount, type FakeDom, type Mounted } from "./support/fakeDom"
import { installPointer } from "./support/pointerDom"
import { PagesReview } from "@/components/scan/PagesReview"
import { useFileDragOver } from "@/components/scan/DropVeil"
import type { CaptureState, CapturedPage } from "@/lib/scan/captureModel"

/* Parts of the scan flow whose handling depends on the primary pointer, mounted with a controllable pointer. */
let dom: FakeDom
beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())
beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

const page = (id: string, issue: CapturedPage["issue"]): CapturedPage => ({ id, url: `blob:${id}`, originalUrl: `blob:${id}`, sourceWidth: 1, sourceHeight: 1, quad: null, issue, edge: issue === "cut_off" ? "left" : null, crop: null })
const capture = (...pages: CapturedPage[]): CaptureState => ({ pages, retakeId: null, flash: 0 })

async function review(coarse: boolean, state: CaptureState) {
  installPointer(dom, coarse)
  const calls = { edit: vi.fn(), remove: vi.fn() }
  const view = await mount(dom, createElement(PagesReview, { capture: state, onBack: () => undefined, onEdit: calls.edit, onRemove: calls.remove, onAddPage: () => undefined, onNext: () => undefined, onMove: () => undefined, onSort: () => undefined, onUnsort: () => undefined, onPlace: () => undefined }))
  return { view, calls }
}

describe("PagesReview way on", () => {
  const nextButton = (view: Mounted) => find(view.container, byText("button", "Looks right"))!
  it("is enabled for clean pages and disabled while a send is pending", async () => {
    installPointer(dom, true)
    const props = { capture: capture(page("ok", null)), onBack: () => undefined, onEdit: () => undefined, onRemove: () => undefined, onAddPage: () => undefined, onNext: () => undefined, onMove: () => undefined, onSort: () => undefined, onUnsort: () => undefined, onPlace: () => undefined }
    const idle = await mount(dom, createElement(PagesReview, props))
    expect(nextButton(idle).attrs.has("disabled")).toBe(false)
    await idle.unmount()
    const busy = await mount(dom, createElement(PagesReview, { ...props, pending: true }))
    expect(nextButton(busy).attrs.has("disabled")).toBe(true)
    await busy.unmount()
  })
})

describe("PagesReview problem action", () => {
  it("a blurry page offers Remove page without a camera, and it removes that page", async () => {
    const { view, calls } = await review(false, capture(page("ok", null), page("blur", "blurry")))
    await click(find(view.container, byText("button", "Remove page"))!)
    expect(calls.remove).toHaveBeenCalledWith("blur")
    expect(calls.edit).not.toHaveBeenCalled()
    await view.unmount()
  })

  it("a blurry page offers Retake with a camera, and it opens that page", async () => {
    const { view, calls } = await review(true, capture(page("blur", "blurry")))
    expect(find(view.container, byText("button", "Remove page"))).toBeNull()
    await click(find(view.container, byText("button", "Retake"))!)
    expect(calls.edit).toHaveBeenCalledWith("blur")
    expect(calls.remove).not.toHaveBeenCalled()
    await view.unmount()
  })

  it("a cut-off page opens its crop on any device", async () => {
    const { view, calls } = await review(false, capture(page("cut", "cut_off")))
    await click(find(view.container, byText("button", "Fix crop"))!)
    expect(calls.edit).toHaveBeenCalledWith("cut")
    expect(calls.remove).not.toHaveBeenCalled()
    await view.unmount()
  })
})

describe("useFileDragOver", () => {
  function Probe({ enabled }: { enabled: boolean }) {
    return createElement("p", null, String(useFileDragOver(enabled)))
  }
  async function probe(coarse: boolean) {
    installPointer(dom, coarse)
    const listeners = new Map<string, (e: unknown) => void>()
    const view = dom.document.defaultView as Record<string, unknown>
    view.addEventListener = (type: string, fn: (e: unknown) => void) => { listeners.set(type, fn) }
    view.removeEventListener = (type: string) => { listeners.delete(type) }
    const m = await mount(dom, createElement(Probe, { enabled: true }))
    const drag = async (type: string) => {
      const fn = listeners.get(type)
      if (fn) await act(async () => fn({ dataTransfer: { types: ["Files"] }, preventDefault: () => undefined }))
    }
    return { m, drag, listening: () => listeners.has("dragenter") }
  }

  it("shows the drag state on a fine pointer", async () => {
    const p = await probe(false)
    await p.drag("dragenter")
    expect(p.m.container.textContent).toBe("true")
    await p.m.unmount()
  })

  it("never listens, and never shows a drag state, on a touch screen", async () => {
    const p = await probe(true)
    expect(p.listening()).toBe(false)
    await p.drag("dragenter")
    expect(p.m.container.textContent).toBe("false")
    await p.m.unmount()
  })
})
