import type { QuestionResult } from "@/lib/studentTypes"

/*
 * What a question row on the result body may offer. The student gets the
 * practice link, the share item and (when the backend gave both ids) the
 * self-review panel. Read-only (a parent reading their child's paper) gets none
 * of them, whatever the row carries: every one is the student's own action.
 */
export interface RowAffordances {
  practiceHref: string | undefined
  onShare: (() => void) | undefined
  selfReview: boolean
}

export function rowAffordances({
  readOnly,
  question,
  attemptId,
  subjectCode,
  onShare,
}: {
  readOnly: boolean
  question: QuestionResult
  attemptId?: string | null
  subjectCode: string
  onShare?: () => void
}): RowAffordances {
  if (readOnly) return { practiceHref: undefined, onShare: undefined, selfReview: false }
  return {
    practiceHref: question.topic
      ? `/student/practice/${subjectCode}?topic=${encodeURIComponent(question.topic)}`
      : undefined,
    onShare,
    selfReview: Boolean(attemptId && question.questionResultId),
  }
}
