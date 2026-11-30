import { describe, expect, it } from "vitest"
import { blockFileNavigation } from "@/lib/scan/fileDrop"
import { flowReducer, initialFlow, type FlowState } from "@/lib/scan/flowMachine"
import { addPageTarget, cameraLostEvent, missingPagesTarget, problemAction, teacherStep, visibleStep } from "@/lib/scan/stepRules"

describe("addPageTarget", () => {
  it("opens the camera where there is one and a file picker where there is not", () => {
    expect(addPageTarget(true)).toBe("camera")
    expect(addPageTarget(false)).toBe("picker")
  })
})

describe("visibleStep", () => {
  it("never draws the camera on a device without one", () => {
    expect(visibleStep("camera", false, 0)).toBe("upload")
  })
  it("keeps captured pages in view when the camera goes away mid-scan", () => {
    expect(visibleStep("camera", false, 6)).toBe("pages")
  })
  it("leaves every other step, and the camera on a camera device, alone", () => {
    expect(visibleStep("camera", true, 6)).toBe("camera")
    expect(visibleStep("pages", false, 6)).toBe("pages")
    expect(visibleStep("upload", true, 0)).toBe("upload")
    expect(visibleStep("check", false, 0)).toBe("check")
  })
})

describe("teacherStep", () => {
  it("never draws the camera on a device without one: pages when some are captured, else the start", () => {
    expect(teacherStep("camera", false, 0)).toBe("start")
    expect(teacherStep("camera", false, 3)).toBe("pages")
  })
  it("leaves every other step, and the camera on a camera device, alone", () => {
    expect(teacherStep("camera", true, 0)).toBe("camera")
    expect(teacherStep("camera", true, 3)).toBe("camera")
    expect(teacherStep("pages", false, 3)).toBe("pages")
    expect(teacherStep("crop", false, 3)).toBe("crop")
    expect(teacherStep("start", false, 0)).toBe("start")
    expect(teacherStep("start", true, 0)).toBe("start")
  })
})

describe("cameraLostEvent", () => {
  it("tells the flow only when pages must be kept: nothing to move with zero pages, and a camera is not lost", () => {
    expect(cameraLostEvent(false, 4)).toEqual({ type: "camera_lost", pages: 4 })
    expect(cameraLostEvent(false, 0)).toBeNull()
    expect(cameraLostEvent(true, 4)).toBeNull()
    expect(cameraLostEvent(true, 0)).toBeNull()
  })
})

describe("missingPagesTarget", () => {
  it("a PDF goes back to choosing a file, photos go back to the pages", () => {
    expect(missingPagesTarget(true)).toBe("choose_file")
    expect(missingPagesTarget(false)).toBe("pages")
  })
})

describe("problemAction", () => {
  const blurry = { pageId: "a", pageNo: 1, message: "x", action: "retake" as const }
  const cut = { pageId: "a", pageNo: 1, message: "x", action: "fix_crop" as const }
  it("a blurry page is retaken with a camera and removed without one", () => {
    expect(problemAction(blurry, true)).toEqual({ label: "Retake", kind: "edit" })
    expect(problemAction(blurry, false)).toEqual({ label: "Remove page", kind: "remove" })
  })
  it("a cut-off page is fixed with its crop on any device", () => {
    expect(problemAction(cut, true)).toEqual({ label: "Fix crop", kind: "edit" })
    expect(problemAction(cut, false)).toEqual({ label: "Fix crop", kind: "edit" })
  })
})

describe("flow events for these rules", () => {
  const pdf = new File(["x"], "paper.pdf", { type: "application/pdf" })
  const onPhone: FlowState = { ...initialFlow("camera"), step: "check", paperId: "p1", file: pdf }

  it("choose_file lands on the file route but keeps the paper until another file is chosen", () => {
    const next = flowReducer(onPhone, { type: "choose_file" })
    expect(next.step).toBe("upload")
    expect(next.file).toBe(pdf)
    expect(next.paperId).toBe("p1")
  })
  it("back from the file route returns to the check while the paper is kept", () => {
    const upload = flowReducer(onPhone, { type: "choose_file" })
    const back = flowReducer(upload, { type: "back" })
    expect(back.step).toBe("check")
    expect(back.paperId).toBe("p1")
    expect(flowReducer(initialFlow("upload"), { type: "back" }).step).toBe("upload")
  })
  it("choosing another file lets go of the kept paper", () => {
    const upload = flowReducer(onPhone, { type: "choose_file" })
    const other = new File(["y"], "b.pdf", { type: "application/pdf" })
    const next = flowReducer(upload, { type: "pdf_chosen", file: other })
    expect(next.paperId).toBeUndefined()
    expect(next.file).toBe(other)
    expect(flowReducer(upload, { type: "photos_chosen" }).paperId).toBeUndefined()
  })
  it("camera_lost with captured pages lands on the pages and makes upload the entry", () => {
    const next = flowReducer(initialFlow("camera"), { type: "camera_lost", pages: 6 })
    expect(next.step).toBe("pages")
    expect(next.hasPages).toBe(true)
    expect(next.entry).toBe("upload")
  })
  it("camera_lost with nothing captured lands on the file route", () => {
    expect(flowReducer(initialFlow("camera"), { type: "camera_lost", pages: 0 }).step).toBe("upload")
  })
  it("camera_lost elsewhere only changes the entry", () => {
    const next = flowReducer({ ...initialFlow("camera"), step: "check" }, { type: "camera_lost", pages: 2 })
    expect(next.step).toBe("check")
    expect(next.entry).toBe("upload")
  })
})

describe("camera_back", () => {
  it("returns an untouched file route to the camera, and never moves a started paper", () => {
    const lost = flowReducer(initialFlow("upload"), { type: "camera_back" })
    expect(lost.step).toBe("camera")
    expect(lost.entry).toBe("camera")
    const pdfFlow: FlowState = { ...initialFlow("upload"), file: new File(["x"], "a.pdf") }
    expect(flowReducer(pdfFlow, { type: "camera_back" })).toBe(pdfFlow)
    const checking: FlowState = { ...initialFlow("upload"), step: "check", paperId: "p" }
    expect(flowReducer(checking, { type: "camera_back" })).toBe(checking)
  })
})

describe("blockFileNavigation", () => {
  it("cancels a dragged-in file and leaves other drags alone, until it is removed", () => {
    const listeners = new Map<string, (e: unknown) => void>()
    const removed: string[] = []
    const fake = { addEventListener: (t: string, f: (e: unknown) => void) => listeners.set(t, f), removeEventListener: (t: string) => removed.push(t) }
    const real = globalThis.window
    globalThis.window = fake as unknown as typeof window
    try {
      const stop = blockFileNavigation()
      const event = (types: string[]) => { let prevented = false; return { dataTransfer: { types }, preventDefault: () => { prevented = true }, get prevented() { return prevented } } }
      const file = event(["Files"])
      listeners.get("drop")?.(file)
      expect(file.prevented).toBe(true)
      const text = event(["text/plain"])
      listeners.get("dragover")?.(text)
      expect(text.prevented).toBe(false)
      stop()
      expect(removed.sort()).toEqual(["dragover", "drop"])
    } finally {
      globalThis.window = real
    }
  })
})
