/**
 * #254. The old `ReviewItem.tsx` rendered `{nextItemId ? "Next item" : "Back to queue"}`, so a
 * queue still in flight looked like the end of the queue, and a teacher mid-queue was offered
 * "Back to queue" and lost their place. That screen is gone (0a920cf8); these pin the review/
 * screen's behaviour for the same window: while the queue has not loaded, the answer's position
 * is unknown, Next is disabled rather than offering anything, and no end-of-queue control shows.
 */
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { describe, expect, it, vi } from "vitest"
import type { AnswerImages, AnswerView } from "@/portals/teacher/screens/review"
import { AnswerPanel } from "@/portals/teacher/screens/review"
import { positionOf } from "@/portals/teacher/screens/review/reviewQueueModel"

function view(): AnswerView {
  return {
    key: "i1", title: "Layla Hassan · Q4(b)", subtitle: "10B · 0580/42 · 64% sure", studentHref: null,
    pageLabel: null, hasScan: false, transcription: "x = 3", selfReview: [],
    scheme: { expected: null, topic: null }, notes: { reason: null, feedback: null },
    points: [], matchedPointIds: [], maximumMarks: 2, lemelyMarks: 1,
    clampNote: null, status: "open", integrity: false, canAdjust: true, cannotAdjustReason: null,
    correction: null, resolutionNote: null, confidenceScore: 0.64,
  }
}
const images: AnswerImages = {
  cropUrl: null, onCropError: vi.fn(), pageUrl: null, onPageError: vi.fn(), pageRequested: false, requestPage: vi.fn(),
  cropFailed: false, pageFailed: false,
}
const render = (pos: number, total: number) =>
  renderToStaticMarkup(
    createElement(MemoryRouter, null, createElement(AnswerPanel, {
      view: view(), images, marking: null, nav: { pos, total, onPrev: vi.fn(), onNext: vi.fn() },
    })),
  )
const nextButton = (html: string) => html.match(/<button[^>]*aria-label="Next answer"[^>]*>/)?.[0] ?? ""
// The attribute, not the `disabled:` Tailwind variant in the class list.
const DISABLED = /\sdisabled=""/

describe("#254: an answer whose queue has not loaded", () => {
  it("has no position yet, not the last one", () => {
    // `ReviewQueue` derives `nav` from the loaded rows; before the queue resolves there are none.
    expect(positionOf([], "i1")).toEqual({ pos: 0, total: 0 })
  })

  it("disables Next and offers no way back to the queue in its place", () => {
    const html = render(0, 0)
    expect(nextButton(html)).toMatch(DISABLED)
    expect(html).not.toContain("Back to queue")
  })

  it("enables Next once the loaded queue has an answer after this one", () => {
    expect(positionOf(["i0", "i1", "i2"], "i1")).toEqual({ pos: 2, total: 3 })
    expect(nextButton(render(2, 3))).not.toMatch(DISABLED)
  })
})
