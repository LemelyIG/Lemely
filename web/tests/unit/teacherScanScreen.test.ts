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
  assemble: vi.fn(async () => new File(["%PDF"], "scan.pdf", { type: "application/pdf" })),
  toast: vi.fn(),
  photoToPage: vi.fn(async (file: File) => ({ id: `page-${file.name}`, url: `blob:${file.name}`, originalUrl: `blob:original-${file.name}`, sourceWidth: 1, sourceHeight: 1, quad: null, issue: null, edge: null, crop: null })),
  crops: 0,
}))
vi.mock("@/lib/markingApi", () => ({ uploadTeacherScan: h.upload, createBatch: async () => ({ batchId: "batch-1" }) }))
const idle = vi.hoisted(() => ({ mutate: () => undefined, isPending: false, isError: false, error: null, variables: null, reset: () => undefined }))
vi.mock("@/lib/hooks/useMarkingApi", () => ({
  markingKeys: { recent: ["recent"] },
  useRecentUploads: () => ({ data: { uploads: [] }, isPending: false, isError: false, refetch: () => undefined }),
  useBatch: () => ({ data: undefined, isPending: false }),
  useChooseStudent: () => idle,
  useReleaseBatch: () => idle,
  useRetryCoverRead: () => idle,
  useShowPaper: () => idle,
}))
vi.mock("@/lib/hooks/useTeacherApi", () => ({
  useRegradePaper: () => idle,
  useTeacherClasses: () => ({ isSuccess: true, data: { classes: [{ classId: "c1" }] } }),
}))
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
// The stub marks `pending` but never disables the button, so a second tap always reaches the handler: the handler's own guard is what stops it.
vi.mock("@/components/scan/PagesReview", async () => {
  const { createElement: h2 } = await import("react")
  return {
    PagesReview: (p: { capture: { pages: { id: string }[] }; onAddPage: () => void; onRemove: (id: string) => void; onEdit: (id: string) => void; onNext: () => void; pending?: boolean }) =>
      h2("div", null, h2("p", null, `pages screen: ${p.capture.pages.length}`), h2("button", { onClick: p.onAddPage }, "Add page"), h2("button", { onClick: () => p.onRemove(p.capture.pages[0].id) }, "Remove first"), h2("button", { onClick: () => p.onEdit(p.capture.pages.at(-1)!.id) }, "Edit last"), h2("button", { onClick: p.onNext, "data-busy": p.pending ? "true" : undefined }, "Send for marking")),
  }
})
// Each save hands back a fresh url, as the real crop does.
vi.mock("@/components/scan/FixCrop", async () => {
  const { createElement: h2 } = await import("react")
  return {
    FixCrop: (p: { page: { id: string }; onSave: (crop: unknown, url: string) => void; onDelete: () => void; onBack: () => void }) =>
      h2("div", null, h2("p", null, `crop screen: ${p.page.id}`), h2("button", { onClick: () => p.onSave({ page: 1, corners: [], rotation: 0 }, `blob:crop-${++h.crops}`) }, "Save crop"), h2("button", { onClick: p.onDelete }, "Delete page"), h2("button", { onClick: p.onBack }, "Back from crop")),
  }
})
// The sheets are portal-based and out of scope here: this file is about the capture and send steps.
vi.mock("@/components/scan/BatchSheet", () => ({ BatchSheet: () => null, ReleaseConfirmSheet: () => null }))
vi.mock("@/components/scan/ClassPicker", () => ({ ClassPicker: () => null }))
// The Send step is the hook's `assemble(filename)`; the page urls here are fake, so the PDF assembly is stubbed whole.
vi.mock("@/lib/scan/useNormalisedPages", () => ({ useNormalisedPages: () => () => h.assemble() }))

import { MarkPapers } from "@/portals/teacher/screens/upload/MarkPapers"

let dom: FakeDom
beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())
// Sending reads the signed-in teacher from `localStorage` (the upload's owner); CI's Node has none, and no one is signed in here.
beforeEach(() => { vi.clearAllMocks(); h.crops = 0; vi.stubGlobal("localStorage", { getItem: () => null, setItem: () => {}, removeItem: () => {} }) })
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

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

/** The next upload stays open until `finish` is called, so the screen can be used while it runs. */
function slowUpload() {
  let finish = () => {}
  h.upload.mockImplementationOnce(() => new Promise<Record<string, never>>((resolve) => { finish = () => resolve({}) }))
  return { finish: async () => { finish(); await settle() } }
}
async function onPagesScreen(coarse = false) {
  vi.stubGlobal("fetch", async () => ({ blob: async () => new Blob(["x"]) }))
  const s = await open(coarse)
  await pickFiles(s.photosInput(), [png("a.png")])
  await settle()
  expect(s.text("pages screen: 1")).toBe(true)
  return s
}

describe("Send for marking from the pages screen", () => {
  it("a second tap while the first upload runs does not upload again", async () => {
    const s = await onPagesScreen()
    const upload = slowUpload()
    await s.press("Send for marking")
    await settle()
    expect(h.upload).toHaveBeenCalledTimes(1)
    await s.press("Send for marking")
    await settle()
    expect(h.upload).toHaveBeenCalledTimes(1)
    await upload.finish()
    await s.view.unmount()
  })

  it("a second tap while the pages are still being put into one PDF does not upload twice", async () => {
    const s = await onPagesScreen()
    let release = () => {}
    h.assemble.mockImplementationOnce(() => new Promise<File>((resolve) => { release = () => resolve(new File(["%PDF"], "scan.pdf", { type: "application/pdf" })) }))
    await s.press("Send for marking")
    await settle()
    expect(h.assemble).toHaveBeenCalledTimes(1)
    expect(h.upload).not.toHaveBeenCalled()
    await s.press("Send for marking")
    await settle()
    release()
    await settle()
    expect(h.assemble).toHaveBeenCalledTimes(1)
    expect(h.upload).toHaveBeenCalledTimes(1)
    await s.view.unmount()
  })

  it("a page taken while the upload runs survives it, and only the sent page's previews are freed", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await onPagesScreen()
    const upload = slowUpload()
    await s.press("Send for marking")
    await settle()
    await pickFiles(s.photosInput(), [png("b.png")])
    await settle()
    expect(s.text("pages screen: 2")).toBe(true)
    await upload.finish()
    expect(s.text("pages screen: 1")).toBe(true)
    expect(revoke).toHaveBeenCalledWith("blob:a.png")
    expect(revoke).toHaveBeenCalledWith("blob:original-a.png")
    expect(revoke).not.toHaveBeenCalledWith("blob:b.png")
    expect(revoke).not.toHaveBeenCalledWith("blob:original-b.png")
    await s.view.unmount()
    // Leaving the screen frees what is still held.
    expect(revoke).toHaveBeenCalledWith("blob:b.png")
  })

  it("the Send button is marked busy while the upload runs and is free again for pages taken meanwhile", async () => {
    const s = await onPagesScreen()
    const sendButton = () => find(s.view.container, byText("button", "Send for marking"))
    expect(sendButton()?.getAttribute("data-busy")).toBeNull()
    const upload = slowUpload()
    await s.press("Send for marking")
    await settle()
    expect(sendButton()?.getAttribute("data-busy")).toBe("true")
    await pickFiles(s.photosInput(), [png("b.png")])
    await settle()
    await upload.finish()
    expect(sendButton()?.getAttribute("data-busy")).toBeNull()
    await s.view.unmount()
  })

  it("with nothing taken meanwhile, a finished upload returns to the start screen", async () => {
    const s = await onPagesScreen()
    await s.press("Send for marking")
    await settle()
    expect(h.upload).toHaveBeenCalledTimes(1)
    expect(s.text("pages screen")).toBe(false)
    expect(s.text("Mark papers")).toBe(true)
    await s.view.unmount()
  })
})

describe("Send for marking: what the screen shows when the upload ends", () => {
  it("a camera opened during the upload stays open", async () => {
    const s = await onPagesScreen(true)
    const upload = slowUpload()
    await s.press("Send for marking")
    await settle()
    await s.press("Add page")
    expect(s.text("camera screen")).toBe(true)
    await upload.finish()
    expect(s.text("camera screen")).toBe(true)
    await s.view.unmount()
  })

  it("the crop screen of a page taken during the upload stays open", async () => {
    const s = await onPagesScreen()
    const upload = slowUpload()
    await s.press("Send for marking")
    await settle()
    await pickFiles(s.photosInput(), [png("b.png")])
    await settle()
    await s.press("Edit last")
    expect(s.text("crop screen: page-b.png")).toBe(true)
    await upload.finish()
    expect(s.text("crop screen: page-b.png")).toBe(true)
    await s.view.unmount()
  })

  it("the crop screen of the page that was sent gives way to the pages taken meanwhile", async () => {
    const s = await onPagesScreen()
    const upload = slowUpload()
    await s.press("Send for marking")
    await settle()
    await s.press("Edit last")
    expect(s.text("crop screen: page-a.png")).toBe(true)
    await upload.finish()
    expect(s.text("crop screen")).toBe(false)
    expect(s.text("Mark papers")).toBe(true)
    await s.view.unmount()
  })
})

describe("Send for marking after a failure", () => {
  it("a failed upload frees the Send button for the next pages", async () => {
    const s = await onPagesScreen()
    h.upload.mockRejectedValueOnce(Object.assign(new Error("offline"), { status: 0 }))
    await s.press("Send for marking")
    await settle()
    expect(h.upload).toHaveBeenCalledTimes(1)
    await pickFiles(s.photosInput(), [png("b.png")])
    await settle()
    expect(s.text("pages screen: 1")).toBe(true)
    await s.press("Send for marking")
    await settle()
    expect(h.upload).toHaveBeenCalledTimes(2)
    await s.view.unmount()
  })

  it("a failed PDF assembly keeps the pages and frees the Send button for another try", async () => {
    const s = await onPagesScreen()
    h.assemble.mockRejectedValueOnce(new Error("pdf"))
    await s.press("Send for marking")
    await settle()
    expect(h.toast).toHaveBeenCalledTimes(1)
    expect(h.upload).not.toHaveBeenCalled()
    expect(s.text("pages screen: 1")).toBe(true)
    await s.press("Send for marking")
    await settle()
    expect(h.upload).toHaveBeenCalledTimes(1)
    await s.view.unmount()
  })
})

describe("Photos still being read when the screen goes away", () => {
  it("frees the page it makes and reads no more of the batch", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await open(false)
    let release = () => {}
    h.photoToPage.mockImplementationOnce((file: File) => new Promise((resolve) => {
      release = () => resolve({ id: "late", url: "blob:late", originalUrl: "blob:late", sourceWidth: 1, sourceHeight: file.size, quad: null, issue: null, edge: null, crop: null })
    }))
    await pickFiles(s.photosInput(), [png("late.png"), png("later.png")])
    await s.view.unmount()
    release()
    await settle()
    expect(revoke).toHaveBeenCalledWith("blob:late")
    expect(h.photoToPage).toHaveBeenCalledTimes(1)
  })
})

describe("Previews of pages that leave the stack", () => {
  it("Remove frees the page's previews", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await onPagesScreen()
    await s.press("Remove first")
    expect(revoke).toHaveBeenCalledWith("blob:a.png")
    expect(revoke).toHaveBeenCalledWith("blob:original-a.png")
    await s.view.unmount()
  })

  it("Delete on the crop screen frees the page's previews", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await onPagesScreen()
    await s.press("Edit last")
    await s.press("Delete page")
    expect(s.text("pages screen: 0")).toBe(true)
    expect(revoke).toHaveBeenCalledWith("blob:a.png")
    expect(revoke).toHaveBeenCalledWith("blob:original-a.png")
    await s.view.unmount()
  })

  it("a re-crop frees the cut copy it replaces and keeps the photo it is cut from", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    h.photoToPage.mockImplementationOnce(async (file: File) => ({ id: `page-${file.name}`, url: "blob:same", originalUrl: "blob:same", sourceWidth: 1, sourceHeight: 1, quad: null, issue: null, edge: null, crop: null }))
    const s = await onPagesScreen()
    await s.press("Edit last")
    await s.press("Save crop")
    await s.press("Edit last")
    await s.press("Save crop")
    expect(revoke).toHaveBeenCalledWith("blob:crop-1")
    expect(revoke).not.toHaveBeenCalledWith("blob:crop-2")
    expect(revoke).not.toHaveBeenCalledWith("blob:same")
    await s.view.unmount()
    expect(revoke).toHaveBeenCalledWith("blob:crop-2")
    expect(revoke).toHaveBeenCalledWith("blob:same")
  })

  it("a sent page re-cropped during its upload has its latest copy and its photo freed when the upload ends", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await onPagesScreen()
    const upload = slowUpload()
    await s.press("Send for marking")
    await settle()
    await s.press("Edit last")
    await s.press("Save crop")
    expect(revoke).toHaveBeenCalledWith("blob:a.png")
    expect(revoke).not.toHaveBeenCalledWith("blob:crop-1")
    await upload.finish()
    expect(revoke).toHaveBeenCalledWith("blob:crop-1")
    expect(revoke).toHaveBeenCalledWith("blob:original-a.png")
    await s.view.unmount()
  })
})
