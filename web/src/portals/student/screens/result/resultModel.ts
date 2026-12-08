import type { BinnyMood } from "@/components/redesign"
import { gradeColorVar } from "@/components/redesign/grades"
import type { PaperResult, ResultQuestion } from "@/lib/paperResultTypes"
import type { Result } from "@/lib/studentTypes"

/*
 * The S1 view model (lane L7). Every decision the result screen makes lives
 * here: which layout, which copy, which Binny mood, which action a row offers.
 * Components render what this returns and decide nothing. The server decides the
 * 0.70 confidence line; this module only reads its per-question verdict.
 */

export const SHOWN_ROWS = 6
export const BOUNDARY_ESTIMATED_LINE = "Grade estimated from past boundaries."
export const firstPaperChip = "Your first paper"
/** A parent reads the same page in the third person: no "you" or "your" on it. */
export const parentFirstPaperChip = "First paper"
export const firstPaperLabel = (r: PaperResult): string => (r.viewer === "student" ? firstPaperChip : parentFirstPaperChip)
export const fullMarksChip = "Full marks"

export type GradeTier = "a" | "b" | "c" | "d"
export type ResultLayout = "full" | "first_paper" | "full_marks" | "no_detail"

export type RowAction =
  | { kind: "challenge"; confirm: boolean; minChars: number; needsTick: boolean }
  | { kind: "sent" }
  | { kind: "kept" }
  | { kind: "changed" }
  | { kind: "teacher_checking" }
  | { kind: "no_challenges_left" }
  | { kind: "join_class" }
  | { kind: "none" }

export interface WinRow {
  id: string
  questionId: string
  title: string
  why: string
  lost: number
  confidence: number
  schemeText: string | null
  showScheme: boolean
  hasCrop: boolean
  topic: string | null
  practiceLabel: string | null
  practiceHref: string | null
  selfReviewable: boolean
  action: RowAction
}

export interface NextStep {
  headline: string
  body: string
  primary: { label: string; href: string | null }
  studyPlanHref: string | null
  scanHref: string
}

export function gradeTier(grade: string | null): GradeTier {
  if (grade === "A*" || grade === "A") return "a"
  if (grade === "B") return "b"
  if (grade === "C") return "c"
  return "d"
}

/**
 * What the grade chip sits on when the grade is missing or not on the scale. White text goes over it,
 * so it has to be dark (about 9:1); the pale outline the shared helper falls back to is 1.5:1. The token
 * lives beside the grade scale in index.css and, like the scale, does not flip in dark mode.
 */
export const UNKNOWN_GRADE_COLOUR = "var(--grade-unknown)"

/**
 * The grade scale's own colour, via the shared helper (it trims and upper-cases, so " a* " finds A*).
 * Gold is never a grade colour. The helper's own fallback is a pale outline, so an unknown grade is
 * spotted by matching its answer for a grade that cannot exist, and swapped for a dark colour.
 */
export function gradeColour(grade: string | null): string {
  if (!grade) return UNKNOWN_GRADE_COLOUR
  const colour = gradeColorVar(grade)
  return colour === gradeColorVar("") ? UNKNOWN_GRADE_COLOUR : colour
}

export function binnyMoodFor(grade: string | null): BinnyMood {
  if (!grade) return "thinking"
  return ({ a: "happy", b: "wink", c: "open", d: "sad" } as const)[gradeTier(grade)]
}

const marks = (n: number) => (n === 1 ? "mark" : "marks")

export function heroLine(r: PaperResult): string {
  const n = r.marksToNextGrade
  const gap = n !== null && n > 0 && r.nextGrade ? n : null
  switch (r.grade) {
    case "A*":
      return r.viewer === "student" ? "An A*. Your examiner would be proud. Probably." : "An A*."
    case "A":
      return gap !== null ? `An A. ${gap} ${marks(gap)} from an ${r.nextGrade}.` : "An A"
    case "B":
      return gap !== null ? `Solid B. ${gap} ${marks(gap)} to an ${r.nextGrade}.` : "Solid B."
    case "C":
      return "A C, and a clear route up."
    case "U":
      return r.viewer === "student"
        ? "Not this time. Every lost mark shows you what to practise."
        : "Not this time. Every lost mark shows what to practise."
    case null:
    case "":
      return "Here is where the marks are."
    default:
      return "Tough one. Here is exactly where the marks are."
  }
}

export function deltaLabel(delta: number | null): string | null {
  if (delta === null) return null
  if (delta === 0) return "Same as last paper"
  return delta > 0 ? `+${delta} vs last paper` : `−${Math.abs(delta)} vs last paper`
}

export function subjectTitle(r: PaperResult): string {
  return r.subjectName ?? r.subjectCode ?? (r.viewer === "student" ? "Your paper" : "This paper")
}

export function paperMeta(r: PaperResult): string {
  const parts: string[] = []
  if (r.subjectCode && r.paperNumber !== null && r.paperVariant !== null) {
    parts.push(`${r.subjectCode}/${r.paperNumber}${r.paperVariant}`)
  }
  if (r.paperNumber !== null) parts.push(`Paper ${r.paperNumber}`)
  if (r.sessionLabel) parts.push(r.sessionLabel)
  return parts.join(" · ")
}

export function scoreAriaLabel(r: PaperResult): string {
  return `${r.awardedMarks} out of ${r.maxMarks} marks, ${r.percentage} percent`
}

export function gradeAriaLabel(grade: string): string {
  return `Predicted grade ${grade}`
}

export function lostTotal(r: PaperResult): number {
  return Math.max(r.maxMarks - r.awardedMarks, 0)
}

export function resultLayout(r: PaperResult): ResultLayout {
  if (r.questions.length === 0) return "no_detail"
  if (lostTotal(r) === 0) return "full_marks"
  if (!r.questions.some((q) => q.lostMarks > 0)) return "no_detail"
  if (r.isFirstPaper) return "first_paper"
  return "full"
}

export function questionLabel(id: string): string {
  return /^q/i.test(id) ? id : `Q${id}`
}

export function topicFamily(topic: string | null): string | null {
  if (!topic) return null
  return topic.split(" · ")[0].trim() || null
}

export function whyLine(q: ResultQuestion): string {
  if (q.feedback) return q.feedback
  return q.markerScored ? "Marks lost here" : "Not marked"
}

export function practiceHref(subjectCode: string | null, topic: string | null): string | null {
  if (!subjectCode || !topic) return null
  return `/student/practice/${subjectCode}?topic=${encodeURIComponent(topic)}`
}

function actionFor(q: ResultQuestion, r: PaperResult): RowAction {
  if (r.viewer !== "student") return { kind: "none" }
  if (q.canChallenge) {
    return { kind: "challenge", confirm: q.confirmChallenge, minChars: q.minReasonChars, needsTick: q.needsSchemeTick }
  }
  if (q.challenge) return { kind: q.challenge.state === "open" ? "sent" : q.challenge.state }
  switch (q.challengeBlock) {
    case "pending_teacher":
      return { kind: "teacher_checking" }
    case "limit":
      return { kind: "no_challenges_left" }
    case "no_reviewer":
      return { kind: "join_class" }
    default:
      return { kind: "none" }
  }
}

export function winRows(r: PaperResult): WinRow[] {
  return r.questions
    .map((q, order) => ({ q, order }))
    .filter(({ q }) => q.lostMarks > 0)
    .sort((a, b) => b.q.lostMarks - a.q.lostMarks || a.q.confidence - b.q.confidence || a.order - b.order)
    .map(({ q }) => {
      const family = topicFamily(q.topic)
      return {
        id: q.questionResultId,
        questionId: questionLabel(q.questionId),
        title: q.topic ? `${questionLabel(q.questionId)} · ${q.topic}` : questionLabel(q.questionId),
        why: whyLine(q),
        lost: q.lostMarks,
        confidence: q.confidence,
        schemeText: q.schemeText,
        showScheme: q.schemeText !== null,
        hasCrop: q.hasCrop,
        topic: q.topic,
        practiceLabel: family ? `Practise ${family}` : null,
        practiceHref: r.viewer === "student" ? practiceHref(r.subjectCode, q.topic) : null,
        selfReviewable: q.selfReviewable,
        action: actionFor(q, r),
      }
    })
}

export function visibleRows(rows: WinRow[], expanded: boolean): { shown: WinRow[]; hasMore: boolean } {
  if (expanded || rows.length <= SHOWN_ROWS) return { shown: rows, hasMore: false }
  return { shown: rows.slice(0, SHOWN_ROWS), hasMore: true }
}

const joinAnd = (items: string[]) => items.join(" and ")

export function nextStep(r: PaperResult, rows: WinRow[]): NextStep | null {
  if (r.viewer !== "student" || rows.length === 0) return null
  const top = rows.slice(0, 2)
  const families = [
    ...new Set(top.map((row) => topicFamily(row.topic)?.toLowerCase()).filter((f): f is string => !!f)),
  ]
  const minutes = 5 * top.length
  const what = families.length > 0 ? `${joinAnd(families)} set` : "set"
  const held = top.reduce((sum, row) => sum + row.lost, 0)
  const total = lostTotal(r)
  const one = top.length === 1
  const body =
    held >= total
      ? one
        ? "Win that one back for full marks."
        : "Win those two back for full marks."
      : one
        ? `That answer holds ${held} of your ${total} lost marks.`
        : `Those two answers hold ${held} of your ${total} lost marks.`
  return {
    headline: `Win back ${joinAnd(top.map((row) => row.questionId))} with a ${minutes}-minute ${what}.`,
    body,
    primary: {
      label: families[0] ? `Practise ${families[0]}` : "Practise these",
      href: practiceHref(r.subjectCode, top[0].topic) ?? (r.subjectCode ? `/student/practice/${r.subjectCode}` : null),
    },
    studyPlanHref: r.subjectCode ? `/student/plan/${r.subjectCode}` : null,
    scanHref: "/student/correct",
  }
}

export function challengesLeft(r: PaperResult): number {
  return Math.max(r.challengeLimit - r.challengesUsed, 0)
}

export function sheetSubtitle(r: PaperResult): string {
  const left = `${challengesLeft(r)} of ${r.challengeLimit} challenges left on this paper.`
  return r.reviewer ? `Goes to ${r.reviewer.teacherName} (${r.reviewer.className}). ${left}` : left
}

export function confirmCopy(row: WinRow, r: PaperResult): { title: string; body: string } {
  return {
    title: `Sure about ${row.questionId}?`,
    body: `Lemely was ${Math.round(row.confidence * 100)}% sure on this one. You get ${r.challengeLimit} challenges per paper.`,
  }
}

/** The most the API takes in a challenge's reason (`REASON_MAX_CHARS`); more is refused with a 422. */
export const REASON_MAX_CHARS = 1000

/** The reason as the server counts it: characters (not UTF-16 units) of the trimmed text, which is what is sent. */
export function reasonLength(text: string): number {
  return [...text.trim()].length
}

/** Below the minimum it counts toward it; from there on it counts toward the limit, and says how far past it. */
export function reasonCounter(length: number, min: number, max: number = REASON_MAX_CHARS): string {
  if (length < min) return `${length}/${min} min`
  return length > max ? `${length}/${max} · ${length - max} over` : `${length}/${max}`
}

export function canSend(length: number, min: number, needsTick: boolean, ticked: boolean, max: number = REASON_MAX_CHARS): boolean {
  return length >= min && length <= max && (!needsTick || ticked)
}

/** Keep-list K4/K5: the old header DTO (file-store record, or a gated 404) as a no-detail result. */
export function headerOnlyResult(res: Result): PaperResult {
  return {
    attemptId: res.attemptId ?? "",
    viewer: "student",
    subjectCode: res.code || null,
    subjectName: null,
    paperNumber: null,
    paperVariant: null,
    sessionLabel: res.session || null,
    awardedMarks: res.awarded,
    maxMarks: res.max,
    percentage: res.pct,
    grade: res.grade || null,
    gradeNote: null,
    boundaryEstimated: false,
    nextGrade: null,
    marksToNextGrade: null,
    deltaVsLast: null,
    isFirstPaper: false,
    recordedAt: "",
    questions: [],
    challengeLimit: 3,
    challengesUsed: 0,
    reviewer: null,
  }
}
