import { describe, expect, it } from "vitest"
import {
  cardTitle,
  filterLedger,
  funnelCounts,
  openPath,
  nextStep,
  personLine,
  primaryAction,
  stageIndex,
  trackText,
  stepStates,
  paperCode,
  sortLedger,
  waitingBatches,
  type LedgerPaper,
} from "../../src/portals/teacher/papers/markPapersViewModel"

function paper(over: Partial<LedgerPaper> & { id: string }): LedgerPaper {
  return {
    name: `Paper ${over.id}`,
    kind: "graded",
    status: "",
    awardedMarks: 60,
    maxMarks: 80,
    confidence: 0.9,
    needsReview: false,
    pageCount: null,
    error: null,
    canDelete: true,
    lifecycle: "released",
    openReviewCount: 0,
    openReviewQuestionCount: 0,
    batchId: "b1",
    reviewItemId: null,
    link: null,
    stage: null,
    progress: null,
    uploadedAt: "2026-12-01T10:00:00Z",
    attemptId: null,
    ...over,
  }
}

const mixed = [
  paper({ id: "rel", lifecycle: "released" }),
  paper({ id: "wait", lifecycle: "waiting" }),
  paper({ id: "rev", lifecycle: "review", openReviewCount: 3, openReviewQuestionCount: 2 }),
  paper({ id: "fail", lifecycle: "failed", kind: "failed" }),
  paper({ id: "proc", lifecycle: "processing", kind: "processing" }),
]

describe("ledger order and filters", () => {
  it("lists in lifecycle order, keeping server order within a step", () => {
    expect(sortLedger(mixed).map((p) => p.id)).toEqual(["proc", "fail", "rev", "wait", "rel"])
  })
  it("counts a failed run with marking and a finished review as waiting", () => {
    expect(funnelCounts(mixed)).toEqual({ processing: 2, review: 1, waiting: 1, released: 1 })
  })
  it("filters by funnel step", () => {
    expect(filterLedger(sortLedger(mixed), "processing").map((p) => p.id)).toEqual(["proc", "fail"])
    expect(filterLedger(mixed, "all")).toHaveLength(5)
  })
})

describe("release and actions", () => {
  it("groups waiting papers by batch", () => {
    const p = [paper({ id: "a", lifecycle: "waiting", batchId: "b1" }), paper({ id: "b", lifecycle: "waiting", batchId: "b1" }), paper({ id: "c", lifecycle: "waiting", batchId: "b2" }), paper({ id: "d", lifecycle: "review", batchId: "b3" })]
    expect(waitingBatches(p)).toEqual([{ batchId: "b1", count: 2 }, { batchId: "b2", count: 1 }])
  })
  it("gives one primary action per step", () => {
    expect(primaryAction(paper({ id: "a", lifecycle: "review", openReviewCount: 3, openReviewQuestionCount: 2 }))?.label).toBe("Review 2")
    expect(primaryAction(paper({ id: "a", lifecycle: "waiting", link: { state: "weak", studentId: null, studentName: null } }))?.kind).toBe("release")
    expect(primaryAction(paper({ id: "a", lifecycle: "waiting", batchId: null }))).toBeNull()
    expect(primaryAction(paper({ id: "a", lifecycle: "released", link: { state: "declined", studentId: null, studentName: null } }))).toBeNull()
    expect(primaryAction(paper({ id: "a", lifecycle: "failed" }))?.kind).toBe("retry")
    expect(primaryAction(paper({ id: "a", lifecycle: "processing" }))).toBeNull()
  })
  it("shows a retry and no student link until the linked paper has a copy", () => {
    const linked = paper({ id: "a", link: { state: "confirmed", studentId: "s1", studentName: "Amira" } })
    expect(primaryAction(linked)).toEqual({ kind: "release", label: "Try again" })
    expect(openPath(linked)).toBeNull()
    expect(nextStep(linked)).toBe("Not shown to the student yet")
    const delivered = { ...linked, attemptId: "t1" }
    expect(primaryAction(delivered)?.kind).toBe("open")
    expect(nextStep(delivered)).toContain("can see the marks")
  })
  it("opens a released paper on the student's result and a review paper on the queue", () => {
    expect(openPath(paper({ id: "a", attemptId: "t1", link: { state: "confirmed", studentId: "s1", studentName: "Amira" } }))).toBe("/teacher/students/s1/papers/t1")
    expect(openPath(paper({ id: "a", lifecycle: "review" }))).toBe("/teacher/review")
    expect(openPath(paper({ id: "a", lifecycle: "review", reviewItemId: "r9" }))).toBe("/teacher/review/r9")
    expect(openPath(paper({ id: "a", lifecycle: "waiting" }))).toBeNull()
    expect(openPath(paper({ id: "a", attemptId: null }))).toBeNull()
  })
})

describe("student line", () => {
  it("titles with the student's name once linked, otherwise the paper's own label", () => {
    const linked = paper({ id: "a", link: { state: "auto", studentId: "s1", studentName: "Amira Hassan" } })
    expect(cardTitle(linked)).toBe("Amira Hassan")
    expect(cardTitle(paper({ id: "b", link: { state: "weak", studentId: null, studentName: "Maybe" } }))).toBe("Paper b")
  })
  it("reads, names or asks", () => {
    expect(personLine(paper({ id: "a", link: { state: "reading", studentId: null, studentName: null } })).kind).toBe("reading")
    expect(personLine(paper({ id: "a", link: null })).kind).toBe("link")
  })
  it("says how far marking has got", () => {
    const p = (over: Partial<LedgerPaper>) => paper({ id: "a", lifecycle: "processing", ...over })
    expect(trackText(p({ progress: { done: 4, total: 31 } }))).toBe("Marking answer 4 of 31")
    expect(trackText(p({ stage: "Reading the pages…" }))).toBe("Reading the pages…")
    expect(stageIndex(p({ stage: "extract", progress: { done: 4, total: 31 } }))).toBe(0)
    expect(stepStates(p({ progress: { done: 4, total: 31 } }))).toEqual(["done", "done", "active", "idle"])
    expect(stageIndex(paper({ id: "a", lifecycle: "waiting" }))).toBe(4)
    expect(trackText(p({ lifecycle: "failed", stage: "reading" }))).toBe("Stopped at reading")
  })
  it("never shows an internal id as the title", () => {
    expect(cardTitle(paper({ id: "p-proc", name: "Physics 0625/41 · p-proc" }))).toBe("Physics 0625/41")
    expect(paperCode(paper({ id: "x", name: "Physics 0625/41 · p-proc" }))).toBe("0625/41")
  })
})
