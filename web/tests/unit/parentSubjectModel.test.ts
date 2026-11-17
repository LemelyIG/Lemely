import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import type { PaperSeries, SubjectDetail } from "@/lib/parentTypes"
import {
  barHeight,
  firstRunBasis,
  firstRunSteps,
  gradeArticle,
  nothingWeakCopy,
  paperRows,
  seriesTabs,
  sparseBasis,
  stepsModel,
  subjectState,
  subjectTopicRows,
  summaryLine,
  trendLine,
} from "@/portals/parent/screens/model/subjectModel"

const iso = (y: number, m: number, d = 10) => new Date(y, m, d, 12).toISOString()

const P4: PaperSeries = {
  paperNumber: 4,
  maximumMarks: 80,
  goalLine: 68,
  points: [
    { paperId: "0580/41", grade: "C", awardedMarks: 45, maximumMarks: 80, percentage: 56, recordedAt: iso(2023, 9) },
    { paperId: "0580/43", grade: "B", awardedMarks: 48, maximumMarks: 80, percentage: 60, recordedAt: iso(2024, 0) },
    { paperId: "0580/42", grade: "A", awardedMarks: 61, maximumMarks: 80, percentage: 76, recordedAt: iso(2024, 3) },
  ],
}

function detail(over: Partial<SubjectDetail> = {}): SubjectDetail {
  return {
    childId: "c1",
    childName: "Omar",
    subjectCode: "0580",
    subjectName: "Mathematics",
    qualificationLevel: "igcse",
    predictedGrade: "A",
    targetGrade: "A*",
    goalGrade: "A*",
    papers: [
      { paperId: "0580/42", marks: "61/80", grade: "A", recordedAt: iso(2024, 3) },
      { paperId: "0580/21", marks: "53/70", grade: "A", recordedAt: iso(2024, 2) },
      { paperId: "0580/42", marks: "50/80", grade: "B", recordedAt: iso(2024, 1) },
      { paperId: "0580/43", marks: "48/80", grade: "B", recordedAt: iso(2024, 0) },
    ],
    boundaryDistance: null,
    weakTopics: [],
    series: [P4, { ...P4, paperNumber: 2 }],
    topics: [],
    ...over,
  }
}

describe("gradeArticle", () => {
  it("uses the spoken letter name", () => {
    expect(["A", "A*", "E", "F", "B", "U"].map(gradeArticle)).toEqual(["an", "an", "an", "an", "a", "a"])
  })
})

describe("subjectState", () => {
  const ctx = { childName: "Omar", childKnown: true, subjectName: "Mathematics" }
  it("maps pending, success and generic errors", () => {
    expect(subjectState({ status: "pending" }, ctx)).toEqual({ kind: "loading" })
    const d = detail()
    expect(subjectState({ status: "success", data: d }, ctx)).toEqual({ kind: "ready", detail: d })
    const err = subjectState({ status: "error", error: new ApiError(500, "x") }, ctx)
    expect(err).toMatchObject({ kind: "error", heading: "We couldn’t load this subject" })
  })
  it("treats 'No papers for subject' as the first run, only for a linked child", () => {
    const noPapers = new ApiError(404, "x", "No papers for subject 0580")
    expect(subjectState({ status: "error", error: noPapers }, ctx)).toEqual({
      kind: "first-run",
      childName: "Omar",
      subjectName: "Mathematics",
    })
    expect(subjectState({ status: "error", error: noPapers }, { ...ctx, childKnown: false }).kind).toBe(
      "error",
    )
    const unknownChild = new ApiError(404, "x", "Unknown child: c9")
    expect(subjectState({ status: "error", error: unknownChild }, ctx).kind).toBe("error")
  })
})

describe("summaryLine", () => {
  it("names predicted, target and paper count", () => {
    expect(summaryLine(detail())).toEqual({ predicted: "A", target: "A*", papers: "4 papers" })
    expect(summaryLine(detail({ targetGrade: null, papers: detail().papers.slice(0, 1) }))).toEqual({
      predicted: "A",
      target: null,
      papers: "1 paper",
    })
  })
})

describe("seriesTabs", () => {
  it("labels every series, newest first", () => {
    expect(seriesTabs(detail())).toEqual([
      { paperNumber: 4, label: "Paper 4" },
      { paperNumber: 2, label: "Paper 2" },
    ])
  })
})

describe("barHeight", () => {
  it("follows the mock's goal-relative formula and clamps", () => {
    expect(barHeight(61, 80, 68)).toBe(81)
    expect(barHeight(20, 80, 68)).toBe(0)
    expect(barHeight(80, 80, 68)).toBe(100)
    expect(barHeight(40, 80, null)).toBe(50)
    expect(barHeight(1, 0, null)).toBe(0)
  })
})

describe("stepsModel", () => {
  it("builds bars, captions, goal and the screen-reader sentence", () => {
    const m = stepsModel(P4, "A*")
    expect(m.papers.map((p) => [p.label, p.grade, p.pct])).toEqual([
      ["Oct", "C", 36],
      ["Jan", "B", 44],
      ["Apr", "A", 81],
    ])
    expect(m.captions).toEqual(["45/80", "48/80", "61/80"])
    expect(m.goal).toBe("A*")
    expect(m.goalCaption).toBe("68/80")
    expect(m.toGo).toBe(7)
    expect(m.ariaLabel).toBe(
      "Paper 4: C, 45 out of 80 in Oct; B, 48 out of 80 in Jan; A, 61 out of 80 in Apr. A* line 68, 7 marks to go.",
    )
  })
  it("drops the goal caption and distance when the paper cannot award the goal", () => {
    const m = stepsModel({ ...P4, goalLine: null }, "A*")
    expect([m.goalCaption, m.toGo]).toEqual([null, null])
    expect(m.ariaLabel.endsWith("in Apr.")).toBe(true)
  })
})

describe("trendLine", () => {
  it("says where they are heading and the change since the first paper", () => {
    expect(trendLine(P4)).toEqual({ article: "an", grade: "A", change: "up 16 marks since Oct" })
    const down = { ...P4, points: [P4.points[2], { ...P4.points[0], recordedAt: iso(2024, 5) }] }
    expect(trendLine(down)?.change).toBe("down 16 marks since Apr")
    const one = { ...P4, points: [P4.points[1]] }
    expect(trendLine(one)).toEqual({ article: "a", grade: "B", change: null })
    expect(trendLine({ ...P4, points: [] })).toBeNull()
  })
})

describe("subject topics, papers and copy", () => {
  it("shows at most four topic rows with bars and no subject prefix", () => {
    const t = {
      subjectCode: "0580",
      subjectName: "Maths",
      topic: "Vectors",
      lostMarks: 9,
      basisPapers: 3,
      trend: "worse" as const,
      papers: [],
      doing: { practisedThisWeek: 0, practiceAwarded: 0, practiceMaximum: 0, inPlanThisWeek: false, flashcardsDue: 0, assignment: null },
    }
    const rows = subjectTopicRows(detail({ topics: [t, t, t, t, t].map((x, i) => ({ ...x, topic: `T${i}` })) }))
    expect(rows).toHaveLength(4)
    expect(rows[0]).toMatchObject({ bar: 1, sub: "Not started yet" })
  })
  it("folds papers to three with an All N link, and expands", () => {
    const folded = paperRows(detail(), false)
    expect(folded.rows.map((r) => r.sub)).toEqual(["61/80 · Apr", "53/70 · Mar", "50/80 · Feb"])
    expect(folded.moreLabel).toBe("All 4")
    expect(paperRows(detail(), true)).toMatchObject({ moreLabel: null })
    expect(paperRows(detail(), true).rows).toHaveLength(4)
    expect(folded.rows[0].key).toBe(`0580/42-${iso(2024, 3)}`)
  })
  it("words the sparse, first-run and nothing-weak states", () => {
    expect(sparseBasis("Mathematics")).toBe(
      "Based on the one paper they’ve had marked in Mathematics so far. More papers make this steadier.",
    )
    expect(firstRunBasis("Mathematics", "Omar")).toBe(
      "No marked Mathematics papers yet. Each paper Omar scans adds a bar here.",
    )
    expect(nothingWeakCopy("Mathematics")).toBe("Nothing stands out as a weak topic in Mathematics yet.")
  })
  it("walks the first run in three steps", () => {
    expect(firstRunSteps("Mathematics", "Omar").map((s) => s.title)).toEqual([
      "Omar scans a Mathematics paper",
      "Lemely marks it",
      "You see the path",
    ])
  })
})
