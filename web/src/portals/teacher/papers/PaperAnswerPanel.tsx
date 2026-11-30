/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
/* The single seam onto L5's review-queue answer panel, read-only. */
import { useEffect, useRef } from "react"
import { Link } from "react-router-dom"
import { AnswerPage, AnswerPanel, useAnswerImages } from "../screens/review"
import { toAnswerView, type PaperAnswer } from "./paperAnswerView"

export function PaperAnswerPanel({
  answer,
  pos,
  total,
  onPrev,
  onNext,
  onBack,
  phone,
}: {
  answer: PaperAnswer
  pos: number
  total: number
  onPrev: () => void
  onNext: () => void
  onBack?: () => void
  phone?: boolean
}) {
  /* On a phone the list row that opened this view unmounts, so focus would fall
     to the page. Land it on the way back instead, once, when the panel opens.
     Stepping to another answer must leave focus where the teacher put it (on
     Next or Previous), so the answer is deliberately not a dependency. */
  const backRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (phone) backRef.current?.focus()
  }, [phone])
  const view = toAnswerView(answer)
  const images = useAnswerImages(answer.reviewItemId ?? undefined, view.hasScan)
  const props = {
    view,
    images,
    nav: { pos, total, onPrev, onNext },
    marking: null,
    hideResolutionStatus: true,
    resetViewOnAnswerChange: true,
    /* The papers API carries no self-review, so say nothing about it rather
       than claim "No self-review yet." */
    hideSelfReview: true,
  }
  const reviewItemId = answer.reviewItemId
  const queueLink = reviewItemId ? (
    <Link
      to={`/teacher/review/${reviewItemId}`}
      className="inline-flex min-h-11 items-center justify-center rounded-button bg-primary px-6 text-label font-bold text-on-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
    >
      Review this answer
    </Link>
  ) : null
  return (
    <div className="grid min-h-0 gap-2">
      {phone && onBack ? (
        <button ref={backRef} type="button" onClick={onBack} className="min-h-11 justify-self-start rounded-button px-4 text-sm font-bold text-primary focus-visible:outline-2 focus-visible:outline-primary">Back to answers</button>
      ) : null}
      {reviewItemId && phone ? (
        /* The phone answer fills the viewport and scrolls inside itself, so the
           queue link sits above it where it stays on screen. */
        <div className="flex items-center justify-between gap-3 px-4">
          <span className="text-sm font-semibold text-on-surface-variant">In review</span>
          {queueLink}
        </div>
      ) : null}
      {reviewItemId && !phone ? <span className="text-sm font-semibold text-on-surface-variant">In review</span> : null}
      {phone ? <AnswerPage {...props} /> : <AnswerPanel {...props} />}
      {reviewItemId && !phone ? <div className="pb-4">{queueLink}</div> : null}
    </div>
  )
}
