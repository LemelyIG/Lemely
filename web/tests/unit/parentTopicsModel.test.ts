import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import type { ChildWeaknesses, ParentTopic } from "@/lib/parentTypes"
import {
  TOPICS_BASIS,
  applyFilter,
  initialFilter,
  nothingToRank,
  sheetModel,
  subjectFilters,
  topicsState,
  topicsSub,
} from "@/portals/parent/screens/model/topicsModel"

const NOW = new Date(2026, 10, 18, 12)
const NONE = { practisedThisWeek: 0, practiceAwarded: 0, practiceMaximum: 0, inPlanThisWeek: false, flashcardsDue: 0, assignment: null }

function t(topic: string, code: string, name: string, lost: number, over: Partial<ParentTopic> = {}): ParentTopic {
  return { subjectCode: code, subjectName: name, topic, lostMarks: lost, basisPapers: 3, trend: "same", papers: [], doing: NONE, ...over }
}

const TOPICS = [t("Vectors", "0580", "Maths", 9), t("Waves", "0625", "Physics", 6), t("Algebra", "0580", "Maths", 3)]

function data(over: Partial<ChildWeaknesses> = {}): ChildWeaknesses {
  return { childId: "c1", displayName: "Omar", paperCount: 4, weakTopics: [], topics: TOPICS, ...over }
}

describe("topicsState", () => {
  it("separates loading, error, first run, nothing weak and ready", () => {
    expect(topicsState({ status: "pending" })).toEqual({ kind: "loading" })
    expect(topicsState({ status: "error", error: new ApiError(403, "x") })).toMatchObject({
      kind: "error",
      heading: "We couldn’t load this",
    })
    expect(topicsState({ status: "success", data: data({ topics: [], paperCount: 0 }) })).toEqual({
      kind: "first-run",
      childName: "Omar",
    })
    expect(topicsState({ status: "success", data: data({ topics: [] }) })).toEqual({ kind: "nothing-weak" })
    expect(topicsState({ status: "success", data: data() }).kind).toBe("ready")
  })
})

describe("header, basis and filters", () => {
  it("counts subjects in the sub line", () => {
    expect(topicsSub("Omar", TOPICS)).toBe("Omar · 2 subjects")
    expect(topicsSub("Omar", TOPICS.slice(0, 1))).toBe("Omar · 1 subject")
    expect(TOPICS_BASIS).toBe("Ranked by marks lost on the last 3 papers. Their teachers see the same list.")
  })
  it("offers All plus each subject in rank order, only when there are two or more", () => {
    expect(subjectFilters(TOPICS)).toEqual([
      { code: "all", label: "All", tone: null },
      { code: "0580", label: "Maths", tone: "bg-grade-a" },
      { code: "0625", label: "Physics", tone: "bg-primary" },
    ])
    expect(subjectFilters([TOPICS[0], TOPICS[2]])).toEqual([])
  })
  it("starts from a valid ?subject= and filters without re-sorting", () => {
    expect(initialFilter("0625", TOPICS)).toBe("0625")
    expect(initialFilter("9709", TOPICS)).toBe("all")
    expect(initialFilter(null, TOPICS)).toBe("all")
    expect(applyFilter(TOPICS, "0580").map((x) => x.topic)).toEqual(["Vectors", "Algebra"])
    expect(applyFilter(TOPICS, "all")).toBe(TOPICS)
  })
  it("words the first run", () => {
    expect(nothingToRank("Omar")).toEqual({
      heading: "Nothing to rank yet",
      body: "Topics costing Omar marks show up here after their first marked paper.",
    })
  })
})

describe("sheetModel", () => {
  it("builds the title, basis sub, loss bars and doing list", () => {
    const vectors = t("Vectors", "0580", "Maths", 9, {
      papers: [
        { paperId: "0580/42", recordedAt: new Date(2024, 3, 9).toISOString(), lostMarks: 4 },
        { paperId: "0580/42", recordedAt: new Date(2024, 1, 9).toISOString(), lostMarks: 3 },
        { paperId: "0580/43", recordedAt: new Date(2024, 0, 9).toISOString(), lostMarks: 2 },
      ],
      doing: { ...NONE, practisedThisWeek: 2, practiceAwarded: 7, practiceMaximum: 9 },
    })
    const m = sheetModel(vectors, "Omar", NOW)
    expect(m.title).toBe("Vectors")
    expect(m.sub).toBe("Maths · −9 marks on the last 3 papers")
    expect(m.losses.map((l) => [l.label, l.lost, l.width])).toEqual([
      ["0580/42 · Apr", 4, 100],
      ["0580/42 · Feb", 3, 75],
      ["0580/43 · Jan", 2, 50],
    ])
    expect(m.doingHeading).toBe("What Omar is doing")
    expect(m.doing).toEqual([{ kind: "practice", text: "Practised twice in the past seven days · 7 of 9 marks won back" }])
    expect(m.nothingDoing).toBe("Nothing yet")
  })
  it("words one basis paper and one mark", () => {
    const m = sheetModel(t("Waves", "0625", "Physics", 1, { basisPapers: 1 }), "Omar", NOW)
    expect(m.sub).toBe("Physics · −1 mark on the last paper")
  })
})
