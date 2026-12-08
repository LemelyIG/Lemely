/*
 * Wire types for `/api/attempts/...` (lane L7), mirroring
 * `lemely/web/schemas_paper_result.py`. No field carries an integrity flag,
 * a raw review reason or a per-point verdict, by construction on the server.
 */

export type ResultViewer = "student" | "parent"
export type ChallengeState = "open" | "kept" | "changed"
export type ChallengeBlock = "already_sent" | "no_loss" | "pending_teacher" | "limit" | "no_reviewer"

export const CHALLENGE_BLOCKS: readonly ChallengeBlock[] = [
  "already_sent",
  "no_loss",
  "pending_teacher",
  "limit",
  "no_reviewer",
]

export interface ResultChallenge {
  state: ChallengeState
  sentAt: string
}

export interface ResultReviewer {
  teacherName: string
  className: string
}

export interface ResultQuestion {
  questionResultId: string
  questionId: string
  topic: string | null
  awardedMarks: number
  maxMarks: number
  lostMarks: number
  /** 0..1, the marker's confidence in this mark. */
  confidence: number
  feedback: string | null
  /** Scheme wording, present only on a low-confidence loss. */
  schemeText: string | null
  hasCrop: boolean
  markerScored: boolean
  pendingTeacher: boolean
  selfReviewable: boolean
  challenge: ResultChallenge | null
  canChallenge: boolean
  challengeBlock: ChallengeBlock | null
  confirmChallenge: boolean
  minReasonChars: number
  needsSchemeTick: boolean
}

export interface PaperResult {
  attemptId: string
  viewer: ResultViewer
  subjectCode: string | null
  subjectName: string | null
  paperNumber: number | null
  paperVariant: number | null
  sessionLabel: string | null
  awardedMarks: number
  maxMarks: number
  percentage: number
  grade: string | null
  /** Why there is no grade (a session with no published thresholds); shown in its place. */
  gradeNote: string | null
  boundaryEstimated: boolean
  nextGrade: string | null
  marksToNextGrade: number | null
  deltaVsLast: number | null
  isFirstPaper: boolean
  recordedAt: string
  questions: ResultQuestion[]
  challengeLimit: number
  challengesUsed: number
  reviewer: ResultReviewer | null
}

export interface ChallengeInput {
  attemptId: string
  questionResultId: string
  reason: string
  comparedWithScheme: boolean
}

export interface ChallengeRefusal {
  code: ChallengeBlock
  message: string
}
