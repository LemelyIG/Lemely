import { act, createElement } from "react"
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom"
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { byText, click, find, installFakeDom, mount, type FakeDom } from "./support/fakeDom"
import { installPointer, type PointerDom } from "./support/pointerDom"

/*
 * The student's "get a paper in" screen, mounted for real over the in-memory DOM with a controllable
 * pointer. The network and the screens that need a camera or a sheet are stubbed with buttons that
 * call the props CorrectPaper hands them; the step choice, the flow machine and the handlers that
 * connect them are the code under test.
 */
const h = vi.hoisted(() => ({
  upload: vi.fn(async () => ({ paperId: "paper-1" })),
  photoToPage: vi.fn(async (file: File) => ({ id: `page-${file.name}`, url: `blob:${file.name}`, originalUrl: `blob:${file.name}`, sourceWidth: 1, sourceHeight: 1, quad: null, issue: null, edge: null, crop: null })),
  crops: 0,
  shots: 0,
}))
const quiet = vi.hoisted(() => ({ mutate: () => undefined, isPending: false, isError: false, error: null, refetch: () => undefined }))
vi.mock("@/lib/markingApi", () => ({ uploadStudentScan: h.upload, fetchMarkingPdf: async () => "blob:pdf" }))
vi.mock("@/lib/hooks/useStudentApi", () => ({ useActiveUpload: () => ({ ...quiet, data: null }) }))
vi.mock("@/lib/hooks/useMeApi", () => ({ useProfile: () => ({ data: { emailVerified: true } }) }))
vi.mock("@/lib/hooks/useMarkingApi", () => ({ useDetectPaper: () => quiet, useChoosePaper: () => quiet, useAttachMarkScheme: () => quiet }))
vi.mock("@/lib/hooks/useReferenceApi", () => ({ useReference: () => ({ ...quiet, data: null }) }))
vi.mock("@/lib/scan/usePdfThumbs", () => ({ usePdfThumbs: () => ({ thumbs: [], total: 0 }) }))
vi.mock("@/lib/offline/useUploadQueue", () => ({ useUploadQueue: () => ({ entries: [], retry: () => undefined }) }))
vi.mock("@/lib/offline/uploadQueue", () => ({ enqueueUpload: async () => undefined }))
vi.mock("@/lib/auth/storage", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/auth/storage")>()), getSession: () => ({ userId: "u1" }) }))
vi.mock("@/lib/sharedScan", () => ({ readSharedScan: async () => null }))
vi.mock("@/lib/scan/photoPage", () => ({ photoToPage: h.photoToPage }))
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: () => undefined }) }))
vi.mock("@/lib/pdf/assemblePages", () => ({ assemblePagesToPdf: async () => new File(["%PDF"], "scan.pdf", { type: "application/pdf" }) }))
vi.mock("@/lib/scan/thumbHandoff", () => ({ stashThumbs: () => undefined, revokeUnlessStashed: (url: string) => URL.revokeObjectURL(url) }))
vi.mock("@/components/scan/UploadSheet", () => ({ UploadSheet: () => null }))
vi.mock("@/components/scan/ChangePaperSheet", () => ({ ChangePaperSheet: () => null }))
vi.mock("@/components/scan/MarkingStates", () => ({ MarkingStates: () => null }))
vi.mock("@/components/scan/CameraStateScreen", () => ({ CameraStateScreen: () => null }))
vi.mock("@/components/scan/ScannerCamera", async () => {
  const { createElement: e } = await import("react")
  return {
    ScannerCamera: (p: { dispatch: (a: unknown) => void; onDone: () => void }) =>
      e("div", null, e("p", null, "camera screen"),
        e("button", { onClick: () => p.dispatch({ type: "captured", page: { id: "shot", url: `blob:s${++h.shots}`, originalUrl: `blob:s${h.shots}`, sourceWidth: 1, sourceHeight: 1, quad: null, issue: null, edge: null, crop: null } }) }, "Capture page"),
        e("button", { onClick: p.onDone }, "Done")),
  }
})
vi.mock("@/components/scan/PagesReview", async () => {
  const { createElement: e } = await import("react")
  return {
    PagesReview: (p: { capture: { pages: { id: string }[] }; onBack: () => void; onAddPage: () => void; onRemove: (id: string) => void; onEdit: (id: string) => void; onNext: () => void }) =>
      e("div", null, e("p", null, `pages screen: ${p.capture.pages.length}`),
        e("button", { onClick: p.onBack }, "Back"), e("button", { onClick: p.onAddPage }, "Add page"), e("button", { onClick: p.onNext }, "Send"),
        e("button", { onClick: () => p.onEdit(p.capture.pages[0].id) }, "Edit first"),
        e("button", { onClick: () => p.onRemove(p.capture.pages[0].id) }, "Remove first")),
  }
})
// Each save hands back a fresh url, as the real crop does.
vi.mock("@/components/scan/FixCrop", async () => {
  const { createElement: e } = await import("react")
  return {
    FixCrop: (p: { page: { id: string }; onSave: (crop: unknown, url: string) => void; onDelete: () => void; onRetake: () => void }) =>
      e("div", null, e("p", null, `crop screen: ${p.page.id}`), e("button", { onClick: () => p.onSave({ page: 1, corners: [], rotation: 0 }, `blob:crop-${++h.crops}`) }, "Save crop"), e("button", { onClick: p.onDelete }, "Delete page"), e("button", { onClick: p.onRetake }, "Retake page")),
  }
})
vi.mock("@/components/scan/DropZone", async () => {
  const { createElement: e } = await import("react")
  const file = new File(["%PDF"], "paper.pdf", { type: "application/pdf" })
  const photo = new File(["x"], "page.png", { type: "image/png" })
  return { DropZone: (p: { onFiles: (f: File[]) => void }) => e("div", null, e("p", null, "file route"), e("button", { onClick: () => p.onFiles([file]) }, "Pick a PDF"), e("button", { onClick: () => p.onFiles([photo]) }, "Pick a photo")) }
})
vi.mock("@/components/scan/CheckPaper", async () => {
  const { createElement: e } = await import("react")
  return {
    CheckPaper: (p: { canAddPages: boolean; onAddPages: () => void; onConfirm: () => void; onBack: () => void }) =>
      e("div", null, e("p", null, `check screen, add pages: ${p.canAddPages}`), e("button", { onClick: p.onAddPages }, "Add missing pages"), e("button", { onClick: p.onConfirm }, "Mark without them"), e("button", { onClick: p.onBack }, "Check back")),
  }
})

import { CorrectPaper } from "@/portals/student/screens/CorrectPaper"

let dom: FakeDom
let pointer: PointerDom
beforeAll(() => { dom = installFakeDom() })
afterAll(() => dom.restore())
beforeEach(() => { vi.clearAllMocks(); h.crops = 0; h.shots = 0 })
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

let go: (to: string) => Promise<void> = async () => undefined
function Where() {
  const navigate = useNavigate()
  go = async (to) => { await act(async () => { navigate(to) }) }
  return createElement("i", null, `at ${useLocation().pathname}${useLocation().search}`)
}

async function open(coarse: boolean, url = "/student/correct") {
  pointer = installPointer(dom, coarse)
  vi.stubGlobal("fetch", async () => ({ blob: async () => new Blob(["x"]) }))
  const view = await mount(dom, createElement(MemoryRouter, { initialEntries: [url] }, createElement(Where), createElement(CorrectPaper)))
  const text = (t: string) => view.container.textContent.includes(t)
  const press = async (label: string) => { const b = find(view.container, byText("button", label)); if (!b) throw new Error(`no "${label}" button`); await click(b) }
  const settle = async () => { const { act } = await import("react"); await act(async () => { await new Promise((r) => setTimeout(r, 0)) }) }
  return { view, text, press, settle }
}

describe("a pointer that changes mid-scan", () => {
  it("keeps captured pages on the pages screen when the camera goes, and when it comes back", async () => {
    const s = await open(true)
    expect(s.text("camera screen")).toBe(true)
    await s.press("Capture page")
    await pointer.flip(false)
    expect(s.text("camera screen")).toBe(false)
    expect(s.text("pages screen: 1")).toBe(true)
    await pointer.flip(true)
    expect(s.text("pages screen: 1")).toBe(true)
    await s.view.unmount()
  })

  it("with nothing captured shows the file route, and the camera returns with the pointer", async () => {
    const s = await open(true)
    await pointer.flip(false)
    expect(s.text("file route")).toBe(true)
    expect(s.text("camera screen")).toBe(false)
    await pointer.flip(true)
    expect(s.text("camera screen")).toBe(true)
    await s.view.unmount()
  })

  it("pages left behind by the camera show as ready to send on the file route", async () => {
    const s = await open(true)
    await s.press("Capture page")
    await pointer.flip(false)
    await s.press("Back")
    expect(s.text("file route")).toBe(true)
    expect(s.text("1 page ready to send")).toBe(true)
    await s.view.unmount()
  })

  it("removing a page on the pages screen takes it off the stack", async () => {
    const s = await open(true)
    await s.press("Capture page")
    await pointer.flip(false)
    await s.press("Remove first")
    expect(s.text("pages screen: 0")).toBe(true)
    await s.view.unmount()
  })
})

describe("Scan in the tab bar after Upload a PDF instead", () => {
  it("opens the camera again on a phone that has no pages", async () => {
    const s = await open(true, "/student/correct?source=file")
    expect(s.text("file route")).toBe(true)
    await go("/student/correct")
    await s.settle()
    expect(s.text("camera screen")).toBe(true)
    await s.view.unmount()
  })

  it("leaves a PDF already picked where it is", async () => {
    const s = await open(true, "/student/correct?source=file")
    await s.press("Pick a PDF")
    await s.settle()
    await go("/student/correct")
    await s.settle()
    expect(s.text("camera screen")).toBe(false)
    await s.view.unmount()
  })
})

describe("Add page", () => {
  it("opens the camera on a phone", async () => {
    const s = await open(true)
    await s.press("Capture page")
    await s.press("Done")
    expect(s.text("pages screen: 1")).toBe(true)
    await s.press("Add page")
    expect(s.text("camera screen")).toBe(true)
    await s.view.unmount()
  })
})

describe("the check after sending", () => {
  it("Add missing pages for a PDF goes back to choosing a file, and Back returns to the same paper", async () => {
    const s = await open(false)
    await s.press("Pick a PDF")
    await s.settle()
    expect(s.text("check screen, add pages: false")).toBe(true)
    await s.press("Add missing pages")
    expect(s.text("file route")).toBe(true)
    expect(s.text("check screen")).toBe(false)
    await s.press("Back to my paper")
    expect(s.text("check screen, add pages: false")).toBe(true)
    expect(h.upload).toHaveBeenCalledTimes(1)
    await s.view.unmount()
  })

  it("choosing another file after Add missing pages replaces the kept paper", async () => {
    const s = await open(false)
    await s.press("Pick a PDF")
    await s.settle()
    await s.press("Add missing pages")
    await s.press("Pick a PDF")
    await s.settle()
    expect(h.upload).toHaveBeenCalledTimes(2)
    expect(s.text("Back to my paper")).toBe(false)
    await s.view.unmount()
  })

  it("Mark without them goes to marking, not back", async () => {
    const s = await open(false)
    await s.press("Pick a PDF")
    await s.settle()
    await s.press("Mark without them")
    expect(s.text("at /student/correct/paper-1")).toBe(true)
    await s.view.unmount()
  })

  it("Add missing pages for photos goes back to the pages", async () => {
    const s = await open(false)
    await s.press("Pick a photo")
    await s.settle()
    expect(s.text("pages screen: 1")).toBe(true)
    await s.press("Send")
    await s.settle()
    expect(s.text("check screen, add pages: true")).toBe(true)
    await s.press("Add missing pages")
    expect(s.text("pages screen: 1")).toBe(true)
    await s.view.unmount()
  })
})

describe("Photos still being read when the screen goes away", () => {
  it("frees the page it makes", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await open(false)
    let release = () => {}
    h.photoToPage.mockImplementationOnce(() => new Promise((resolve) => {
      release = () => resolve({ id: "late", url: "blob:late", originalUrl: "blob:late", sourceWidth: 1, sourceHeight: 1, quad: null, issue: null, edge: null, crop: null })
    }))
    await s.press("Pick a photo")
    await s.view.unmount()
    release()
    await s.settle()
    expect(revoke).toHaveBeenCalledWith("blob:late")
  })
})

describe("Previews of pages that leave the stack", () => {
  async function onPages() {
    const s = await open(false)
    await s.press("Pick a photo")
    await s.settle()
    expect(s.text("pages screen: 1")).toBe(true)
    return s
  }

  it("Remove frees the page's previews", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await onPages()
    await s.press("Remove first")
    expect(s.text("pages screen: 0")).toBe(true)
    expect(revoke).toHaveBeenCalledWith("blob:page.png")
    await s.view.unmount()
  })

  it("Delete on the crop screen frees the page's previews", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await onPages()
    await s.press("Edit first")
    expect(s.text("crop screen: page-page.png")).toBe(true)
    await s.press("Delete page")
    expect(s.text("pages screen: 0")).toBe(true)
    expect(revoke).toHaveBeenCalledWith("blob:page.png")
    await s.view.unmount()
  })

  it("a re-crop frees the cut copy it replaces and keeps the photo it is cut from", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await onPages()
    await s.press("Edit first")
    await s.press("Save crop")
    await s.press("Edit first")
    await s.press("Save crop")
    expect(revoke).toHaveBeenCalledWith("blob:crop-1")
    expect(revoke).not.toHaveBeenCalledWith("blob:crop-2")
    expect(revoke).not.toHaveBeenCalledWith("blob:page.png")
    await s.view.unmount()
    expect(revoke).toHaveBeenCalledWith("blob:crop-2")
    expect(revoke).toHaveBeenCalledWith("blob:page.png")
  })

  it("a retake frees the page it replaces", async () => {
    const revoke = vi.spyOn(URL, "revokeObjectURL")
    const s = await open(true)
    await s.press("Capture page")
    await s.press("Done")
    await s.press("Edit first")
    await s.press("Retake page")
    expect(s.text("camera screen")).toBe(true)
    expect(revoke).not.toHaveBeenCalled()
    await s.press("Capture page")
    expect(revoke).toHaveBeenCalledWith("blob:s1")
    expect(revoke).not.toHaveBeenCalledWith("blob:s2")
    await s.view.unmount()
  })
})
