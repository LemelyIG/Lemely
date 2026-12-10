// web/tests/unit/papersViewModel.test.ts
import { describe, expect, it } from "vitest"
import type { ClassExam, ClassExamList, ClassExamTile, GradeCount } from "@/lib/classExamTypes"
import type { ReferenceData } from "@/lib/referenceTypes"
import {
  answerSort,
  classExamsState,
  examGrades,
  examScreenState,
  examTileModel,
  histogramColumns,
  initials,
  lostMarks,
  lowestStudents,
  needsItems,
  paperQuestionStatus,
  questionBars,
  sparseLine,
  studentRows,
} from "@/portals/teacher/papers/papersViewModel"

const ladder = (pairs: Record<string, number>): GradeCount[] =>
  ["A*", "A", "B", "C", "D", "E", "F", "G", "U"].map((grade) => ({ grade, count: pairs[grade] ?? 0 }))

const tile = (over: Partial<ClassExamTile> = {}): ClassExamTile => ({
  examKey: "0580-42-mj-2025",
  title: "Mathematics Paper 4",
  code: "0580/42",
  session: "May/Jun 2025",
  paperCount: 28,
  unsharedCount: 2,
  average: 63,
  gradeCounts: ladder({ A: 5, B: 10, C: 8, U: 1 }),
  answersToReview: 3,
  latestRecordedAt: "2025-06-10T00:00:00Z",
  ...over,
})

const exam = (over: Partial<ClassExam> = {}): ClassExam => ({
  classId: "c1",
  className: "10B",
  studentCount: 28,
  examKey: "0580-42-mj-2025",
  title: "Mathematics Paper 4",
  code: "0580/42",
  session: "May/Jun 2025",
  paperCount: 6,
  unsharedCount: 1,
  average: 63,
  highest: 92,
  lowest: 31,
  gradeCounts: ladder({ A: 2, B: 2, C: 1, U: 1 }),
  heatmapReady: true,
  heatmapMinPapers: 5,
  answersToReview: 5,
  questions: [
    { questionId: "1", topic: "Percentages", maximumMarks: 3, averagePercent: 80, blankCount: 0 },
    { questionId: "8", topic: "Density and units", maximumMarks: 4, averagePercent: 32, blankCount: 1 },
    { questionId: "12", topic: "Quadratics", maximumMarks: 7, averagePercent: 38, blankCount: 0 },
    { questionId: "4", topic: "Simultaneous eq.", maximumMarks: 4, averagePercent: 49, blankCount: 0 },
  ],
  students: [
    { studentId: "a", displayName: "Omar Saleh", attemptId: "t1", awardedMarks: 25, maximumMarks: 80, percentage: 31, grade: "U", deltaPercent: -6, unshared: false, recordedAt: "x" },
    { studentId: "b", displayName: "Layla Hassan", attemptId: "t2", awardedMarks: 70, maximumMarks: 80, percentage: 88, grade: "A*", deltaPercent: 4, unshared: false, recordedAt: "x" },
    { studentId: "c", displayName: "Nour Adel", attemptId: "t3", awardedMarks: 10, maximumMarks: 80, percentage: 12, grade: "U", deltaPercent: null, unshared: true, recordedAt: "x" },
  ],
  heatmap: [],
  ...over,
})

describe("classExamsState", () => {
  const list = (n: number): ClassExamList => ({
    classId: "c1",
    className: "10B",
    studentCount: 28,
    exams: Array.from({ length: n }, (_, i) => tile({ examKey: `k${i}` })),
  })
  it("picks first-run, sparse and normal by exam count", () => {
    expect(classExamsState(list(0))).toBe("first-run")
    expect(classExamsState(list(1))).toBe("sparse")
    expect(classExamsState(list(2))).toBe("normal")
  })
})

describe("examTileModel", () => {
  it("leads with the paper name, then code and session", () => {
    const m = examTileModel(tile())
    expect(m.title).toBe("Mathematics Paper 4")
    expect(m.codeLine).toBe("0580/42 · May/Jun 2025")
    expect(m.big).toBe("63")
    expect(m.bigUnit).toBe("%")
    expect(m.sub).toBe("average · 28 papers")
    expect(m.chip).toEqual({ label: "3 need you", tone: "low" })
  })
  it("drops the chip when nothing needs the teacher and pluralises one paper", () => {
    const m = examTileModel(tile({ answersToReview: 0, paperCount: 1 }))
    expect(m.chip).toBeNull()
    expect(m.sub).toBe("average · 1 paper")
  })
  it("draws only non-zero grade segments, in ladder order", () => {
    expect(examTileModel(tile()).segments.map((s) => s.grade)).toEqual(["A", "B", "C", "U"])
  })
})

describe("examGrades", () => {
  // A minimal served catalogue: 0580 Core (paper 2) and Extended (paper 4) publish different grades.
  const reference = {
    subjects: [
      {
        code: "0580",
        papers: [
          { number: 2, tier: "core" },
          { number: 4, tier: "extended" },
        ],
      },
    ],
    targetGradeVocabularies: [
      { subjectCode: "0580", tier: "core", grades: ["C", "D", "E", "F", "G", "U"] },
      { subjectCode: "0580", tier: "extended", grades: ["A*", "A", "B", "C", "D", "E", "U"] },
    ],
  } as unknown as ReferenceData
  it("reads the grades from the paper's own tier in the served catalogue", () => {
    expect(examGrades(reference, "0580/42")).toEqual(["A*", "A", "B", "C", "D", "E", "U"])
    expect(examGrades(reference, "0580/22")).toEqual(["C", "D", "E", "F", "G", "U"])
  })
  it("is empty while the catalogue loads or the code is unknown", () => {
    expect(examGrades(undefined, "0580/42")).toEqual([])
    expect(examGrades(reference, "9999/42")).toEqual([])
  })
})

describe("histogramColumns", () => {
  const extended = ["A*", "A", "B", "C", "D", "E", "U"]
  it("always shows the grades the paper can award, and others only when present", () => {
    expect(histogramColumns(ladder({ B: 3 }), extended).map((c) => c.grade)).toEqual(["A*", "A", "B", "C", "D", "E", "U"])
    expect(histogramColumns(ladder({ F: 1 }), extended).map((c) => c.grade)).toContain("F")
  })
  it("falls back to the full A* to U ladder when the catalogue has no vocabulary for the paper", () => {
    expect(histogramColumns(ladder({ B: 3, C: 1 })).map((c) => c.grade)).toEqual(["A*", "A", "B", "C", "D", "E", "F", "G", "U"])
    expect(histogramColumns(ladder({ B: 3 }), []).map((c) => c.grade)).toContain("A*")
  })
  it("scales positive counts with a 6% floor and keeps zero counts at zero height", () => {
    const cols = histogramColumns(ladder({ A: 100, B: 50, C: 1 }), extended)
    expect(cols.find((c) => c.grade === "A")?.heightPct).toBe(100)
    expect(cols.find((c) => c.grade === "B")?.heightPct).toBe(50)
    expect(cols.find((c) => c.grade === "C")?.heightPct).toBe(6)
    expect(cols.find((c) => c.grade === "U")?.heightPct).toBe(0)
  })
})

describe("examScreenState and sparseLine", () => {
  it("is sparse under the heatmap gate", () => {
    expect(examScreenState(exam({ heatmapReady: false, paperCount: 3 }))).toBe("sparse")
    expect(examScreenState(exam())).toBe("normal")
  })
  it("says how many of the class are marked", () => {
    expect(sparseLine(exam({ paperCount: 3, studentCount: 28 }))).toEqual({
      title: "3 of 28 papers marked",
      body: "The class picture fills in as more come in. Add the rest of the set when it’s ready.",
    })
  })
})

describe("needsItems", () => {
  it("links answers to review into the class-filtered queue", () => {
    expect(needsItems({ answersToReview: 5 }, "c1")).toEqual([
      { count: 5, label: "answers to review", action: "Review", to: "/teacher/review?class_id=c1" },
    ])
    expect(needsItems({ answersToReview: 1 }, "c1")[0].label).toBe("answer to review")
    expect(needsItems({ answersToReview: 0 }, "c1")).toEqual([])
  })
})

describe("lostMarks and questionBars", () => {
  it("takes the three weakest questions, flagging under 40% as weak", () => {
    expect(lostMarks(exam()).map((q) => [q.label, q.weak])).toEqual([
      ["Q8", true],
      ["Q12", true],
      ["Q4", false],
    ])
  })
  it("keeps every question in paper order for phone bars", () => {
    expect(questionBars(exam()).map((q) => q.label)).toEqual(["Q1", "Q8", "Q12", "Q4"])
  })
  it("leaves a question no paper counts out of the weakest list, and never calls it weak", () => {
    const notCounted = { questionId: "9", topic: "Optional", maximumMarks: 10, averagePercent: 0, blankCount: 0, notCounted: true }
    const withIt = exam({ questions: [...exam().questions, notCounted] })
    expect(lostMarks(withIt).map((q) => q.label)).toEqual(["Q8", "Q12", "Q4"])
    const bar = questionBars(withIt).find((q) => q.questionId === "9")
    expect(bar).toMatchObject({ weak: false, notCounted: true })
  })
})

describe("student rows", () => {
  it("formats marks, grade and delta, unshared last", () => {
    const rows = studentRows(exam())
    expect(rows.map((r) => r.name)).toEqual(["Omar Saleh", "Layla Hassan", "Nour Adel"])
    expect(rows[0]).toMatchObject({ initials: "OS", marks: 25, outOf: 80, delta: { text: "−6%", tone: "down" } })
    expect(rows[1].delta).toEqual({ text: "+4%", tone: "up" })
    expect(rows[2]).toMatchObject({ unshared: true, delta: null })
  })
  it("shows no change as a neutral 0% with no sign", () => {
    const flat = exam({ students: [{ ...exam().students[0], deltaPercent: 0 }] })
    expect(studentRows(flat)[0].delta).toEqual({ text: "0%", tone: "neutral" })
  })
  it("lowestStudents never includes unshared papers", () => {
    expect(lowestStudents(exam(), 5).map((r) => r.name)).toEqual(["Omar Saleh", "Layla Hassan"])
  })
  it("initials take the first letter of each word, max two", () => {
    expect(initials("Mariam Fawzy Adel")).toBe("MF")
    expect(initials("Cher")).toBe("C")
  })
})

describe("answerSort", () => {
  const a = (name: string, awarded: number | null) => ({
    studentId: name, displayName: name, attemptId: name, questionResultId: name,
    awarded, maximum: 4, studentAnswer: null, reviewItemId: null,
  })
  it("puts blanks first when lowest first, last when highest first", () => {
    const list = [a("b", 3), a("a", null), a("c", 1)]
    expect(answerSort(list, "lowest").map((x) => x.displayName)).toEqual(["a", "c", "b"])
    expect(answerSort(list, "highest").map((x) => x.displayName)).toEqual(["b", "c", "a"])
  })
})

describe("paperQuestionStatus", () => {
  const q = (over: Partial<Parameters<typeof paperQuestionStatus>[0]> = {}) =>
    paperQuestionStatus({ awarded: 3, marksLost: 2, notCounted: false, reviewItemId: null, ...over })

  it("says how many marks were lost, or full marks", () => {
    expect(q()).toEqual({ label: "2 lost", tone: "lost" })
    expect(q({ marksLost: 0 })).toEqual({ label: "Full marks", tone: "full" })
  })

  it("says a blank answer is blank", () => {
    expect(q({ awarded: null, marksLost: 0 })).toEqual({ label: "Blank", tone: "muted" })
  })

  it("flags a question waiting for the teacher", () => {
    expect(q({ reviewItemId: "r1" })).toEqual({ label: "To review", tone: "lost" })
  })

  it("marks a question left out of the total as not counted", () => {
    expect(q({ notCounted: true, marksLost: 0 })).toEqual({ label: "Not counted", tone: "muted" })
  })

  it("still says To review for a left-out question the teacher has to mark", () => {
    // A dropped Section B answer: stored as zero, not counted, and queued for review.
    expect(q({ awarded: 0, marksLost: 0, notCounted: true, reviewItemId: "r1" })).toEqual({
      label: "To review · Not counted",
      tone: "lost",
    })
  })
})
