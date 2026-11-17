import { createElement as h } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { RevealSheet } from "@/portals/student/screens/practice/run/RevealSheet"
import { BlankSheet } from "@/portals/student/screens/practice/run/RunSheets"
import type { PracticeRun } from "@/lib/practiceRunTypes"
import { initialRunState, limitRevealView, type RevealView } from "@/portals/student/screens/practice/run/practiceRunModel"

const base: RevealView = {
  kind: "ok", title: "Spot on", sub: null, badge: null, marks: "+1 mark", comboLine: null, mood: null,
  points: [], answerLine: null, reviewLine: null, showChallenge: false,
}
const noop = () => {}
const html = (view: RevealView, isLast = false) =>
  renderToStaticMarkup(h(RevealSheet, { view, isLast, onNext: noop, onRetry: noop, onChallenge: noop }))

describe("RevealSheet markup", () => {
  it("ok with combo shows the count and Next question", () => {
    const out = html({ ...base, comboLine: "3 in a row", mood: "happy" })
    expect(out).toContain('role="status"')
    expect(out).toContain("Combo ×3")
    expect(out).toContain("Next question")
  })
  it("last question reads See my result", () => {
    expect(html(base, true)).toContain("See my result")
  })
  it("part marks lists the missed point note and the challenge link", () => {
    const out = html({
      ...base, kind: "part", title: "So close", badge: "2/3", showChallenge: true,
      points: [{ text: "Round it", verdict: "withheld", note: "Give 9.22" }],
    })
    expect(out).toContain("Give 9.22")
    expect(out).toContain("Think this is wrong?")
  })
  it("failed offers Try again and Check it later", () => {
    const out = html({ ...base, kind: "failed", title: "Couldn't check this one", marks: null })
    expect(out).toContain("Try again")
    expect(out).toContain("Check it later")
  })
  it("limited says Try this one later and has a way on", () => {
    const out = html(limitRevealView())
    expect(out).toContain("Try this one later")
    expect(out).toContain("Next question")
  })
  it("waiting has no buttons", () => {
    expect(html({ ...base, kind: "wait", title: "Checking your working…", marks: null })).not.toContain("<button")
  })
})

describe("BlankSheet", () => {
  const run = { questions: [] } as unknown as PracticeRun
  it("renders nothing with no blanks", () => {
    expect(renderToStaticMarkup(h(BlankSheet, { open: true, run, state: initialRunState(run, null), onGoTo: noop, onFinish: noop, onClose: noop, submitting: false }))).toBe("")
  })
})
