import { createElement } from "react"
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest"
import { byText, click, find, FakeNode, installFakeDom, mount, type FakeDom } from "./support/fakeDom"
import { installPointer } from "./support/pointerDom"
import type { CapturedPage } from "@/lib/scan/captureModel"

/*
 * The real "Fix crop" screen, mounted over the in-memory DOM. Cutting the crop takes a moment; the url of the
 * result is made when it is done, so a screen that was left meanwhile (Back, Delete, the owner going away) must
 * not make one: nobody would be left to free it. The canvas, the image and the perspective warp are stand-ins.
 */
vi.mock("@/lib/scanner", () => ({ correctPerspective: () => ({}) }))

let dom: FakeDom
beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

const page: CapturedPage = { id: "p1", url: "blob:p1", originalUrl: "blob:original-p1", sourceWidth: 10, sourceHeight: 10, quad: null, issue: null, edge: null, crop: null }

async function open() {
  installPointer(dom, true)
  ;(FakeNode.prototype as unknown as Record<string, unknown>).getBoundingClientRect = () => ({ width: 390, height: 520, left: 0, top: 0 })
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} })
  // The image decodes when `finishDecode` is called, so a save can be left half done.
  let finishDecode = () => {}
  vi.stubGlobal("Image", class { src = ""; naturalWidth = 10; naturalHeight = 10; decode = () => new Promise<void>((resolve) => { finishDecode = resolve }) })
  const make = dom.document.createElement.bind(dom.document)
  vi.spyOn(dom.document, "createElement").mockImplementation((tag: string) => {
    const node = make(tag)
    if (tag === "canvas") Object.assign(node, { getContext: () => ({ drawImage() {}, putImageData() {}, translate() {}, rotate() {} }), toBlob: (done: (b: Blob) => void) => done(new Blob(["x"])) })
    return node
  })
  // Urls alive right now: made and not yet freed.
  const live = new Set<string>()
  let n = 0
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => { const url = `blob:cut-${++n}`; live.add(url); return url })
  vi.spyOn(URL, "revokeObjectURL").mockImplementation((url) => { live.delete(url) })
  const onSave = vi.fn()
  const { FixCrop } = await import("@/components/scan/FixCrop")
  const view = await mount(dom, createElement(FixCrop, { page, pageNo: 1, onSave, onRetake: () => undefined, onDelete: () => undefined, onBack: () => undefined }))
  const save = async () => { const b = find(dom.document.body, byText("button", "Save")); if (!b) throw new Error('no "Save" button'); await click(b) }
  const settle = async () => { const { act } = await import("react"); await act(async () => { await new Promise((r) => setTimeout(r, 0)) }) }
  return { view, live, onSave, save, settle, finishDecode: async () => { finishDecode(); await settle() } }
}

describe("Fix crop save", () => {
  it("hands the cut page over when the screen is still open", async () => {
    const s = await open()
    await s.save()
    await s.finishDecode()
    expect(s.onSave).toHaveBeenCalledTimes(1)
    expect(s.onSave.mock.calls[0][1]).toBe("blob:cut-1")
    expect(s.live.has("blob:cut-1")).toBe(true)
    await s.view.unmount()
  })

  it("makes no url, and hands nothing over, when the screen is left while the crop is being cut", async () => {
    const s = await open()
    await s.save()
    await s.view.unmount()
    await s.finishDecode()
    expect(s.onSave).not.toHaveBeenCalled()
    expect([...s.live]).toEqual([])
  })
})
