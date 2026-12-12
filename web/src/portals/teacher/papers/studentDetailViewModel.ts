// web/src/portals/teacher/papers/studentDetailViewModel.ts
/* Decisions for the redesigned StudentDetail (L8, frames S4/T_S4/M_student/Z_student_*). */
import { gradeRank, widestVocabularyFor } from "@/lib/grades"
import type { StudentDetail } from "@/lib/teacherTypes"

/** The vocabularies `/api/reference` serves (`useReference().data?.targetGradeVocabularies`). */
export type GradeVocabularies = readonly { subjectCode: string; grades: readonly string[] }[]

export const SESSION_SHORT: Record<string, string> = {
  "May/June": "May/Jun",
  "Oct/Nov": "Oct/Nov",
  "Feb/Mar": "Feb/Mar",
  Specimen: "Specimen",
  January: "Jan",
}

export type StudentDetailState = "empty" | "sparse" | "normal"
export function studentDetailState(s: StudentDetail): StudentDetailState {
  if (s.attempts.length === 0) return "empty"
  return s.attempts.length === 1 ? "sparse" : "normal"
}

const subjectName = (s: StudentDetail["subjects"][number]) => s.subjectName ?? s.subjectCode

export function headerSub(s: StudentDetail, activeSummary: string): string {
  const names = s.subjects.map(subjectName)
  return names.length ? `${names.join(", ")} · ${activeSummary}` : activeSummary
}

export interface SubjectRowModel {
  code: string
  name: string
  grade: string
  line: string
}
/** `vocabularies` is empty while `/api/reference` loads, so a movement reads as steady rather than guessed. */
export function subjectRows(s: StudentDetail, vocabularies: GradeVocabularies = []): SubjectRowModel[] {
  return s.subjects.map((sub) => {
    let line: string
    if (sub.paperCount <= 0) line = "no papers yet"
    else if (sub.paperCount === 1 || !sub.previousGrade) line = `from ${sub.paperCount} paper${sub.paperCount === 1 ? "" : "s"}`
    else {
      const ladder = widestVocabularyFor(vocabularies, sub.subjectCode)
      const known = ladder.includes(sub.predictedGrade) && ladder.includes(sub.previousGrade)
      const now = gradeRank(sub.predictedGrade, ladder)
      const before = gradeRank(sub.previousGrade, ladder)
      line =
        now === before || !known
          ? "predicted · steady"
          : now < before
            ? `predicted · up from ${sub.previousGrade}`
            : `predicted · down from ${sub.previousGrade}`
    }
    return { code: sub.subjectCode, name: subjectName(sub), grade: sub.predictedGrade, line }
  })
}

/** The subject the trend shows: the one picked, or the first when a refresh dropped it. */
export function activeSubjectCode(subjects: readonly { code: string }[], chosen: string): string {
  return subjects.some((s) => s.code === chosen) ? chosen : (subjects[0]?.code ?? "")
}

export interface TrendModel {
  points: { x: string; pct: number }[]
  last: number | null
  gradeLine: { pct: number; label: string } | null
  ariaLabel: string
}
/** Milliseconds since epoch; an unparseable timestamp sorts first instead of poisoning the sort with NaN. */
const instant = (iso: string): number => {
  const t = Date.parse(iso)
  return Number.isNaN(t) ? 0 : t
}

export function trendFor(s: StudentDetail, subjectCode: string): TrendModel {
  const points = [...s.trend]
    .filter((p) => (p.subjectCode ?? subjectCode) === subjectCode)
    .sort((a, b) => instant(a.recordedAt) - instant(b.recordedAt))
    .map((p) => ({ x: p.recordedAt, pct: Math.round(p.percentage) }))
  const sub = s.subjects.find((x) => x.subjectCode === subjectCode)
  const line =
    sub && sub.gradeLinePercent != null
      ? { pct: Math.round(sub.gradeLinePercent), label: `${sub.predictedGrade} from ${Math.round(sub.gradeLinePercent)}%` }
      : null
  const first = points[0]?.pct
  const last = points.at(-1)?.pct ?? null
  return {
    points,
    last,
    gradeLine: line,
    ariaLabel:
      points.length > 1 ? `Percentage per paper, from ${first}% to ${last}%` : points.length === 1 ? `One paper, ${last}%` : "No papers yet",
  }
}

/**
 * The vertical window a trend is drawn in, in percent. At least 40 points tall, every point and the grade line
 * inside it, with 10 points of air above and below, on a 10-point grid. Data between 55 and 70 gives the mock's
 * 40 to 80; a weak or a top student gets a window that still holds every point instead of one clipped off the
 * chart, and three close papers stay a gentle line (the pinned 0 to 100 axis the old chart used flattened them).
 */
export function trendDomain(model: Pick<TrendModel, "points" | "gradeLine">): { lo: number; hi: number } {
  const clamp = (v: number) => Math.min(100, Math.max(0, v))
  const values = [...model.points.map((p) => p.pct), ...(model.gradeLine ? [model.gradeLine.pct] : [])].map(clamp)
  if (values.length === 0) return { lo: 40, hi: 80 }
  let lo = Math.max(0, Math.floor((Math.min(...values) - 10) / 10) * 10)
  let hi = Math.min(100, Math.ceil((Math.max(...values) + 10) / 10) * 10)
  while (hi - lo < 40) {
    if (lo > 0) lo -= 10
    else hi += 10
    if (hi - lo < 40 && hi < 100) hi += 10
  }
  return { lo, hi }
}

/** Narrowest the trend line is drawn; below this the axis labels would collide. */
export const TREND_MIN_WIDTH = 280
/** The phone frame, used only before the chart is measured (a render with no layout, such as a node test). */
export const TREND_FALLBACK_WIDTH = 358
/**
 * Columns at least this wide get the tall 170px chart, narrower ones the 130px phone chart. The line is drawn at
 * its column's width, which is about 307px at a 390 phone, 751px at an 834 tablet and 601px in the 1280 desktop
 * layout. 480 sits well clear of both ends, so a pixel or two of scrollbar or sidebar never swaps the heights.
 */
export const TREND_TALL_FROM = 480

/** The size the trend line is drawn at for a column measured `measured` px wide (`null` before it is measured). */
export function trendChartSize(measured: number | null): { width: number; height: number } {
  if (measured === null || !Number.isFinite(measured)) return { width: TREND_FALLBACK_WIDTH, height: 130 }
  const width = Math.max(TREND_MIN_WIDTH, Math.round(measured))
  return { width, height: width >= TREND_TALL_FROM ? 170 : 130 }
}

export function riskModel(s: StudentDetail): { flags: { reason: string; summary: string; acknowledged: boolean }[] } | null {
  if (!s.isAtRisk && s.atRiskFlags.length === 0) return null
  return {
    flags: s.atRiskFlags.map((f) => ({ reason: f.reason, summary: f.summary, acknowledged: f.acknowledged != null })),
  }
}

export interface WeakTopicModel {
  topic: string
  lost: string
  evidence: string
}
export function weakTopics(s: StudentDetail, n: number): WeakTopicModel[] {
  return [...s.weaknesses]
    .sort((a, b) => b.lostMarks - a.lostMarks)
    .slice(0, n)
    .map((w) => ({
      topic: w.topic,
      lost: w.lostMarks > 0 ? `−${w.lostMarks}` : "0",
      evidence: `${Math.round(w.accuracy * 100)}% accuracy · ${w.questionIds.length} question${w.questionIds.length === 1 ? "" : "s"}`,
    }))
}

export interface PaperRowModel {
  key: string
  attemptId: string | null
  title: string
  when: string
  toReview: string | null
  marks: number
  outOf: number
  grade: string
}
export function paperRows(s: StudentDetail, recorded: (iso: string) => string): PaperRowModel[] {
  return s.attempts.map((a, i) => {
    const session = a.sessionMonth ? `${SESSION_SHORT[a.sessionMonth] ?? a.sessionMonth}${a.sessionYear ? ` ${a.sessionYear}` : ""}` : null
    return {
      key: `${a.attemptId ?? a.paperId}-${a.recordedAt}-${i}`,
      attemptId: a.attemptId ?? null,
      title: session ? `${a.paperId} · ${session}` : a.paperId,
      when: recorded(a.recordedAt),
      toReview: a.openReviews ? `${a.openReviews} to review` : null,
      marks: a.awardedMarks,
      outOf: a.maximumMarks,
      grade: a.grade,
    }
  })
}

export function engagement(s: StudentDetail, lastActive: string): { value: string; label: string }[] {
  const days = s.engagement.daysSinceLastSubmission
  const papers = s.engagement.totalPapers
  return [
    { value: days == null ? "—" : String(days), label: days === 1 ? "day since practice" : "days since practice" },
    { value: String(papers), label: papers === 1 ? "paper marked" : "papers marked" },
    { value: lastActive, label: "last active" },
  ]
}
