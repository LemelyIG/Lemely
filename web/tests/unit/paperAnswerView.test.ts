import { describe, expect, it } from "vitest"
import { toAnswerView, type PaperAnswer } from "@/portals/teacher/papers/paperAnswerView"

const base: PaperAnswer = {
  key: "qr1",
  reviewItemId: null,
  title: "Omar Saleh · Q8",
  subtitle: "Density and units · 1/4 · 0580/42",
  studentHref: "/teacher/students/s1",
  transcription: "ρ = 54 / 20 = 2.7",
  expected: "2.7 g/cm³",
  topic: "Density and units",
  feedback: "Unit missing",
  awarded: 1,
  maximum: 4,
}

describe("toAnswerView", () => {
  it("builds a read-only view with no scan when there is no review item", () => {
    const v = toAnswerView(base)
    expect(v).toMatchObject({
      key: "qr1",
      title: "Omar Saleh · Q8",
      transcription: "ρ = 54 / 20 = 2.7",
      scheme: { expected: "2.7 g/cm³", topic: "Density and units" },
      notes: { reason: null, feedback: "Unit missing" },
      maximumMarks: 4,
      lemelyMarks: 1,
      confidenceScore: null,
      correction: null,
      hasScan: false,
      status: "resolved",
      canAdjust: false,
      points: [],
      selfReview: [],
    })
    expect(v.cannotAdjustReason).toBe("Marks change in the review queue.")
  })
  it("shows the scan and an open status when the answer is in the queue", () => {
    const v = toAnswerView({ ...base, reviewItemId: "item-1" })
    expect(v.hasScan).toBe(true)
    expect(v.status).toBe("open")
  })
  it("labels a blank answer", () => {
    expect(toAnswerView({ ...base, transcription: null, awarded: null }).transcription).toBe("Left blank")
  })
})
