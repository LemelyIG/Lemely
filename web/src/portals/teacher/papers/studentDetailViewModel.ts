// web/src/portals/teacher/papers/studentDetailViewModel.ts
/* Decisions for the redesigned StudentDetail (L8, frames S4/T_S4/M_student/Z_student_*). */
import type { StudentDetail } from "@/lib/teacherTypes"

const LADDER = ["A*", "A", "B", "C", "D", "E", "F", "G", "U"]

export const SESSION_SHORT: Record<string, string> = {
  "May/June": "May/Jun",
  "Oct/Nov": "Oct/Nov",
  "Feb/Mar": "Feb/Mar",
  Specimen: "Specimen",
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
export function subjectRows(s: StudentDetail): SubjectRowModel[] {
  return s.subjects.map((sub) => {
    let line: string
    if (sub.paperCount <= 0) line = "no papers yet"
    else if (sub.paperCount === 1 || !sub.previousGrade) line = `from ${sub.paperCount} paper${sub.paperCount === 1 ? "" : "s"}`
    else {
      const now = LADDER.indexOf(sub.predictedGrade)
      const before = LADDER.indexOf(sub.previousGrade)
      line =
        now === before || now < 0 || before < 0
          ? "predicted · steady"
          : now < before
            ? `predicted · up from ${sub.previousGrade}`
            : `predicted · down from ${sub.previousGrade}`
    }
    return { code: sub.subjectCode, name: subjectName(sub), grade: sub.predictedGrade, line }
  })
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
