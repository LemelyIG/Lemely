import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import { stepHeight } from "@/components/redesign/grades"
import type { PaperSeries, SubjectDetail } from "@/lib/parentTypes"
import {
  firstRunBasis,
  firstRunSteps,
  gradeArticle,
  nothingWeakCopy,
  paperRows,
  rankRowProps,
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
      { paperId: "0580/42", attemptId: "att-3", marks: "61/80", grade: "A", recordedAt: iso(2024, 3) },
      { paperId: "0580/21", attemptId: "att-2", marks: "53/70", grade: "A", recordedAt: iso(2024, 2) },
      { paperId: "0580/42", attemptId: "att-1", marks: "50/80", grade: "B", recordedAt: iso(2024, 1) },
      { paperId: "0580/43", attemptId: "att-0", marks: "48/80", grade: "B", recordedAt: iso(2024, 0) },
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

describe("stepsModel", () => {
  it("emits raw percentages, the goal percentage and ready captions", () => {
    const m = stepsModel(P4, "A*")
    expect(m.papers.map((p) => [p.label, p.grade, p.pct, p.caption])).toEqual([
      ["Oct", "C", 56.25, "45/80"],
      ["Jan", "B", 60, "48/80"],
      ["Apr", "A", 76.25, "61/80"],
    ])
    expect(m.goal).toBe("A*")
    expect(m.goalPct).toBe(85)
    expect(m.goalCaption).toBe("68/80 · A* line · 7 to go")
    expect(m.goalNote).toBe("7 to go")
    expect(m.ariaLabel).toBe(
      "Paper 4: C, 45 out of 80 in Oct; B, 48 out of 80 in Jan; A, 61 out of 80 in Apr. A* line 68, 7 marks to go.",
    )
  })
  it("composes with the real StepsPath scaling to the intended heights", () => {
    const m = stepsModel(P4, "A*")
    expect(m.papers.map((p) => stepHeight(p.pct, m.goalPct))).toEqual([36, 44, 81])
    expect(stepHeight(m.goalPct as number, m.goalPct)).toBe(100)
  })
  it("drops the goal fields when the paper cannot award the goal", () => {
    const m = stepsModel({ ...P4, goalLine: null }, "A*")
    expect([m.goalCaption, m.goalNote, m.goalPct]).toEqual([undefined, undefined, undefined])
    expect(m.ariaLabel.endsWith("in Apr.")).toBe(true)
  })
  it("says 1 mark to go, and is silent about distance once the goal is met", () => {
    const one = stepsModel({ ...P4, points: [{ ...P4.points[2], awardedMarks: 67 }] }, "A*")
    expect(one.goalNote).toBe("1 to go")
    const met = stepsModel({ ...P4, points: [{ ...P4.points[2], awardedMarks: 70 }] }, "A*")
    expect(met.goalNote).toBe("Goal reached")
    expect(met.goalCaption).toBe("68/80 · A* line · Goal reached")
    expect(met.ariaLabel.endsWith("A* line 68. Goal reached.")).toBe(true)
    expect(met.ariaLabel).not.toContain("0 marks to go")
  })
})

describe("rankRowProps", () => {
  it("returns exactly RankRowProps, no extra model fields", () => {
    const row = {
      key: "k", rank: 1, title: "Vectors", sub: "Not started yet", marksLost: 9, trend: "worse" as const,
      assigned: false, bar: 1, subjectCode: "0580", subjectName: "Maths", topic: "Vectors",
    }
    const props = rankRowProps(row)
    expect(Object.keys(props).sort()).toEqual(
      ["assigned", "bar", "marksLost", "rank", "sub", "title", "trend"].sort(),
    )
    expect(props.title).toBe(row.title)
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
      "No marked papers in Mathematics yet. Each paper Omar scans adds a bar here.",
    )
    expect(nothingWeakCopy("Mathematics")).toBe("Nothing stands out as a weak topic in Mathematics yet.")
  })
  it("keeps the first-run prose readable with a placeholder name", () => {
    expect(firstRunBasis("this subject", "Omar")).toBe(
      "No marked papers in this subject yet. Each paper Omar scans adds a bar here.",
    )
  })
  it("walks the first run in three steps", () => {
    expect(firstRunSteps("Mathematics", "Omar").map((s) => s.title)).toEqual([
      "Omar scans a paper in Mathematics",
      "Lemely marks it",
      "You see the path",
    ])
  })
})
