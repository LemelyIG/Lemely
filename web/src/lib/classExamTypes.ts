/* Wire types for `lemely/web/schemas_class_exams.py` (redesign L8). */

export interface GradeCount {
  grade: string
  count: number
}

export interface ClassExamTile {
  examKey: string
  title: string
  code: string
  session: string
  paperCount: number
  unsharedCount: number
  average: number | null
  gradeCounts: GradeCount[]
  answersToReview: number
  latestRecordedAt: string
}

export interface ClassExamList {
  classId: string
  className: string
  studentCount: number
  exams: ClassExamTile[]
}

export interface ExamQuestion {
  questionId: string
  topic: string | null
  maximumMarks: number
  averagePercent: number
  blankCount: number
  /** No shared paper counts this optional question, so there is no class average. */
  notCounted?: boolean
}

export interface ExamStudent {
  studentId: string
  displayName: string
  attemptId: string
  awardedMarks: number
  maximumMarks: number
  percentage: number
  grade: string
  deltaPercent: number | null
  unshared: boolean
  recordedAt: string
}

export interface HeatmapCellValue {
  questionId: string
  awarded: number | null
  maximum: number
  questionResultId: string
  /** An optional question the student's better ones replace in the paper total. */
  notCounted?: boolean
}

export interface HeatmapRow {
  studentId: string
  attemptId: string
  cells: HeatmapCellValue[]
}

export interface ClassExam {
  classId: string
  className: string
  studentCount: number
  examKey: string
  title: string
  code: string
  session: string
  paperCount: number
  unsharedCount: number
  average: number | null
  highest: number | null
  lowest: number | null
  gradeCounts: GradeCount[]
  heatmapReady: boolean
  heatmapMinPapers: number
  answersToReview: number
  questions: ExamQuestion[]
  students: ExamStudent[]
  heatmap: HeatmapRow[]
}

export interface ExamAnswer {
  studentId: string
  displayName: string
  attemptId: string
  questionResultId: string
  awarded: number | null
  maximum: number
  studentAnswer: string | null
  reviewItemId: string | null
}

export interface ExamQuestionAnswers {
  examKey: string
  questionId: string
  topic: string | null
  maximumMarks: number
  averagePercent: number
  /** No shared paper counts this optional question, so there is no class average. */
  notCounted?: boolean
  answers: ExamAnswer[]
}

export interface StudentPaperQuestion {
  questionResultId: string
  questionId: string
  topic: string | null
  awarded: number | null
  maximum: number
  marksLost: number
  /** An optional question the student's better ones replace in the paper total. */
  notCounted?: boolean
  reviewReason: string | null
  reviewItemId: string | null
  studentAnswer: string | null
  expectedAnswer: string | null
  feedback: string | null
}

export interface StudentPaper {
  studentId: string
  displayName: string
  attemptId: string
  title: string
  code: string
  session: string
  awardedMarks: number
  maximumMarks: number
  percentage: number
  grade: string
  recordedAt: string
  answersToReview: number
  questions: StudentPaperQuestion[]
}
