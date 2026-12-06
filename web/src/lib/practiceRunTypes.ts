/*
 * Wire types for the L3 practice-run routes (`lemely/web/schemas_practice_run.py`).
 * camelCase, mirroring the DTOs field for field.
 */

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
  /** Index of the first question with no saved answer, else the last question. */
  resumeIndex: number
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
  xpAwarded: number
  focusTopic: string | null
  includedTopics: string[]
  questionCount: number
  mastery: PracticeMastery | null
  nextTopic: PracticeNextTopic | null
  today: PracticeToday
}
