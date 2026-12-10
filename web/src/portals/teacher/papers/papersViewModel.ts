// web/src/portals/teacher/papers/papersViewModel.ts
/*
 * Every decision the teacher papers screens make (L8). Screens render what
 * this returns and decide nothing themselves.
 */
import type {
  ClassExam,
  ClassExamList,
  ClassExamTile,
  ExamAnswer,
  ExamStudent,
  GradeCount,
  StudentPaperQuestion,
} from "@/lib/classExamTypes"
import { NOT_COUNTED_CHIP } from "@/lib/notCountedCopy"
import { subjectFor, targetGradesFor, tierForPapers } from "@/lib/reference"
import type { ReferenceData } from "@/lib/referenceTypes"

export const GRADE_BG: Record<string, string> = {
  "A*": "bg-grade-a-star",
  A: "bg-grade-a",
  B: "bg-grade-b",
  C: "bg-grade-c",
  D: "bg-grade-d",
  E: "bg-grade-e",
  F: "bg-grade-f",
  G: "bg-grade-g",
  U: "bg-grade-u",
}

const WEAK = 40

/**
 * The grades one paper can award, from the served catalogue. A paper code reads "0580/42": the
 * subject, then paper 4 variant 2. Empty while `/api/reference` loads or when the code is unknown,
 * so the histogram then shows only the grades that were actually awarded.
 */
export function examGrades(reference: ReferenceData | undefined, paperCode: string): string[] {
  const [subjectCode, component = ""] = paperCode.split("/")
  const paper = Number.parseInt(component.charAt(0), 10)
  const tier = tierForPapers(subjectFor(reference, subjectCode), Number.isNaN(paper) ? [] : [paper])
  return targetGradesFor(reference, subjectCode, tier)
}

/** The ladder drawn when the catalogue has no vocabulary for the paper (still loading, unknown code, or no ingested thresholds). */
export const DEFAULT_EXAM_GRADES: readonly string[] = ["A*", "A", "B", "C", "D", "E", "U"]
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

export type ClassExamsState = "first-run" | "sparse" | "normal"
export function classExamsState(list: ClassExamList): ClassExamsState {
  if (list.exams.length === 0) return "first-run"
  return list.exams.length === 1 ? "sparse" : "normal"
}

export interface GradeSegment {
  grade: string
  count: number
  className: string
}
export function gradeSegments(counts: GradeCount[]): GradeSegment[] {
  return counts
    .filter((c) => c.count > 0)
    .map((c) => ({ grade: c.grade, count: c.count, className: GRADE_BG[c.grade] ?? "bg-outline" }))
}

export interface ExamTileModel {
  key: string
  title: string
  codeLine: string
  big: string
  bigUnit: string
  sub: string
  chip: { label: string; tone: "low" } | null
  segments: GradeSegment[]
}
export function examTileModel(tile: ClassExamTile): ExamTileModel {
  return {
    key: tile.examKey,
    title: tile.title,
    codeLine: `${tile.code} · ${tile.session}`,
    big: tile.average === null ? "–" : String(tile.average),
    bigUnit: tile.average === null ? "" : "%",
    sub: `average · ${plural(tile.paperCount, "paper", "papers")}`,
    chip: tile.answersToReview > 0 ? { label: `${tile.answersToReview} need you`, tone: "low" } : null,
    segments: gradeSegments(tile.gradeCounts),
  }
}

export interface HistogramColumn {
  grade: string
  count: number
  heightPct: number
  className: string
}
/** A column for every grade the paper can award (`examGrades`), plus any grade that was awarded anyway. */
export function histogramColumns(counts: GradeCount[], awardable: readonly string[] = []): HistogramColumn[] {
  const ladder = awardable.length > 0 ? awardable : DEFAULT_EXAM_GRADES
  const shown = counts.filter((c) => ladder.includes(c.grade) || c.count > 0)
  const tallest = Math.max(1, ...shown.map((c) => c.count))
  return shown.map((c) => ({
    grade: c.grade,
    count: c.count,
    heightPct: Math.max(6, Math.round((c.count / tallest) * 100)),
    className: GRADE_BG[c.grade] ?? "bg-outline",
  }))
}

export type ExamScreenState = "sparse" | "normal"
export function examScreenState(exam: ClassExam): ExamScreenState {
  return exam.heatmapReady ? "normal" : "sparse"
}

export function sparseLine(exam: ClassExam): { title: string; body: string } {
  return {
    title: `${exam.paperCount} of ${exam.studentCount} papers marked`,
    body: "The class picture fills in as more come in. Add the rest of the set when it’s ready.",
  }
}

export interface NeedsItem {
  count: number
  label: string
  action: string
  to: string
}
export function needsItems(exam: { answersToReview: number }, classId: string): NeedsItem[] {
  if (exam.answersToReview <= 0) return []
  return [
    {
      count: exam.answersToReview,
      label: exam.answersToReview === 1 ? "answer to review" : "answers to review",
      action: "Review",
      to: `/teacher/review?class_id=${encodeURIComponent(classId)}`,
    },
  ]
}

export interface LostMarkModel {
  questionId: string
  label: string
  topic: string
  averagePercent: number
  weak: boolean
  /** No shared paper counts this question: it has no average, so it is never weak or lost. */
  notCounted?: boolean
}
const toLost = (q: ClassExam["questions"][number]): LostMarkModel => ({
  questionId: q.questionId,
  label: `Q${q.questionId}`,
  topic: q.topic ?? "Untitled topic",
  averagePercent: q.averagePercent,
  weak: !q.notCounted && q.averagePercent < WEAK,
  notCounted: q.notCounted === true,
})
export function lostMarks(exam: ClassExam, n = 3): LostMarkModel[] {
  return exam.questions
    .filter((q) => !q.notCounted)
    .sort((a, b) => a.averagePercent - b.averagePercent)
    .slice(0, n)
    .map(toLost)
}
export function questionBars(exam: ClassExam): LostMarkModel[] {
  return exam.questions.map(toLost)
}

export function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() ?? "")
    .join("")
}

/** "+ 1 question with full marks" / "+ 3 questions with full marks". */
export const fullMarksNote = (count: number): string => `+ ${count} ${count === 1 ? "question" : "questions"} with full marks`

export interface PaperQuestionStatus {
  label: string
  /** Colour of the dot beside the label. */
  tone: "muted" | "lost" | "full"
}

/**
 * The label and dot for one question on a student's paper. A question that is waiting for the
 * teacher always says so, even when it is also left out of the total: that is the one the
 * teacher has to act on, so it must not read as settled.
 */
export function paperQuestionStatus(
  q: Pick<StudentPaperQuestion, "awarded" | "marksLost" | "notCounted" | "reviewItemId">,
): PaperQuestionStatus {
  if (q.notCounted) {
    return q.reviewItemId
      ? { label: `To review · ${NOT_COUNTED_CHIP}`, tone: "lost" }
      : { label: NOT_COUNTED_CHIP, tone: "muted" }
  }
  if (q.awarded === null) return { label: "Blank", tone: "muted" }
  if (q.reviewItemId) return { label: "To review", tone: q.marksLost > 0 ? "lost" : "full" }
  if (q.marksLost > 0) return { label: `${q.marksLost} lost`, tone: "lost" }
  return { label: "Full marks", tone: "full" }
}

export interface StudentRowModel {
  studentId: string
  attemptId: string
  name: string
  initials: string
  marks: number
  outOf: number
  grade: string
  delta: { text: string; tone: "up" | "down" | "neutral" } | null
  unshared: boolean
}
const deltaOf = (pct: number): NonNullable<StudentRowModel["delta"]> =>
  pct === 0 ? { text: "0%", tone: "neutral" } : pct > 0 ? { text: `+${pct}%`, tone: "up" } : { text: `−${Math.abs(pct)}%`, tone: "down" }
const toRow = (s: ExamStudent): StudentRowModel => ({
  studentId: s.studentId,
  attemptId: s.attemptId,
  name: s.displayName,
  initials: initials(s.displayName),
  marks: s.awardedMarks,
  outOf: s.maximumMarks,
  grade: s.grade,
  delta: s.deltaPercent === null || s.unshared ? null : deltaOf(s.deltaPercent),
  unshared: s.unshared,
})
export function studentRows(exam: ClassExam): StudentRowModel[] {
  return exam.students.map(toRow)
}
export function lowestStudents(exam: ClassExam, n: number): StudentRowModel[] {
  return exam.students.filter((s) => !s.unshared).slice(0, n).map(toRow)
}

export function answerSort(answers: ExamAnswer[], order: "lowest" | "highest"): ExamAnswer[] {
  const score = (a: ExamAnswer) => (a.awarded === null ? -1 : a.awarded)
  const sorted = [...answers].sort((a, b) => score(a) - score(b) || a.displayName.localeCompare(b.displayName))
  return order === "lowest" ? sorted : sorted.reverse()
}

/** Students who scored under half of the marks on one question. A blank answer scores nothing, so it counts. */
export function answersUnderHalf(answers: ExamAnswer[]): number {
  return answers.filter((a) => (a.awarded ?? 0) < a.maximum / 2).length
}
