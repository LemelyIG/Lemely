/* Builds L5's AnswerView from one marked question (the L8 side of the seam L5's answerView.ts names). */
import type { AnswerView } from "../screens/review"

export interface PaperAnswer {
  key: string
  reviewItemId: string | null
  title: string
  subtitle: string
  studentHref: string | null
  transcription: string | null
  expected: string | null
  topic: string | null
  feedback: string | null
  awarded: number | null
  maximum: number
}

export function toAnswerView(a: PaperAnswer): AnswerView {
  return {
    key: a.key,
    title: a.title,
    subtitle: a.subtitle,
    studentHref: a.studentHref,
    pageLabel: null,
    hasScan: a.reviewItemId !== null,
    transcription: a.transcription ?? (a.awarded === null ? "Left blank" : null),
    selfReview: [],
    scheme: { expected: a.expected, topic: a.topic },
    notes: { reason: null, feedback: a.feedback },
    points: [],
    matchedPointIds: [],
    maximumMarks: a.maximum,
    lemelyMarks: a.awarded,
    confidenceScore: null,
    clampNote: null,
    status: a.reviewItemId ? "open" : "resolved",
    integrity: false,
    canAdjust: false,
    cannotAdjustReason: "Marks change in the review queue.",
    correction: null,
    resolutionNote: null,
  }
}
