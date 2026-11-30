import { readFileSync } from "node:fs"
import { describe, expect, it } from "vitest"
import { paperAnswerSubtitle, toAnswerView, type PaperAnswer } from "@/portals/teacher/papers/paperAnswerView"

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

describe("mark fractions in right-to-left text", () => {
  it("writes a marked answer as topic, mark over maximum, code", () => {
    expect(paperAnswerSubtitle("Density and units", 1, 4, "0580/42")).toBe("Density and units · 1/4 · 0580/42")
    expect(paperAnswerSubtitle(null, 0, 1, "0580/42")).toBe("Question · 0/1 · 0580/42")
  })

  it("never writes a blank as a fraction, because 3/– reorders to –/3 when the line is right-to-left", () => {
    expect(paperAnswerSubtitle("Density", null, 4, "0580/42")).toBe("Density · Blank · 4 marks · 0580/42")
    expect(paperAnswerSubtitle("Density", null, 1, "0580/42")).toBe("Density · Blank · 1 mark · 0580/42")
    expect(paperAnswerSubtitle("Density", null, 4, "0580/42")).not.toMatch(/\/–|–\//)
  })

  /* The rows hold a bare number and a <small>/max</small>; a dash for a blank
     answer makes that run reorder under dir="rtl" unless it is isolated. */
  it.each([
    ["StudentPaper.tsx", "q"],
    ["QuestionAnswers.tsx", "x"],
  ])("isolates the score fraction in %s", (file, row) => {
    const source = readFileSync(new URL(`../../src/portals/teacher/papers/${file}`, import.meta.url), "utf8")
    expect(source).toMatch(new RegExp(`<bdi dir="ltr">\\s*\\{${row}\\.awarded \\?\\? "–"\\}\\s*<small[^>]*>/\\{${row}\\.maximum\\}</small>\\s*</bdi>`))
  })
})
