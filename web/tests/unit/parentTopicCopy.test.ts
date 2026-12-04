import { afterEach, describe, expect, it } from "vitest"
import type { ParentTopic, TopicDoing } from "@/lib/parentTypes"
import {
  doingLines,
  dueWords,
  monthLabel,
  practiceLine,
  rankRows,
  rowDoing,
  subjectTone,
  timesWord,
  topicKey,
} from "@/portals/parent/screens/model/topicCopy"

const NOW = new Date(2026, 10, 18, 12) // Wednesday 18 Nov 2026, local time
const NONE: TopicDoing = {
  practisedThisWeek: 0,
  practiceAwarded: 0,
  practiceMaximum: 0,
  inPlanThisWeek: false,
  flashcardsDue: 0,
  assignment: null,
}

function topic(over: Partial<ParentTopic> = {}): ParentTopic {
  return {
    subjectCode: "0580",
    subjectName: "Maths",
    topic: "Vectors",
    lostMarks: 9,
    basisPapers: 3,
    trend: "worse",
    papers: [],
    doing: NONE,
    ...over,
  }
}

describe("monthLabel", () => {
  it("names the month in three letters", () => {
    expect(monthLabel(new Date(2026, 3, 9).toISOString())).toBe("Apr")
    expect(monthLabel("not a date")).toBe("")
  })
})

describe("timesWord", () => {
  it("reads once, twice, then a count", () => {
    expect([timesWord(1), timesWord(2), timesWord(5)]).toEqual(["once", "twice", "5 times"])
  })
})

describe("dueWords", () => {
  it("speaks of today, tomorrow, a weekday this week, then a date", () => {
    expect(dueWords(new Date(2026, 10, 18, 20).toISOString(), NOW)).toBe("due today")
    expect(dueWords(new Date(2026, 10, 19, 9).toISOString(), NOW)).toBe("due tomorrow")
    expect(dueWords(new Date(2026, 10, 20, 9).toISOString(), NOW)).toBe("due Friday")
    expect(dueWords(new Date(2026, 11, 2, 9).toISOString(), NOW)).toBe("due 2 Dec")
    expect(dueWords(new Date(2026, 10, 16, 9).toISOString(), NOW)).toBe("was due 16 Nov")
    expect(dueWords(null, NOW)).toBeNull()
  })
  it("switches from a weekday to a date at seven days", () => {
    expect(dueWords(new Date(2026, 10, 24, 9).toISOString(), NOW)).toBe("due Tuesday")
    expect(dueWords(new Date(2026, 10, 25, 9).toISOString(), NOW)).toBe("due 25 Nov")
  })
  describe("across a clock change", () => {
    const tz = process.env.TZ
    afterEach(() => {
      if (tz === undefined) delete process.env.TZ
      else process.env.TZ = tz
    })
    it("counts calendar days, not 24 hour blocks", () => {
      process.env.TZ = "America/New_York" // clocks go forward on 8 Mar 2026
      const now = new Date(2026, 2, 7, 23)
      expect(dueWords(new Date(2026, 2, 8, 9).toISOString(), now)).toBe("due tomorrow")
      expect(dueWords(new Date(2026, 2, 9, 0, 30).toISOString(), now)).toBe("due Monday")
      expect(dueWords(new Date(2026, 2, 13, 9).toISOString(), now)).toBe("due Friday")
      expect(dueWords(new Date(2026, 2, 14, 9).toISOString(), now)).toBe("due 14 Mar")
    })
  })
})

describe("practiceLine", () => {
  const doing = { ...NONE, practisedThisWeek: 2, practiceAwarded: 7, practiceMaximum: 9 }
  it("adds marks back only when asked", () => {
    expect(practiceLine(doing, false)).toBe("Practised twice in the past seven days")
    expect(practiceLine(doing, true)).toBe("Practised twice in the past seven days · 7 of 9 marks won back")
    expect(practiceLine(NONE, true)).toBeNull()
  })
})

describe("rowDoing", () => {
  it("prefers practice, then plan, then cards, then the assignment's due date", () => {
    expect(rowDoing({ ...NONE, practisedThisWeek: 1, inPlanThisWeek: true })).toBe(
      "Practised once in the past seven days",
    )
    expect(rowDoing({ ...NONE, inPlanThisWeek: true, flashcardsDue: 3 })).toBe("In this week’s plan")
    expect(rowDoing({ ...NONE, flashcardsDue: 1 })).toBe("1 flashcard due")
    expect(rowDoing({ ...NONE, flashcardsDue: 12 })).toBe("12 flashcards due")
    expect(rowDoing({ ...NONE, assignment: { teacherName: "Ms Adel", dueAt: null } })).toBe(
      "Set by their teacher",
    )
    expect(rowDoing(NONE)).toBe("Not started yet")
  })
  it("says the teacher set the work, with the due date", () => {
    const set = (d: Date) => ({ ...NONE, assignment: { teacherName: "Ms Adel", dueAt: d.toISOString() } })
    expect(rowDoing(set(new Date(2026, 10, 20, 9)), NOW)).toBe("Set by their teacher · due Friday")
    expect(rowDoing(set(new Date(2026, 10, 16, 9)), NOW)).toBe(
      "Set by their teacher · was due 16 Nov",
    )
  })
})

describe("doingLines", () => {
  it("lists every signal, the assignment last with teacher and due date", () => {
    const lines = doingLines(
      {
        ...NONE,
        practisedThisWeek: 2,
        practiceAwarded: 7,
        practiceMaximum: 9,
        inPlanThisWeek: true,
        flashcardsDue: 4,
        assignment: { teacherName: "Ms Adel", dueAt: new Date(2026, 10, 20, 9).toISOString() },
      },
      "Vectors",
      NOW,
    )
    expect(lines).toEqual([
      { kind: "practice", text: "Practised twice in the past seven days · 7 of 9 marks won back" },
      { kind: "plan", text: "In this week’s plan" },
      { kind: "flashcards", text: "4 flashcards due" },
      { kind: "assigned", text: "Ms Adel set Vectors practice, due Friday" },
    ])
  })
  it("falls back to their teacher when the name is unknown", () => {
    expect(
      doingLines({ ...NONE, assignment: { teacherName: null, dueAt: null } }, "Waves", NOW),
    ).toEqual([{ kind: "assigned", text: "Their teacher set Waves practice" }])
  })
  it("is empty when nothing is happening", () => {
    expect(doingLines(NONE, "Waves", NOW)).toEqual([])
  })
})

describe("rankRows", () => {
  const topics = [
    topic({ topic: "Vectors", lostMarks: 9, doing: { ...NONE, assignment: { teacherName: null, dueAt: null } } }),
    topic({ topic: "Algebra", lostMarks: 3, trend: "better" }),
    topic({ topic: "Waves", subjectCode: "0625", subjectName: "Physics", lostMarks: 2 }),
  ]
  it("keeps backend order, ranks from 1, scales bars to the top row", () => {
    const rows = rankRows(topics, { withSubject: false, withBar: true, limit: 2 })
    expect(rows.map((r) => [r.rank, r.title, r.marksLost, r.bar, r.assigned])).toEqual([
      [1, "Vectors", 9, 1, true],
      [2, "Algebra", 3, 3 / 9, false],
    ])
    expect(rows[1].sub).toBe("Not started yet")
  })
  it("prefixes the subject when the list spans subjects and omits bars", () => {
    const rows = rankRows(topics, { withSubject: true, withBar: false })
    expect(rows[2].sub).toBe("Physics · Not started yet")
    expect(rows[2].bar).toBeUndefined()
    expect(rows[2].key).toBe(topicKey(topics[2]))
  })
})

describe("subjectTone", () => {
  it("cycles three token tones", () => {
    expect([0, 1, 2, 3].map(subjectTone)).toEqual(["bg-grade-a", "bg-primary", "bg-tertiary", "bg-grade-a"])
  })
})
