import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { stripComments } from "./support/jsxSource"

const ROOT = join(import.meta.dirname, "..", "..")
const read = (p: string) => stripComments(readFileSync(join(ROOT, p), "utf8"))

// Marking is gated on the Check screen (CorrectPaper) and started, caught and settled on the
// marking screen (MarkingPaper); the two files share one gate per concern below.
const SCREENS = [
  { file: "src/portals/student/screens/CorrectPaper.tsx", action: "mark_paper", captures: false },
  { file: "src/portals/student/screens/MarkingPaper.tsx", action: "mark_paper", captures: true },
  { file: "src/portals/student/components/SelfReviewPanel.tsx", action: "self_review", captures: true },
  { file: "src/portals/student/screens/studyplan/StudyPlanScreen.tsx", action: "study_plan", captures: true },
] as const

describe.each(SCREENS)("$file", ({ file, action, captures }) => {
  const source = read(file)

  it("opens a metered gate for its action", () => {
    expect(source).toContain("useMeteredGate(")
    expect(source).toContain(`action: "${action}"`)
  })

  it("renders the estimate with the student audience", () => {
    expect(source).toMatch(/<EstimateRange[\s\S]*?audience="student"/)
  })

  it.runIf(captures)("captures a 402 into the gate", () => {
    expect(source).toContain(".captureError(")
  })

  it.runIf(captures)("refreshes the meter after the action", () => {
    expect(source).toContain("invalidateUsage(")
  })
})

describe("start controls are disabled while blocked", () => {
  it("the Check screen is told the gate's block and the estimate, and says the subject is not known yet", () => {
    const source = read("src/portals/student/screens/CorrectPaper.tsx")
    expect(source).toContain("blocked={markGate.block !== null}")
    expect(source).toContain("estimate={<EstimateRange")
    expect(source).toContain("subjectUnknown")
    expect(source).toContain("detectError={detectPaper.error}")
  })

  it("CheckPaper refuses its start button while blocked, and keeps Choose paper open", () => {
    const source = read("src/components/scan/CheckPaper.tsx")
    expect(source).toContain("blocked")
    expect(source).toContain(": estimate}")
  })

  it("the marking screen shows a 402 from the start and offers the retry", () => {
    const source = read("src/portals/student/screens/MarkingPaper.tsx")
    expect(source).toContain('markGate.blockSource === "start"')
    expect(source).toContain("subjectUnknown")
  })

  it("SelfReviewPanel passes the block into PendingForm without a fragment in the not_started branch", () => {
    const source = read("src/portals/student/components/SelfReviewPanel.tsx")
    expect(source).toContain("blocked={reviewGate.block !== null}")
    expect(source).toContain("disabled={!complete || submitting || blocked}")
  })

  const screen = () => read("src/portals/student/screens/studyplan/StudyPlanScreen.tsx")
  const states = () => read("src/portals/student/screens/studyplan/PlanStates.tsx")

  it("StudyPlanScreen refuses every rebuild path while blocked and hides the generic error for a 402", () => {
    const source = screen()
    // runRebuild covers the first-run, per-subject and confirmed rebuilds; planNextWeek and askRebuild are their own entries.
    expect(source).toMatch(/const runRebuild = [\s\S]*?if \(planGate\.block\) return/)
    expect(source).toMatch(/const planNextWeek = [\s\S]*?if \(planGate\.block\) return/)
    expect(source).toMatch(/const askRebuild = [\s\S]*?if \(planGate\.block\) return/)
    expect(source).toContain("void planGate.captureError(err)")
    expect(source).toContain("!parseUsageBlock(rebuild.error)")
  })

  it("StudyPlanScreen renders the estimate and tells every rebuild control it is blocked", () => {
    const source = screen()
    expect(source).toContain("{estimate}")
    for (const control of ["<FirstRun", "<NothingScheduled", "<WeekDone", "<PlanList", "<BasedOn"]) {
      const at = source.indexOf(control)
      expect(at, control).toBeGreaterThan(0)
      expect(source.slice(at, at + 700), control).toContain("blocked={blocked}")
    }
  })

  it("the rebuild controls are aria-disabled with the reason, not removed", () => {
    for (const source of [states(), read("src/portals/student/screens/studyplan/BasedOn.tsx")]) {
      expect(source).toContain("aria-disabled={blocked || undefined}")
      expect(source).toContain("aria-describedby={blocked ? GATE_REASON_ID : undefined}")
    }
  })
})
