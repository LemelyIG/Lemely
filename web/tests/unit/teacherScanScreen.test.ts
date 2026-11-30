import { createElement } from "react"
import { MemoryRouter } from "react-router-dom"
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { byText, click, find, findAll, installFakeDom, mount, type FakeDom, type FakeNode } from "./support/fakeDom"
import { installPointer, pickFiles } from "./support/pointerDom"
import { IMAGE_ACCEPT, SCAN_ACCEPT } from "@/lib/scanAccept"

/*
 * The teacher's Mark papers screen, mounted for real over the in-memory DOM. Only the network, the
 * camera and the page stack screens are stubbed; the step choice, the pickers and the handlers that
 * wire them are the code under test.
 */
const h = vi.hoisted(() => ({
  upload: vi.fn(async () => ({})),
  toast: vi.fn(),
  photoToPage: vi.fn(async (file: File) => ({ id: `page-${file.name}`, url: "blob:p", originalUrl: "blob:p", sourceWidth: 1, sourceHeight: 1, quad: null, issue: null, edge: null, crop: null })),
}))
vi.mock("@/lib/markingApi", () => ({ uploadTeacherScan: h.upload }))
vi.mock("@/lib/hooks/useMarkingApi", () => ({
  markingKeys: { recent: ["recent"] },
  useRecentUploads: () => ({ data: { uploads: [] }, isPending: false, isError: false, refetch: () => undefined }),
}))
vi.mock("@/lib/hooks/useTeacherApi", () => ({ useRegradePaper: () => ({ mutate: () => undefined, isPending: false, variables: null }) }))
vi.mock("@tanstack/react-query", async (importOriginal) => ({ ...(await importOriginal<typeof import("@tanstack/react-query")>()), useQueryClient: () => ({ invalidateQueries: () => undefined }) }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: h.toast }) }))
vi.mock("@/lib/scan/photoPage", () => ({ photoToPage: h.photoToPage }))
vi.mock("@/lib/scan/pdfThumbs", () => ({ firstPageThumb: async () => null }))
vi.mock("@/lib/sharedScan", () => ({ readSharedScan: async () => null }))
vi.mock("@/components/scan/ScannerCamera", async () => {
  const { createElement: h2 } = await import("react")
  return {
    ScannerCamera: (p: { onOpenUploadSheet: () => void; onClose: () => void }) =>
      h2("div", null, h2("p", null, "camera screen"), h2("button", { onClick: p.onOpenUploadSheet }, "Choose a file or photos"), h2("button", { onClick: p.onClose }, "Close")),
  }
})
vi.mock("@/components/scan/PagesReview", async () => {
  const { createElement: h2 } = await import("react")
  return {
    PagesReview: (p: { capture: { pages: { id: string }[] }; onAddPage: () => void; onRemove: (id: string) => void }) =>
      h2("div", null, h2("p", null, `pages screen: ${p.capture.pages.length}`), h2("button", { onClick: p.onAddPage }, "Add page"), h2("button", { onClick: () => p.onRemove(p.capture.pages[0].id) }, "Remove first")),
  }
})

import { MarkPapers } from "@/portals/teacher/screens/upload/MarkPapers"

let dom: FakeDom
beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())
beforeEach(() => { vi.clearAllMocks() })
afterEach(() => vi.unstubAllGlobals())

const pdf = new File(["%PDF"], "paper.pdf", { type: "application/pdf" })
const png = (name = "page.png") => new File(["x"], name, { type: "image/png" })

async function open(coarse: boolean) {
  installPointer(dom, coarse)
  const view = await mount(dom, createElement(MemoryRouter, null, createElement(MarkPapers)))
  const inputs = () => findAll(view.container, (n) => n.nodeName === "INPUT")
  // The pickers render after the screen, so the last input with each accept list is the screen's own.
  const last = (accept: string) => inputs().filter((n) => n.getAttribute("accept") === accept).at(-1) as FakeNode
  const filesInput = () => last(SCAN_ACCEPT)
  const photosInput = () => last(IMAGE_ACCEPT)
  const text = (t: string) => view.container.textContent.includes(t)
  const press = async (label: string) => { const b = find(view.container, byText("button", label)); if (!b) throw new Error(`no "${label}" button`); await click(b) }
  return { view, filesInput, photosInput, text, press }
}
const settle = async () => { const { act } = await import("react"); await act(async () => { await new Promise((r) => setTimeout(r, 0)) }) }

describe("Choose a file from the camera screen (touch teacher)", () => {
  it("opens the file picker in the same tap", async () => {
    const s = await open(true)
    await s.press("Scan a paper")
    const input = s.filesInput()
    input.click = vi.fn()
    await s.press("Choose a file or photos")
    expect(input.click).toHaveBeenCalledTimes(1)
    await s.view.unmount()
  })

  for (const file of [pdf, png("scan.png")]) {
    it(`keeps the picker input mounted across the step change, so ${file.name} lands as a row and a POST`, async () => {
      const s = await open(true)
      await s.press("Scan a paper")
      const before = s.filesInput()
      before.click = vi.fn()
      await s.press("Choose a file or photos")
      expect(s.text("camera screen")).toBe(false)
      expect(s.filesInput()).toBe(before)
      await pickFiles(before, [file])
      await settle()
      expect(s.text(file.name)).toBe(true)
      expect(h.upload).toHaveBeenCalledTimes(1)
      expect(h.upload.mock.calls[0]).toEqual([file, expect.anything()])
      await s.view.unmount()
    })
  }
})

describe("Add photos on a device with no camera", () => {
  it("a picked photo becomes a page and opens the pages screen", async () => {
    const s = await open(false)
    await pickFiles(s.photosInput(), [png()])
    await settle()
    expect(h.photoToPage).toHaveBeenCalledTimes(1)
    expect(s.text("pages screen: 1")).toBe(true)
    await s.view.unmount()
  })

  it("Add page opens the photo picker, not a camera", async () => {
    const s = await open(false)
    await pickFiles(s.photosInput(), [png()])
    await settle()
    const input = s.photosInput()
    input.click = vi.fn()
    await s.press("Add page")
    expect(input.click).toHaveBeenCalledTimes(1)
    expect(s.text("camera screen")).toBe(false)
    await s.view.unmount()
  })

  it("Add page on a phone opens the camera", async () => {
    const s = await open(true)
    await pickFiles(s.photosInput(), [png()])
    await settle()
    await s.press("Add page")
    expect(s.text("camera screen")).toBe(true)
    await s.view.unmount()
  })

  it("says which files were skipped instead of dropping them quietly", async () => {
    const s = await open(false)
    const huge = png("huge.png")
    Object.defineProperty(huge, "size", { value: 26 * 1024 * 1024 })
    await pickFiles(s.photosInput(), [png(), huge, pdf])
    await settle()
    expect(s.text("pages screen: 1")).toBe(true)
    expect(h.toast).toHaveBeenCalledTimes(1)
    expect(h.toast.mock.calls[0][0]).toMatchObject({ variant: "error", title: "2 files were skipped" })
    expect(h.toast.mock.calls[0][0].description).toContain("huge.png")
    await s.view.unmount()
  })

  it("stays quiet when every photo is usable, and when nothing usable was picked it says so", async () => {
    const s = await open(false)
    await pickFiles(s.photosInput(), [png()])
    await settle()
    expect(h.toast).not.toHaveBeenCalled()
    await s.view.unmount()
    const t = await open(false)
    await pickFiles(t.photosInput(), [pdf])
    await settle()
    expect(h.toast).toHaveBeenCalledTimes(1)
    expect(t.text("pages screen")).toBe(false)
    await t.view.unmount()
  })
})
