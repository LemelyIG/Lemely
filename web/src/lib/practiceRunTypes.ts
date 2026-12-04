/*
 * Wire types for the L3 practice-run routes (`lemely/web/schemas_practice_run.py`).
 * camelCase, mirroring the DTOs field for field. Scheme text (`points`) and
 * `correctOption` appear only on a check whose `status` is "checked".
 */

export type PracticeCheckStatus = "checking" | "checked" | "failed"

/** The server refused another model check: this question used all its tries (HTTP 429, `check_limit_reached`). */
export interface PracticeCheckLimitReached {
  limitReached: true
}

export type PracticeCheckResult = PracticeCheck | PracticeCheckLimitReached

export function isCheckLimitReached(result: PracticeCheckResult): result is PracticeCheckLimitReached {
  return "limitReached" in result
}

export interface PracticeCheckPoint {
  text: string
  verdict: "awarded" | "withheld" | "unverifiable"
  note: string | null
}

export interface PracticeCheck {
  questionRef: string
  status: PracticeCheckStatus
  awardedMarks: number | null
  maximumMarks: number
  points: PracticeCheckPoint[]
  correctOption: string | null
  feedback: string | null
  needsTeacherReview: boolean
  error: "check_failed" | null
  combo: number
  bestCombo: number
  wonMarks: number
}

export interface PracticeRunQuestion {
  questionRef: string
  position: number
  topic: string | null
  questionType: string
  prompt: string
  totalMarks: number
  mcqOptions: string[] | null
  answerText: string | null
  workingText: string | null
  flagged: boolean
  check: PracticeCheck | null
}

export interface PracticeRun {
  assignmentId: string
  subjectCode: string
  title: string
  focusTopic: string | null
  includedTopics: string[]
  submissionStatus: string
  marksToWin: number | null
  totalMarks: number
  questions: PracticeRunQuestion[]
  combo: number
  bestCombo: number
  wonMarks: number
  resumeIndex: number
}

export interface PracticeCheckRequest {
  answerText: string | null
  workingText: string | null
}

export interface PracticeFlag {
  questionRef: string
  flagged: boolean
}

export interface PracticeToday {
  practice: boolean
  flashcards: boolean
  paper: boolean
}

export interface PracticeMastery {
  topic: string
  before: number | null
  after: number
}

export interface PracticeNextTopic {
  topic: string
  marksLost: number
}

export interface PracticeSummary {
  assignmentId: string
  subjectCode: string
  marked: boolean
  awardedMarks: number | null
  maximumMarks: number | null
  marksToWin: number | null
  marksBack: number | null
  bestCombo: number
  xpAwarded: number
  focusTopic: string | null
  includedTopics: string[]
  questionCount: number
  mastery: PracticeMastery | null
  nextTopic: PracticeNextTopic | null
  today: PracticeToday
}
