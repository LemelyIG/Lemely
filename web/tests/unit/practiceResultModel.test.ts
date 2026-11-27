import { describe, expect, it } from "vitest"
import type { PracticeResult } from "@/lib/practiceTypes"
import type { PracticeSummary } from "@/lib/practiceRunTypes"
import {
  masteryLevel,
  masteryView,
  practiceResultScreen,
} from "@/portals/student/screens/practice/result/practiceResultModel"

function result(over: Partial<PracticeResult> = {}): PracticeResult {
  return {
    assignmentId: "a1",
    quizId: "z1",
    subjectCode: "0580",
    marked: true,
    submissionStatus: "marked",
    awardedMarks: 7,
    maximumMarks: 13,
    questions: [
      { questionRef: "q1", position: 1, topic: "Parallel vectors", totalMarks: 1, awardedMarks: 1, confidenceBand: "high", confidenceScore: 0.95, markerSource: "deterministic", needsTeacherReview: false },
      { questionRef: "q2", position: 2, topic: "Vector proof", totalMarks: 4, awardedMarks: 1, confidenceBand: "low", confidenceScore: 0.5, markerSource: "ai", needsTeacherReview: true },
      { questionRef: "q3", position: 3, topic: null, totalMarks: 2, awardedMarks: 0, confidenceBand: "low", confidenceScore: 1, markerSource: "blank", needsTeacherReview: false },
    ],
    ...over,
  }
}

function summary(over: Partial<PracticeSummary> = {}): PracticeSummary {
  return {
    assignmentId: "a1",
    subjectCode: "0580",
    marked: true,
    awardedMarks: 7,
    maximumMarks: 13,
    marksToWin: 9,
    marksBack: 7,
    bestCombo: 3,
    xpAwarded: 30,
    focusTopic: "Vectors",
    includedTopics: ["Vectors"],
    questionCount: 6,
    mastery: { topic: "Vectors", before: 0.41, after: 0.63 },
    nextTopic: { topic: "Algebra", marksLost: 7 },
    today: { practice: true, flashcards: false, paper: false },
    ...over,
  }
}

describe("mastery", () => {
  it("levels at 60% and 75%", () => {
    expect(masteryLevel(0.59)).toBe("work")
    expect(masteryLevel(0.6)).toBe("getting")
    expect(masteryLevel(0.75)).toBe("secure")
  })

  it("words the hint and aria label from before and after", () => {
    expect(masteryView({ topic: "Vectors", before: 0.41, after: 0.63 })).toEqual({
      beforePct: 41, afterPct: 63, level: "getting", label: "Getting there",
      hint: { lead: "Vectors is now ", strong: "Getting there", tail: ". 12 percentage points from Secure." },
      aria: "Vectors went from 41% to 63%, now Getting there",
    })
    expect(masteryView({ topic: "Vectors", before: null, after: 0.5 })?.hint).toEqual({ lead: "", strong: "", tail: "Room to grow. Vectors is 10 percentage points from Getting there." })
    expect(masteryView({ topic: "Vectors", before: 0.7, after: 0.8 })?.hint).toEqual({ lead: "Vectors is ", strong: "Secure", tail: "." })
    expect(masteryView({ topic: "Vectors", before: null, after: 0.5 })?.aria).toBe("Vectors is at 50%, Work on")
    expect(masteryView(null)).toBeNull()
  })
})

describe("result screen", () => {
  it("not submitted and marking states come from the result alone", () => {
    expect(practiceResultScreen(result({ marked: false, submissionStatus: "in_progress", awardedMarks: null, maximumMarks: null, questions: [] }), undefined, "Mathematics").kind).toBe("not_submitted")
    expect(practiceResultScreen(result({ marked: false, submissionStatus: "submitted", awardedMarks: null, maximumMarks: null, questions: [] }), undefined, "Mathematics").kind).toBe("marking")
  })

  it("never shows an invented zero when marked but the marks are missing", () => {
    expect(practiceResultScreen(result({ marked: true, submissionStatus: "marked", awardedMarks: null }), undefined, "Mathematics").kind).toBe("marking")
    expect(practiceResultScreen(result({ marked: true, submissionStatus: "marked", maximumMarks: null }), undefined, "Mathematics").kind).toBe("marking")
  })

  it("marked with a target: marks back hero, gains, mastery, rows and Next", () => {
    const view = practiceResultScreen(result(), summary(), "Mathematics")
    if (view.kind !== "marked") throw new Error("expected marked")
    expect(view.hero).toEqual({ title: "7 of 9 back", sub: "You scored 7 of 13 on Vectors · best combo ×3", mood: "wink", awarded: 7, max: 13 })
    expect(view.gains).toEqual({ marks: { value: 7, label: "marks back" }, xp: 30, today: [1, 0, 0], todayLabel: "Today 1 of 3" })
    expect(view.mastery?.afterPct).toBe(63)
    expect(view.answers.map((r) => [r.position, r.title, r.mark, r.tone, r.sub])).toEqual([
      [1, "Parallel vectors", "1/1", "full", null],
      [2, "Vector proof", "1/4", "part", "Teacher will check this one"],
      [3, "Unknown topic", "0/2", "zero", "Left blank · +2 to win"],
    ])
    expect(view.primary).toEqual({
      type: "create",
      label: "Next: Algebra · +7 marks",
      request: { subjectCode: "0580", count: 6, topics: ["Algebra"], weakTopicsOnly: false, difficultyBands: [], source: null },
    })
    expect(view.again).toEqual({
      label: "Try Vectors again",
      request: { subjectCode: "0580", count: 6, topics: ["Vectors"], weakTopicsOnly: false, difficultyBands: [], source: null },
    })
  })

  it("without a target, without next topic, and before the summary loads", () => {
    const noTarget = practiceResultScreen(result(), summary({ marksToWin: null, marksBack: null, nextTopic: null, xpAwarded: 0, bestCombo: 1 }), "Mathematics")
    if (noTarget.kind !== "marked") throw new Error("expected marked")
    expect(noTarget.hero.title).toBe("7 of 13 marks")
    expect(noTarget.hero.sub).toBe("You scored 7 of 13 on Vectors")
    expect(noTarget.gains?.marks).toEqual({ value: 7, label: "marks" })
    expect(noTarget.gains?.xp).toBeNull()
    expect(noTarget.primary).toEqual({ type: "plan", label: "See your study plan", to: "/student/plan/0580" })

    const zero = practiceResultScreen(result({ awardedMarks: 0 }), summary({ marksBack: 0 }), "Mathematics")
    if (zero.kind !== "marked") throw new Error("expected marked")
    expect(zero.hero.title).toBe("Round one done")
    expect(zero.hero.mood).toBe("open")

    const early = practiceResultScreen(result(), undefined, "Mathematics")
    if (early.kind !== "marked") throw new Error("expected marked")
    expect(early.gains).toBeNull()
    expect(early.mastery).toBeNull()
    expect(early.again).toBeNull()
    expect(early.hero.sub).toBe("You scored 7 of 13 on Mathematics · Your summary is on its way.")
  })
})

describe("fix round 1", () => {
  function marked(r: PracticeResult, sm?: PracticeSummary) {
    const v = practiceResultScreen(r, sm, "Mathematics")
    if (v.kind !== "marked") throw new Error("expected marked")
    return v
  }

  it("part and zero rows frame lost marks as an opportunity", () => {
    const q = (over: object) => ({ questionRef: "q", position: 1, topic: "Algebra", totalMarks: 4, awardedMarks: 1, confidenceBand: "high" as const, confidenceScore: 1, markerSource: "deterministic" as const, needsTeacherReview: false, ...over })
    const v = marked(result({ questions: [q({}), q({ awardedMarks: 0, markerSource: "ai" }), q({ awardedMarks: 0, markerSource: "blank" }), q({ awardedMarks: 4 })] }))
    expect(v.answers.map((r) => r.sub)).toEqual(["+3 to win", "+4 to win", "Left blank · +4 to win", null])
  })

  it("a mastery drop reads calm", () => {
    const v = masteryView({ topic: "Vectors", before: 0.7, after: 0.55 })
    expect(v?.hint).toEqual({ lead: "", strong: "", tail: "Dipped a little. One more round puts it back." })
    expect(v?.aria).toBe("Vectors is at 55%, Work on, down from 70%")
  })

  it("back never exceeds the target", () => {
    const v = marked(result(), summary({ marksToWin: 9, marksBack: 12 }))
    expect(v.hero.title).toBe("9 of 9 back")
    expect(v.gains?.marks.value).toBe(9)
  })

  it("Round one done only when nothing was scored", () => {
    const scored = marked(result({ awardedMarks: 3 }), summary({ marksBack: 0 }))
    expect(scored.hero.title).toBe("3 of 13 marks")
    expect(scored.gains?.marks).toEqual({ value: 3, label: "marks" })
    expect(marked(result({ awardedMarks: 0 }), summary({ marksBack: 0 })).hero.title).toBe("Round one done")
    expect(marked(result({ awardedMarks: 0 }), summary({ marksBack: 0 })).gains?.marks).toEqual({ value: 0, label: "marks this round" })
  })

  it("full marks without a target gets its own headline, not a repeat of the sub line", () => {
    const v = marked(result({ awardedMarks: 13 }), summary({ marksToWin: null, marksBack: null }))
    expect(v.hero.title).toBe("Full marks")
    expect(v.hero.sub).toBe("You scored 13 of 13 on Vectors · best combo ×3")
  })

  it("mood: zero is open, 50% winks, 80% happy", () => {
    expect(marked(result({ awardedMarks: 0 })).hero.mood).toBe("open")
    expect(marked(result({ awardedMarks: 6, maximumMarks: 12 })).hero.mood).toBe("wink")
    expect(marked(result({ awardedMarks: 10, maximumMarks: 12 })).hero.mood).toBe("happy")
  })
})
