import { describe, expect, it } from "vitest"
import { flowReducer, initialFlow } from "@/lib/scan/flowMachine"

describe("flowReducer", () => {
  const file = new File(["%PDF"], "maths.pdf", { type: "application/pdf" })

  it("phone: camera → pages → crop → pages → sending → check", () => {
    let s = initialFlow("camera")
    expect(s.step).toBe("camera")
    s = flowReducer(s, { type: "capture_done" })
    expect(s.step).toBe("pages")
    s = flowReducer(s, { type: "edit_crop", pageId: "p1" })
    expect(s).toMatchObject({ step: "crop", pageId: "p1" })
    s = flowReducer(s, { type: "crop_closed" })
    expect(s.step).toBe("pages")
    s = flowReducer(s, { type: "send" })
    expect(s.step).toBe("sending")
    s = flowReducer(s, { type: "sent", paperId: "abc" })
    expect(s).toMatchObject({ step: "check", paperId: "abc" })
  })

  it("add page returns to the camera, back from pages too", () => {
    const pages = flowReducer(initialFlow("camera"), { type: "capture_done" })
    expect(flowReducer(pages, { type: "add_page" }).step).toBe("camera")
    expect(flowReducer(pages, { type: "back" }).step).toBe("camera")
  })

  it("desktop: upload → pdf chosen → sending; photos go to pages", () => {
    const s = initialFlow("upload")
    expect(flowReducer(s, { type: "pdf_chosen", file })).toMatchObject({ step: "sending", file })
    expect(flowReducer(s, { type: "photos_chosen" }).step).toBe("pages")
  })

  it("shared file waits on Check pages / Cancel", () => {
    const s = flowReducer(initialFlow("camera"), { type: "shared", file })
    expect(s).toMatchObject({ step: "shared", file })
    expect(flowReducer(s, { type: "send" }).step).toBe("sending")
    expect(flowReducer(s, { type: "back" }).step).toBe("camera")
  })

  it("failures: offline saves, other errors show send_failed and keep the source", () => {
    const sending = flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "send" })
    expect(flowReducer(sending, { type: "queued_offline", savedAt: 5 })).toMatchObject({ step: "saved_offline", savedAt: 5 })
    const failed = flowReducer(sending, { type: "send_failed", message: "413" })
    expect(failed).toMatchObject({ step: "send_failed", error: "413", returnTo: "pages" })
    expect(flowReducer(failed, { type: "back" }).step).toBe("pages")
    expect(flowReducer(failed, { type: "send" }).step).toBe("sending")
  })

  it("check: back goes to pages when they exist, else the entry", () => {
    const viaPages = flowReducer(flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "send" }), { type: "sent", paperId: "x" })
    expect(flowReducer(viaPages, { type: "back" }).step).toBe("pages")
    const viaPdf = flowReducer(flowReducer(initialFlow("upload"), { type: "pdf_chosen", file }), { type: "sent", paperId: "y" })
    expect(flowReducer(viaPdf, { type: "back" }).step).toBe("upload")
  })

  it("check: re-sending with a scheme replaces the paper id, and a failure goes back to check", () => {
    let s = flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "send" })
    s = flowReducer(s, { type: "sent", paperId: "old" })
    expect(s).toMatchObject({ step: "check", paperId: "old" })
    s = flowReducer(s, { type: "send" })
    expect(s.step).toBe("sending")
    const ok = flowReducer(s, { type: "sent", paperId: "new" })
    expect(ok).toMatchObject({ step: "check", paperId: "new" })
    const failed = flowReducer(s, { type: "send_failed", message: "boom" })
    expect(failed).toMatchObject({ step: "send_failed", error: "boom", paperId: "old" })
    expect(flowReducer(failed, { type: "back" })).toMatchObject({ step: "check", paperId: "old" })
  })

  it("ignores events that do not apply", () => {
    const s = initialFlow("upload")
    expect(flowReducer(s, { type: "sent", paperId: "x" })).toBe(s)
  })
})
