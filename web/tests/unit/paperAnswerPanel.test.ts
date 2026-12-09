import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { toAnswerView, type PaperAnswer } from "@/portals/teacher/papers/paperAnswerView"
import { AnswerPanel, type AnswerImages } from "@/portals/teacher/screens/review"

const imageHook = vi.hoisted(() => vi.fn(() => ({ url: null, onDecodeError: () => {} })))
vi.mock("@/lib/hooks/useTeacherApi", () => ({ useReviewItemImage: imageHook }))

import { PaperAnswerPanel } from "@/portals/teacher/papers/PaperAnswerPanel"

const answer: PaperAnswer = {
  key: "q1", reviewItemId: null, title: "Student · Q1", subtitle: "Physics · 1/2",
  studentHref: "/teacher/students/s1", transcription: "An answer", expected: null,
  topic: null, feedback: null, awarded: 1, maximum: 2,
}
const render = (item: PaperAnswer, phone = false) => renderToStaticMarkup(
  createElement(MemoryRouter, null, createElement(PaperAnswerPanel, {
    answer: item, phone, pos: 1, total: 1, onBack: () => {}, onPrev: () => {}, onNext: () => {},
  })),
)

describe("PaperAnswerPanel", () => {
  beforeEach(() => imageHook.mockClear())

  it("shows transcription without requesting scans or a review link for an answer outside the queue", () => {
    const html = render(answer)
    expect(html).toContain("An answer")
    expect(html).not.toContain("Review this answer")
    expect(html).not.toContain("Resolved")
    expect(html).not.toContain("In review")
    expect(html).not.toContain("Changed to")
    expect(html).toContain("No confidence score")
    expect(html).not.toContain('role="tablist"')
    expect(imageHook).toHaveBeenCalledWith(undefined, "crop", false)
    expect(imageHook).toHaveBeenCalledWith(undefined, "page", false, 0)
    expect(html).not.toContain('data-testid="primary-action"')
  })

  it("enables scan access and a distinct queue link for a review item", () => {
    const html = render({ ...answer, reviewItemId: "review-1" }, true)
    expect(imageHook).toHaveBeenCalledWith("review-1", "crop", true)
    expect(html).toContain('href="/teacher/review/review-1"')
    expect(html).toContain("In review")
    expect(html).not.toContain("Changed to")
    expect(html).toContain('role="tablist"')
    expect(html.match(/Back to answers/g)).toHaveLength(1)
    expect(html).not.toContain("Back to the queue")
    expect(html).not.toContain('data-testid="primary-action"')
  })

  it("says nothing about self-review, which the papers API does not carry", () => {
    for (const phone of [false, true]) {
      const html = render(answer, phone)
      expect(html).not.toContain("Student said")
      expect(html).not.toContain("No self-review yet.")
    }
  })
})

describe("L5 AnswerPanel hideSelfReview", () => {
  const images: AnswerImages = { cropUrl: null, onCropError() {}, pageUrl: null, onPageError() {}, pageRequested: false, cropFailed: false, pageFailed: false, requestPage() {} }
  const panel = (view: ReturnType<typeof toAnswerView>, hideSelfReview?: boolean) => renderToStaticMarkup(
    createElement(MemoryRouter, null, createElement(AnswerPanel, { view, images, marking: null, hideSelfReview })),
  )
  const claimed = { ...toAnswerView(answer), selfReview: [{ code: "M1", claim: "Claims earned", evidence: null, judge: "Agreed" }] }

  it("keeps the section by default, so the review queue is unchanged", () => {
    expect(panel(toAnswerView(answer))).toContain("Student said")
    expect(panel(toAnswerView(answer))).toContain("No self-review yet.")
    expect(panel(claimed)).toContain("Claims earned")
    expect(panel(claimed, false)).toContain("Student said")
  })

  it("drops the whole section when the caller opts out, even if it holds claims", () => {
    expect(panel(toAnswerView(answer), true)).not.toContain("Student said")
    expect(panel(claimed, true)).not.toContain("Student said")
    expect(panel(claimed, true)).not.toContain("Claims earned")
  })
})
