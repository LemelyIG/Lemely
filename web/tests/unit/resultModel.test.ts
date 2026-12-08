import { readFileSync } from "node:fs"
import { describe, expect, it } from "vitest"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import type { Result } from "@/lib/studentTypes"
import {
  binnyMoodFor,
  canSend,
  challengesLeft,
  confirmCopy,
  deltaLabel,
  gradeAriaLabel,
  gradeColour,
  gradeTier,
  firstPaperLabel,
  headerOnlyResult,
  heroLine,
  lostTotal,
  nextStep,
  paperMeta,
  practiceHref,
  questionLabel,
  REASON_MAX_CHARS,
  reasonCounter,
  reasonLength,
  resultLayout,
  scoreAriaLabel,
  sheetSubtitle,
  subjectTitle,
  topicFamily,
  UNKNOWN_GRADE_COLOUR,
  visibleRows,
  whyLine,
  winRows,
} from "@/portals/student/screens/result/resultModel"

function q(over: Partial<ResultQuestion> = {}): ResultQuestion {
  return {
    questionResultId: "qr-" + (over.questionId ?? "1"),
    questionId: "1",
    topic: "Algebra · simultaneous equations",
    awardedMarks: 2,
    maxMarks: 5,
    lostMarks: 3,
    confidence: 0.64,
    feedback: "Sign error in the constant",
    schemeText: "A1 needs the constant −4",
    hasCrop: true,
    markerScored: true,
    pendingTeacher: false,
    selfReviewable: false,
    challenge: null,
    canChallenge: true,
    challengeBlock: null,
    confirmChallenge: false,
    minReasonChars: 20,
    needsSchemeTick: false,
    ...over,
  }
}

function r(over: Partial<PaperResult> = {}): PaperResult {
  return {
    attemptId: "a1",
    viewer: "student",
    subjectCode: "0580",
    subjectName: "Mathematics",
    paperNumber: 4,
    paperVariant: 2,
    sessionLabel: "May/Jun 2025",
    awardedMarks: 61,
    maxMarks: 80,
    percentage: 76,
    grade: "B",
    gradeNote: null,
    boundaryEstimated: false,
    nextGrade: "A",
    marksToNextGrade: 4,
    deltaVsLast: 4,
    isFirstPaper: false,
    recordedAt: "2026-11-15T10:00:00Z",
    questions: [
      q({ questionId: "8", topic: "Density and units", lostMarks: 3, confidence: 0.58, feedback: "Unit missing in the final answer" }),
      q({ questionId: "4(b)", lostMarks: 3, confidence: 0.64 }),
      q({ questionId: "7", topic: "Geometry · area", lostMarks: 3, confidence: 0.82, schemeText: null, confirmChallenge: true, minReasonChars: 40, needsSchemeTick: true }),
      q({ questionId: "1", lostMarks: 0, awardedMarks: 3, maxMarks: 3, canChallenge: false, challengeBlock: "no_loss" }),
    ],
    challengeLimit: 3,
    challengesUsed: 0,
    reviewer: { teacherName: "Ms. Hanna", className: "10B" },
    ...over,
  }
}

describe("grade copy and Binny", () => {
  it("maps grades to tiers and moods", () => {
    expect(["A*", "A", "B", "C", "D", "E", "U", null].map(gradeTier)).toEqual(["a", "a", "b", "c", "d", "d", "d", "d"])
    expect(["A*", "A", "B", "C", "D", "U"].map(binnyMoodFor)).toEqual(["happy", "happy", "wink", "open", "sad", "sad"])
    expect([null, ""].map(binnyMoodFor)).toEqual(["thinking", "thinking"])
  })

  it("writes the mock's lines and uses the real gap", () => {
    expect(heroLine(r())).toBe("Solid B. 4 marks to an A.")
    expect(heroLine(r({ grade: "B", marksToNextGrade: 1 }))).toBe("Solid B. 1 mark to an A.")
    expect(heroLine(r({ grade: "B", marksToNextGrade: null }))).toBe("Solid B.")
    expect(heroLine(r({ grade: "A", nextGrade: "A*", marksToNextGrade: 3 }))).toBe("An A. 3 marks from an A*.")
    expect(heroLine(r({ grade: "A", marksToNextGrade: null }))).toBe("An A")
    expect(heroLine(r({ grade: "A*", nextGrade: null }))).toBe("An A*. Your examiner would be proud. Probably.")
    expect(heroLine(r({ grade: "C" }))).toBe("A C, and a clear route up.")
    expect(heroLine(r({ grade: "D" }))).toBe("Tough one. Here is exactly where the marks are.")
    expect(heroLine(r({ grade: "U" }))).toBe("Not this time. Every lost mark shows you what to practise.")
    expect(heroLine(r({ grade: null }))).toBe("Here is where the marks are.")
  })

  it("labels the delta with a real minus sign", () => {
    expect(deltaLabel(4)).toBe("+4 vs last paper")
    expect(deltaLabel(-3)).toBe("−3 vs last paper")
    expect(deltaLabel(0)).toBe("Same as last paper")
    expect(deltaLabel(null)).toBeNull()
  })
})

/* WCAG contrast of white over an `oklch(L C h)` literal (OKLab to linear sRGB, clipped). */
function whiteContrastOver(oklch: string): number {
  const m = /^oklch\(([\d.]+) ([\d.]+) ([\d.]+)\)$/.exec(oklch)
  if (!m) throw new Error(`not an oklch literal: ${oklch}`)
  const [L, C, hue] = [Number(m[1]), Number(m[2]), (Number(m[3]) * Math.PI) / 180]
  const a = C * Math.cos(hue)
  const b = C * Math.sin(hue)
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
  const mm = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3
  const clip = (v: number) => Math.min(1, Math.max(0, v))
  const red = clip(4.0767416621 * l - 3.3077115913 * mm + 0.2309699292 * s)
  const green = clip(-1.2684380046 * l + 2.6097574011 * mm - 0.3413193965 * s)
  const blue = clip(-0.0041960863 * l - 0.7034186147 * mm + 1.707614701 * s)
  const luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
  return 1.05 / (luminance + 0.05)
}

describe("gradeColour", () => {
  it("colours every grade on the scale from the grade tokens, never gold", () => {
    expect(["A*", "A", "B", "C", "D", "E", "F", "G", "U"].map(gradeColour)).toEqual([
      "var(--grade-a-star)", "var(--grade-a)", "var(--grade-b)", "var(--grade-c)", "var(--grade-d)",
      "var(--grade-e)", "var(--grade-f)", "var(--grade-g)", "var(--grade-u)",
    ])
  })

  it("reads a grade as the shared helper does: lower case and stray spaces still find the scale", () => {
    expect(gradeColour("b")).toBe("var(--grade-b)")
    expect(gradeColour(" a* ")).toBe("var(--grade-a-star)")
    expect(gradeColour("u")).toBe("var(--grade-u)")
  })

  it("gives a missing or unknown grade the dark fallback, not the pale outline", () => {
    for (const grade of [null, "", "  ", "Z", "A+", "pass"]) {
      expect(gradeColour(grade), String(grade)).toBe(UNKNOWN_GRADE_COLOUR)
    }
  })

  it("keeps white text on the fallback at 4.5:1 or better, in light and dark alike", () => {
    expect(UNKNOWN_GRADE_COLOUR).toBe("var(--grade-unknown)")
    const css = readFileSync(new URL("../../src/index.css", import.meta.url), "utf8")
    const light = /--grade-unknown:\s*(oklch\([^)]*\));/.exec(css)
    expect(light, "--grade-unknown is declared in index.css").not.toBeNull()
    expect(whiteContrastOver(light![1])).toBeGreaterThanOrEqual(4.5)
    // the grade scale does not flip in dark mode, so no dark (or other) block may redefine the token
    expect(css.match(/--grade-unknown:/g)).toHaveLength(1)
    // the contrast helper itself: the old fallback (the pale outline) must read as failing
    expect(whiteContrastOver("oklch(0.87 0.012 240)")).toBeLessThan(2)
  })
})

describe("identity and accessible labels", () => {
  it("builds the title and the meta line from what is known", () => {
    expect(subjectTitle(r())).toBe("Mathematics")
    expect(subjectTitle(r({ subjectName: null }))).toBe("0580")
    expect(subjectTitle(r({ subjectName: null, subjectCode: null }))).toBe("Your paper")
    expect(paperMeta(r())).toBe("0580/42 · Paper 4 · May/Jun 2025")
    expect(paperMeta(r({ sessionLabel: null, paperVariant: null }))).toBe("Paper 4")
  })

  it("keeps the labels the e2e suite reads", () => {
    expect(scoreAriaLabel(r())).toBe("61 out of 80 marks, 76 percent")
    expect(gradeAriaLabel("B")).toBe("Predicted grade B")
  })
})

describe("layout", () => {
  it("picks one layout, most specific first", () => {
    expect(resultLayout(r())).toBe("full")
    expect(resultLayout(r({ isFirstPaper: true }))).toBe("first_paper")
    expect(resultLayout(r({ awardedMarks: 80, isFirstPaper: true }))).toBe("full_marks")
    expect(resultLayout(r({ questions: [] }))).toBe("no_detail")
    expect(resultLayout(r({ questions: [q({ lostMarks: 0 })] }))).toBe("no_detail")
    expect(resultLayout(r({ isFirstPaper: true, questions: [q({ lostMarks: 0 })] }))).toBe("no_detail")
    expect(lostTotal(r())).toBe(19)
  })
})

describe("rows", () => {
  it("lists losses only, biggest first, least sure first on a tie", () => {
    // `questionId` on a row is the display label ("Q8"): the title, the next-step
    // headline, the confirm copy and the crop's accessible label all read it.
    expect(winRows(r()).map((row) => row.questionId)).toEqual(["Q8", "Q4(b)", "Q7"])
  })

  it("labels questions, topics and reasons", () => {
    expect(questionLabel("8")).toBe("Q8")
    expect(questionLabel("Q2(b)")).toBe("Q2(b)")
    expect(topicFamily("Algebra · simultaneous equations")).toBe("Algebra")
    expect(topicFamily(null)).toBeNull()
    expect(whyLine(q({ feedback: null, markerScored: false }))).toBe("Not marked")
    expect(whyLine(q({ feedback: null }))).toBe("Marks lost here")
    expect(practiceHref("0580", "Geometry · area")).toBe("/student/practice/0580?topic=Geometry%20%C2%B7%20area")
    expect(practiceHref(null, "x")).toBeNull()
  })

  it("shows scheme wording only when the server sent it", () => {
    const [eight, , seven] = winRows(r())
    expect(eight.showScheme).toBe(true)
    expect(seven.showScheme).toBe(false)
  })

  it("turns the server's challenge state into one action", () => {
    const rows = (over: Partial<ResultQuestion>) => winRows(r({ questions: [q(over)] }))[0].action
    expect(rows({})).toEqual({ kind: "challenge", confirm: false, minChars: 20, needsTick: false })
    expect(rows({ canChallenge: false, challengeBlock: "already_sent", challenge: { state: "open", sentAt: "x" } })).toEqual({ kind: "sent" })
    expect(rows({ canChallenge: false, challengeBlock: "already_sent", challenge: { state: "kept", sentAt: "x" } })).toEqual({ kind: "kept" })
    expect(rows({ canChallenge: false, challengeBlock: "already_sent", challenge: { state: "changed", sentAt: "x" } })).toEqual({ kind: "changed" })
    expect(rows({ canChallenge: false, challengeBlock: "pending_teacher", pendingTeacher: true })).toEqual({ kind: "teacher_checking" })
    expect(rows({ canChallenge: false, challengeBlock: "limit" })).toEqual({ kind: "no_challenges_left" })
    expect(rows({ canChallenge: false, challengeBlock: "no_reviewer" })).toEqual({ kind: "join_class" })
    expect(winRows(r({ viewer: "parent", questions: [q({ canChallenge: false })] }))[0].action).toEqual({ kind: "none" })
  })

  it("folds after six rows", () => {
    const many = r({ questions: Array.from({ length: 8 }, (_, i) => q({ questionId: String(i + 1) })) })
    const rows = winRows(many)
    expect(visibleRows(rows, false)).toEqual({ shown: rows.slice(0, 6), hasMore: true })
    expect(visibleRows(rows, true)).toEqual({ shown: rows, hasMore: false })
  })
})

describe("next step", () => {
  it("names the top two answers, their topics and the share of lost marks", () => {
    const step = nextStep(r(), winRows(r()))
    expect(step).toEqual({
      headline: "Win back Q8 and Q4(b) with a 10-minute density and units and algebra set.",
      body: "Those two answers hold 6 of your 19 lost marks.",
      primary: { label: "Practise density and units", href: "/student/practice/0580?topic=Density%20and%20units" },
      studyPlanHref: "/student/plan/0580",
      scanHref: "/student/correct",
    })
  })

  it("says full marks when the two answers are everything", () => {
    const small = r({ awardedMarks: 74, questions: [q({ questionId: "8", lostMarks: 3 }), q({ questionId: "4", lostMarks: 3 })] })
    expect(nextStep(small, winRows(small))?.body).toBe("Win those two back for full marks.")
  })

  it("speaks of one answer when there is one", () => {
    const one = r({ awardedMarks: 77, questions: [q({ questionId: "8", topic: null, lostMarks: 3 })] })
    expect(nextStep(one, winRows(one))).toMatchObject({
      headline: "Win back Q8 with a 5-minute set.",
      body: "Win that one back for full marks.",
      primary: { label: "Practise these" },
    })
  })

  it("does not offer student navigation to a parent", () => {
    const parent = r({ viewer: "parent" })
    expect(nextStep(parent, winRows(parent))).toBeNull()
  })

  it("is absent without losses", () => {
    expect(nextStep(r({ awardedMarks: 80 }), [])).toBeNull()
  })
})

describe("challenge copy and the send gate", () => {
  it("names the teacher and what is left", () => {
    expect(challengesLeft(r({ challengesUsed: 1 }))).toBe(2)
    expect(sheetSubtitle(r({ challengesUsed: 1 }))).toBe("Goes to Ms. Hanna (10B). 2 of 3 challenges left on this paper.")
    expect(sheetSubtitle(r({ reviewer: null }))).toBe("3 of 3 challenges left on this paper.")
  })

  it("confirms with the marker's confidence", () => {
    const row = winRows(r())[2]
    expect(confirmCopy(row, r())).toEqual({
      title: "Sure about Q7?",
      body: "Lemely was 82% sure on this one. You get 3 challenges per paper.",
    })
  })

  it("counts toward the minimum, then toward the limit, and gates on the tick", () => {
    expect(reasonCounter(12, 40)).toBe("12/40 min")
    expect(reasonCounter(39, 40)).toBe("39/40 min")
    expect(reasonCounter(40, 40)).toBe("40/1000")
    expect(reasonCounter(55, 40)).toBe("55/1000")
    expect(canSend(39, 40, false, false)).toBe(false)
    expect(canSend(40, 40, true, false)).toBe(false)
    expect(canSend(40, 40, true, true)).toBe(true)
    expect(canSend(20, 20, false, false)).toBe(true)
  })
})

describe("the reason's upper limit (the API refuses more than 1000 characters with a 422)", () => {
  it("is the server's limit", () => {
    expect(REASON_MAX_CHARS).toBe(1000)
  })

  it("send is on at exactly the limit and off one character over, either side of the minimum", () => {
    expect(canSend(1000, 20, false, false)).toBe(true)
    expect(canSend(1001, 20, false, false)).toBe(false)
    expect(canSend(1000, 40, true, true)).toBe(true)
    expect(canSend(1001, 40, true, true)).toBe(false)
    expect(canSend(19, 20, false, false)).toBe(false)
    expect(canSend(20, 20, false, false)).toBe(true)
  })

  it("the counter shows the limit once the minimum is met, and says how far over", () => {
    expect(reasonCounter(1000, 20)).toBe("1000/1000")
    expect(reasonCounter(1001, 20)).toBe("1001/1000 · 1 over")
    expect(reasonCounter(1250, 20)).toBe("1250/1000 · 250 over")
  })

  it("counts what the server counts: characters of the trimmed text, not UTF-16 units", () => {
    expect(reasonLength("  twelve chars  ")).toBe(12)
    expect(reasonLength("")).toBe(0)
    expect(reasonLength("😀".repeat(600))).toBe(600)
    expect("😀".repeat(600).length).toBe(1200)
    expect(canSend(reasonLength("😀".repeat(600)), 20, false, false)).toBe(true)
  })
})

describe("headerOnlyResult", () => {
  it("turns a file-store or live record into a no-detail result", () => {
    const res = {
      code: "0580", paper: "Paper 2 - Variant 1", session: "May/June 2024", markerLabel: "", headline: "",
      summary: "", awarded: 3, max: 5, pct: 60, grade: "C", boundaryYear: "2024", railLeft: 60, railFoot: "",
      railNote: "", theory: [], integrity: [], provenance: "", attemptId: null,
    } satisfies Result
    const out = headerOnlyResult(res)
    expect(out).toMatchObject({ subjectCode: "0580", awardedMarks: 3, maxMarks: 5, percentage: 60, grade: "C", questions: [], viewer: "student" })
    expect(resultLayout(out)).toBe("no_detail")
    expect(paperMeta(out)).toBe("May/June 2024")
  })
})

describe("a parent reads the page in the third person", () => {
  const parent = (over: Partial<PaperResult> = {}) => r({ viewer: "parent", ...over })
  const second = /\b(you|your|yours|yourself)\b/i

  it("has no you or your in the grade line, the first-paper chip or the title fallback", () => {
    const lines = [
      ...["A*", "A", "B", "C", "U", "D", "", null].map((grade) => heroLine(parent({ grade }))),
      firstPaperLabel(parent()),
      subjectTitle(parent({ subjectName: null, subjectCode: null })),
    ]
    for (const line of lines) expect(line).not.toMatch(second)
  })

  it("keeps the student's own wording for the student", () => {
    expect(heroLine(r({ grade: "A*" }))).toContain("Your examiner")
    expect(firstPaperLabel(r())).toBe("Your first paper")
  })
})
