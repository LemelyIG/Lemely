import { describe, expect, it } from "vitest"
import { blockFileNavigation } from "@/lib/scan/fileDrop"
import { flowReducer, initialFlow, type FlowState } from "@/lib/scan/flowMachine"
import { addPageTarget, missingPagesTarget, problemAction, visibleStep } from "@/lib/scan/stepRules"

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

  it("choose_file leaves the check, forgets the old file and lands on the file route", () => {
    const next = flowReducer(onPhone, { type: "choose_file" })
    expect(next.step).toBe("upload")
    expect(next.file).toBeUndefined()
    expect(next.paperId).toBeUndefined()
    expect(next.hasPages).toBe(false)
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
