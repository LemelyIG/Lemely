import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"
import { ConfidenceIndicator, ConfidenceIndicatorSummary } from "@/components/ui/confidence-indicator"
import { rowAffordances } from "@/portals/student/screens/resultAffordances"
import { withoutSelfReviewIds } from "@/lib/hooks/useParentPaperApi"
import type { QuestionResult } from "@/lib/studentTypes"

const q = (over: Partial<QuestionResult> = {}): QuestionResult => ({
  questionId: "1a",
  awardedMarks: 1,
  maxMarks: 3,
  markerSource: "ai",
  topic: "Waves",
  plagiarismFlagged: false,
  questionResultId: "qr-1",
  ...over,
})

describe("result row affordances", () => {
  it("a student sees practice, share and the self-review panel", () => {
    const onShare = vi.fn()
    const a = rowAffordances({ readOnly: false, question: q(), attemptId: "a1", subjectCode: "0625", onShare })
    expect(a.practiceHref).toBe("/student/practice/0625?topic=Waves")
    expect(a.onShare).toBe(onShare)
    expect(a.selfReview).toBe(true)
  })

  it("a student row without an attempt or a question result id has no self-review panel", () => {
    expect(rowAffordances({ readOnly: false, question: q({ questionResultId: null }), attemptId: "a1", subjectCode: "0625" }).selfReview).toBe(false)
    expect(rowAffordances({ readOnly: false, question: q(), attemptId: null, subjectCode: "0625" }).selfReview).toBe(false)
  })

  it("read-only offers none of them, even when the row carries a question result id", () => {
    const a = rowAffordances({ readOnly: true, question: q(), attemptId: "a1", subjectCode: "0625", onShare: vi.fn() })
    expect(a).toEqual({ practiceHref: undefined, onShare: undefined, selfReview: false })
  })
})

describe("confidence copy keeps the student's voice by default", () => {
  it("summary and chip say your teacher unless told otherwise", () => {
    const summary = renderToStaticMarkup(createElement(ConfidenceIndicatorSummary, { confident: 1, uncertain: 1, needsReview: 0 }))
    expect(summary).toContain("flagged for your teacher")
    const chip = renderToStaticMarkup(createElement(ConfidenceIndicator, { tier: "uncertain" }))
    expect(chip).toContain("your teacher may take a look")
  })
  it("parent voice says their teacher", () => {
    const summary = renderToStaticMarkup(createElement(ConfidenceIndicatorSummary, { confident: 1, uncertain: 1, needsReview: 0, voice: "parent" }))
    expect(summary).toContain("flagged for their teacher")
    expect(summary).not.toContain("your teacher")
    const chip = renderToStaticMarkup(createElement(ConfidenceIndicator, { tier: "uncertain", voice: "parent" }))
    expect(chip).toContain("their teacher may take a look")
  })
})

describe("parent questions never carry the student-only self-review id", () => {
  it("nulls questionResultId on every row and keeps the rest", () => {
    const rows = withoutSelfReviewIds([q(), q({ questionId: "1b", questionResultId: "qr-2" })])
    expect(rows.map((r) => r.questionResultId)).toEqual([null, null])
    expect(rows.map((r) => r.questionId)).toEqual(["1a", "1b"])
    expect(rows[0].topic).toBe("Waves")
  })
})
