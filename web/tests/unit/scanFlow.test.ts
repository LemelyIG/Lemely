import { describe, expect, it } from "vitest"
import { flowReducer, initialFlow, replacedCopy } from "@/lib/scan/flowMachine"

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

  it("check: back goes to pages with the paper kept when they exist, else to the entry", () => {
    const viaPages = flowReducer(flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "send" }), { type: "sent", paperId: "x" })
    expect(flowReducer(viaPages, { type: "back" })).toMatchObject({ step: "pages", paperId: "x" })
    const viaPdf = flowReducer(flowReducer(initialFlow("upload"), { type: "pdf_chosen", file }), { type: "sent", paperId: "y" })
    const back = flowReducer(viaPdf, { type: "back" })
    expect(back.step).toBe("upload")
    expect(back.paperId).toBeUndefined()
  })

  it("keep your place: pages with nothing changed go straight back to the same check", () => {
    const check = flowReducer(flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "send" }), { type: "sent", paperId: "x" })
    const pages = flowReducer(check, { type: "back" })
    expect(flowReducer(pages, { type: "recheck" })).toMatchObject({ step: "check", paperId: "x" })
    // Nothing to go back to without a paper, or from any other screen.
    expect(flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "recheck" }).step).toBe("pages")
    expect(flowReducer(check, { type: "recheck" })).toBe(check)
  })

  it("keep your place: adding a page is remembered, and a re-send that fails returns to the pages, not the old check", () => {
    let s = flowReducer(flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "send" }), { type: "sent", paperId: "old" })
    s = flowReducer(s, { type: "back" })
    expect(s.added).toBeUndefined()
    s = flowReducer(flowReducer(s, { type: "append" }), { type: "add_page" })
    expect(s).toMatchObject({ step: "camera", added: true })
    s = flowReducer(s, { type: "capture_done" })
    expect(s).toMatchObject({ step: "pages", added: true, paperId: undefined, replaces: "old" })
    s = flowReducer(s, { type: "send" })
    expect(s.replaces).toBe("old")
    expect(flowReducer(s, { type: "sent", paperId: "new" })).toMatchObject({ step: "check", paperId: "new", added: true, replaces: undefined })
    const failed = flowReducer(s, { type: "send_failed", message: "boom" })
    expect(failed).toMatchObject({ step: "send_failed", error: "boom", paperId: undefined })
    expect(flowReducer(failed, { type: "back" }).step).toBe("pages")
  })

  it("the copy a send replaces is known from the first change to the pages until the new copy is saved", () => {
    const sent = flowReducer(flowReducer(flowReducer(initialFlow("camera"), { type: "capture_done" }), { type: "send" }), { type: "sent", paperId: "p1" })
    // A first send replaces nothing; a re-send from the pages (reordered, nothing added) replaces the one it came from.
    expect(replacedCopy(flowReducer(initialFlow("camera"), { type: "capture_done" }))).toBeUndefined()
    const pages = flowReducer(sent, { type: "back" })
    expect(replacedCopy(pages)).toBe("p1")
    // It survives pages added since, a failed send and a retry. Once the new copy is saved, that copy is the one a further change replaces.
    const added = flowReducer(pages, { type: "photos_chosen" })
    expect(replacedCopy(added)).toBe("p1")
    const failed = flowReducer(flowReducer(added, { type: "send" }), { type: "send_failed", message: "boom" })
    expect(replacedCopy(failed)).toBe("p1")
    const retry = flowReducer(flowReducer(failed, { type: "back" }), { type: "send" })
    expect(replacedCopy(retry)).toBe("p1")
    const saved = flowReducer(retry, { type: "sent", paperId: "p2" })
    expect(saved.replaces).toBeUndefined()
    expect(replacedCopy(saved)).toBe("p2")
    // A scan that is one PDF has no pages to change: nothing to replace.
    const pdf = flowReducer(flowReducer(initialFlow("upload"), { type: "pdf_chosen", file: new File(["x"], "a.pdf") }), { type: "sent", paperId: "f1" })
    expect(replacedCopy(pdf)).toBeUndefined()
  })

  it("ignores events that do not apply", () => {
    const s = initialFlow("upload")
    expect(flowReducer(s, { type: "sent", paperId: "x" })).toBe(s)
  })
})
