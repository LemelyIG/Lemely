import { describe, expect, it } from "vitest"
import {
  canFinishCapture,
  canSendPages,
  captureHint,
  captureReducer,
  countLabel,
  firstProblem,
  initialCapture,
  pageCrops,
  pageLabel,
  type CapturedPage,
} from "@/lib/scan/captureModel"

const page = (id: string, over: Partial<CapturedPage> = {}): CapturedPage => ({
  id, url: `blob:${id}`, originalUrl: `blob:o${id}`, sourceWidth: 100, sourceHeight: 140, quad: null,
  issue: null, edge: null, crop: null, ...over,
})
const add = (s: typeof initialCapture, p: CapturedPage) => captureReducer(s, { type: "captured", page: p })

describe("captureReducer", () => {
  it("appends pages and bumps the flash", () => {
    const s = add(add(initialCapture, page("a")), page("b"))
    expect(s.pages.map((p) => p.id)).toEqual(["a", "b"])
    expect(s.flash).toBe(2)
  })

  it("a blurry page blocks Done and the next capture replaces it in place", () => {
    let s = add(initialCapture, page("a"))
    s = add(s, page("b", { issue: "blurry" }))
    expect(s.retakeId).toBe("b")
    expect(canFinishCapture(s)).toBe(false)
    expect(captureHint(s, { quadFound: true, stable: false, justCaptured: false, auto: true })).toEqual({ text: "Page 2 blurry · retaking", tone: "error" })
    s = add(s, page("c"))
    expect(s.pages.map((p) => p.id)).toEqual(["a", "c"])
    expect(s.retakeId).toBeNull()
    expect(canFinishCapture(s)).toBe(true)
  })

  it("a cut-off page passes capture but blocks sending until the crop is saved", () => {
    let s = add(initialCapture, page("a", { issue: "cut_off", edge: "bottom" }))
    expect(canFinishCapture(s)).toBe(true)
    expect(canSendPages(s)).toBe(false)
    expect(firstProblem(s)).toEqual({ pageId: "a", pageNo: 1, message: "Page 1 is cut off at the bottom.", action: "fix_crop" })
    expect(pageLabel(0, s.pages[0])).toBe("1 · cut off")
    const crop = { page: 1, corners: [[0, 0], [1, 0], [1, 1], [0, 1]] as [number, number][], rotation: 0 as const }
    s = captureReducer(s, { type: "crop_saved", id: "a", crop, url: "blob:new" })
    expect(s.pages[0]).toMatchObject({ issue: null, edge: null, url: "blob:new", crop })
    expect(canSendPages(s)).toBe(true)
    expect(pageCrops(s)).toEqual([crop])
  })

  it("retake marks a page for replacement; remove clears it", () => {
    let s = add(add(initialCapture, page("a")), page("b"))
    s = captureReducer(s, { type: "retake", id: "a" })
    s = add(s, page("z"))
    expect(s.pages.map((p) => p.id)).toEqual(["z", "b"])
    s = captureReducer(s, { type: "retake", id: "b" })
    s = captureReducer(s, { type: "remove", id: "b" })
    expect(s.retakeId).toBeNull()
    expect(captureReducer(s, { type: "reset" })).toEqual(initialCapture)
  })

  it("hints and labels", () => {
    const s = add(initialCapture, page("a"))
    expect(captureHint(s, { quadFound: true, stable: false, justCaptured: true, auto: true })).toEqual({ text: "Captured", tone: "info" })
    expect(captureHint(s, { quadFound: true, stable: false, justCaptured: false, auto: true })).toEqual({ text: "Hold still", tone: "busy" })
    expect(captureHint(s, { quadFound: true, stable: false, justCaptured: false, auto: false })).toBeNull()
    expect(captureHint(s, { quadFound: false, stable: false, justCaptured: false, auto: true })).toBeNull()
    expect(countLabel(1)).toBe("1 page")
    expect(countLabel(7)).toBe("7 pages")
    expect(pageLabel(8, page("x", { issue: "blurry" }))).toBe("9 · blurry")
  })
})
