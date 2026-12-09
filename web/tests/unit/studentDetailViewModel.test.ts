// web/tests/unit/studentDetailViewModel.test.ts
import { describe, expect, it } from "vitest"
import type { StudentDetail } from "@/lib/teacherTypes"
import {
  SESSION_SHORT,
  activeSubjectCode,
  engagement,
  headerSub,
  paperRows,
  riskModel,
  studentDetailState,
  subjectRows,
  trendDomain,
  trendFor,
  weakTopics,
} from "@/portals/teacher/papers/studentDetailViewModel"

const base = (over: Partial<StudentDetail> = {}): StudentDetail => ({
  studentId: "s1",
  displayName: "Omar Saleh",
  subjects: [
    { subjectCode: "0580", subjectName: "Mathematics", predictedGrade: "B", latestPercentage: 63, paperCount: 3, previousGrade: "C", gradeLinePercent: 60 },
    { subjectCode: "0625", subjectName: "Physics", predictedGrade: "C", latestPercentage: 50, paperCount: 1, previousGrade: null, gradeLinePercent: null },
  ],
  attempts: [
    { paperId: "0580/42", attemptId: "a3", subjectCode: "0580", paperNumber: 4, paperVariant: 2, awardedMarks: 50, maximumMarks: 80, percentage: 63, grade: "B", recordedAt: "2025-05-20T00:00:00Z", sessionMonth: "May/June", sessionYear: 2025, openReviews: 2 },
    { paperId: "0625/42", attemptId: "p1", subjectCode: "0625", paperNumber: 4, paperVariant: 2, awardedMarks: 40, maximumMarks: 80, percentage: 50, grade: "C", recordedAt: "2025-03-01T00:00:00Z", sessionMonth: "Feb/Mar", sessionYear: 2025, openReviews: 0 },
  ],
  weaknesses: [
    { topic: "Vectors", lostMarks: 4, maximumMarks: 10, accuracy: 0.6, questionIds: ["11"] },
    { topic: "Algebra", lostMarks: 14, maximumMarks: 24, accuracy: 0.41, questionIds: ["2", "4", "7", "9"] },
  ],
  trend: [
    { recordedAt: "2024-10-01T00:00:00Z", percentage: 48, subjectCode: "0580" },
    { recordedAt: "2025-03-01T00:00:00Z", percentage: 50, subjectCode: "0625" },
    { recordedAt: "2025-05-20T00:00:00Z", percentage: 63, subjectCode: "0580" },
  ],
  isAtRisk: true,
  atRiskFlags: [
    { reason: "declining", summary: "Score dropped 8% over the last 2 papers.", evidence: {}, acknowledged: null },
    { reason: "inactive", summary: "No practice for 4 days.", evidence: {}, acknowledged: { acknowledgedAt: "x", acknowledgedBy: "t", note: null } as never },
  ],
  engagement: { totalPapers: 12, lastActiveAt: "2025-05-20T00:00:00Z", daysSinceLastSubmission: 4 },
  ...over,
})

describe("studentDetailState", () => {
  it("is empty with no papers, sparse with one, normal after", () => {
    expect(studentDetailState(base({ attempts: [] }))).toBe("empty")
    expect(studentDetailState(base({ attempts: base().attempts.slice(0, 1) }))).toBe("sparse")
    expect(studentDetailState(base())).toBe("normal")
  })
})

describe("header and subjects", () => {
  it("lists subject names then activity", () => {
    expect(headerSub(base(), "active 2 h ago")).toBe("Mathematics, Physics · active 2 h ago")
  })
  // The vocabularies `/api/reference` serves: the ladder is read from them, never declared in the view model.
  const served = [
    { subjectCode: "0580", grades: ["A*", "A", "B", "C", "D", "E", "U"] },
    { subjectCode: "0580", grades: ["C", "D", "E", "F", "G", "U"] },
    { subjectCode: "0625", grades: ["A*", "A", "B", "C", "D", "E", "F", "G", "U"] },
  ]
  it("says which way the predicted grade moved", () => {
    expect(subjectRows(base(), served).map((s) => s.line)).toEqual(["predicted · up from C", "from 1 paper"])
    const down = base({ subjects: [{ ...base().subjects[0], predictedGrade: "C", previousGrade: "A" }] })
    expect(subjectRows(down, served)[0].line).toBe("predicted · down from A")
    const same = base({ subjects: [{ ...base().subjects[0], previousGrade: "B" }] })
    expect(subjectRows(same, served)[0].line).toBe("predicted · steady")
  })
  it("reads as steady while the vocabularies are still loading, rather than guessing a direction", () => {
    expect(subjectRows(base())[0].line).toBe("predicted · steady")
  })
})

describe("trendFor", () => {
  it("keeps one subject's points with the grade line", () => {
    const t = trendFor(base(), "0580")
    expect(t.points.map((p) => p.pct)).toEqual([48, 63])
    expect(t.last).toBe(63)
    expect(t.gradeLine).toEqual({ pct: 60, label: "B from 60%" })
    expect(t.ariaLabel).toBe("Percentage per paper, from 48% to 63%")
  })
  it("has no line when the subject has no boundary", () => {
    expect(trendFor(base(), "0625").gradeLine).toBeNull()
  })
  it("orders points by instant, not by string, across time-zone offsets", () => {
    const t = trendFor(
      base({
        trend: [
          { recordedAt: "2025-05-20T00:00:00Z", percentage: 70, subjectCode: "0580" },
          { recordedAt: "2025-05-20T01:00:00+02:00", percentage: 55, subjectCode: "0580" },
        ],
      }),
      "0580",
    )
    expect(t.points.map((p) => p.pct)).toEqual([55, 70])
  })
})

describe("riskModel", () => {
  it("lists every flag and marks acknowledged ones", () => {
    expect(riskModel(base())?.flags).toEqual([
      { reason: "declining", summary: "Score dropped 8% over the last 2 papers.", acknowledged: false },
      { reason: "inactive", summary: "No practice for 4 days.", acknowledged: true },
    ])
  })
  it("is null when not at risk", () => {
    expect(riskModel(base({ isAtRisk: false, atRiskFlags: [] }))).toBeNull()
  })
})

describe("weakTopics", () => {
  it("orders by marks lost and writes plain evidence", () => {
    expect(weakTopics(base(), 3)).toEqual([
      { topic: "Algebra", lost: "−14", evidence: "41% accuracy · 4 questions" },
      { topic: "Vectors", lost: "−4", evidence: "60% accuracy · 1 question" },
    ])
  })
  it("writes no lost marks as 0, never −0", () => {
    const none = base({ weaknesses: [{ topic: "Vectors", lostMarks: 0, maximumMarks: 10, accuracy: 1, questionIds: ["11"] }] })
    expect(weakTopics(none, 3)[0].lost).toBe("0")
  })
})

describe("paperRows and engagement", () => {
  it("names papers by code and short session, newest first", () => {
    const rows = paperRows(base(), () => "2 days ago")
    expect(rows[0]).toMatchObject({ attemptId: "a3", title: "0580/42 · May/Jun 2025", toReview: "2 to review", marks: 50, outOf: 80, grade: "B" })
    expect(rows[1].toReview).toBeNull()
  })
  it("reports days since practice, papers and last active", () => {
    expect(engagement(base(), "2 days ago")).toEqual([
      { value: "4", label: "days since practice" },
      { value: "12", label: "papers marked" },
      { value: "2 days ago", label: "last active" },
    ])
    expect(engagement(base({ engagement: { totalPapers: 0, lastActiveAt: null, daysSinceLastSubmission: null } }), "Never")[0].value).toBe("—")
  })
  it("singularises one day and one paper", () => {
    const one = engagement(base({ engagement: { totalPapers: 1, lastActiveAt: "x", daysSinceLastSubmission: 1 } }), "1 day ago")
    expect(one.slice(0, 2)).toEqual([
      { value: "1", label: "day since practice" },
      { value: "1", label: "paper marked" },
    ])
  })
})

describe("edge cases", () => {
  it("never writes 'from 0 papers' and sorts the trend by date", () => {
    const zero = base({ subjects: [{ ...base().subjects[0], paperCount: 0, previousGrade: null }] })
    expect(subjectRows(zero)[0].line).toBe("no papers yet")
    const shuffled = base({ trend: [...base().trend].reverse() })
    expect(trendFor(shuffled, "0580").points.map((p) => p.pct)).toEqual([48, 63])
  })
  it("handles empty students and bare subject codes", () => {
    const none = base({ subjects: [], attempts: [], trend: [], weaknesses: [] })
    expect(headerSub(none, "Never active")).toBe("Never active")
    expect(trendFor(none, "0580").ariaLabel).toBe("No papers yet")
    expect(weakTopics(none, 3)).toEqual([])
    const bare = base({ subjects: [{ ...base().subjects[0], subjectName: null }] })
    expect(subjectRows(bare)[0].name).toBe("0580")
  })
})

describe("trendDomain", () => {
  const model = (pcts: number[], line: number | null = null) => ({
    points: pcts.map((pct, i) => ({ x: `2025-0${i + 1}-01`, pct })),
    gradeLine: line === null ? null : { pct: line, label: "line" },
  })

  it("is the mock's 40 to 80 for marks in the fifties and sixties", () => {
    expect(trendDomain(model([55, 70]))).toEqual({ lo: 40, hi: 80 })
  })

  it("widens for a weak student and for a top one, instead of clipping them off the chart", () => {
    expect(trendDomain(model([12, 30]))).toEqual({ lo: 0, hi: 40 })
    expect(trendDomain(model([95, 98]))).toEqual({ lo: 60, hi: 100 })
  })

  it("holds the grade line when no paper has reached it", () => {
    expect(trendDomain(model([40, 45], 70))).toEqual({ lo: 30, hi: 80 })
  })

  it("is never shorter than 40 points, so three close papers stay a gentle line", () => {
    expect(trendDomain(model([62, 63, 64]))).toEqual({ lo: 40, hi: 80 })
  })

  it("clamps off-scale percentages and falls back to the mock's window with nothing to draw", () => {
    expect(trendDomain(model([-5, 130]))).toEqual({ lo: 0, hi: 100 })
    expect(trendDomain(model([]))).toEqual({ lo: 40, hi: 80 })
  })

  it("holds every point and the grade line for every pair of marks, on a 10-point grid inside 0 to 100", () => {
    for (let a = 0; a <= 100; a += 5) {
      for (let b = a; b <= 100; b += 5) {
        for (const line of [null, 0, 50, 100]) {
          const { lo, hi } = trendDomain(model([a, b], line))
          const inside = [a, b, ...(line === null ? [] : [line])]
          expect(Math.min(...inside), `${a} ${b} ${line}`).toBeGreaterThanOrEqual(lo)
          expect(Math.max(...inside), `${a} ${b} ${line}`).toBeLessThanOrEqual(hi)
          expect(hi - lo, `${a} ${b} ${line}`).toBeGreaterThanOrEqual(40)
          expect(lo % 10).toBe(0)
          expect(hi % 10).toBe(0)
          expect(lo).toBeGreaterThanOrEqual(0)
          expect(hi).toBeLessThanOrEqual(100)
        }
      }
    }
  })
})

describe("activeSubjectCode", () => {
  const subjects = [{ code: "0580" }, { code: "0625" }]
  it("keeps the subject the teacher picked", () => {
    expect(activeSubjectCode(subjects, "0625")).toBe("0625")
  })
  it("falls back to the first when a refresh dropped the picked one, and to nothing with no subjects", () => {
    expect(activeSubjectCode(subjects, "0455")).toBe("0580")
    expect(activeSubjectCode([], "0580")).toBe("")
  })
})

describe("SESSION_SHORT", () => {
  it("has a short label for every session the server can send, January included", () => {
    expect(Object.keys(SESSION_SHORT).sort()).toEqual(["Feb/Mar", "January", "May/June", "Oct/Nov", "Specimen"])
    expect(SESSION_SHORT.January).toBe("Jan")
  })
})
