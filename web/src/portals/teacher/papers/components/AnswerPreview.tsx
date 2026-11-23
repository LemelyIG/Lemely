/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretLeft, CaretRight, X } from "@phosphor-icons/react"
import type { Ref } from "react"
import type { ExamAnswer } from "@/lib/classExamTypes"
import { cn } from "@/lib/utils"

const ICON_BUTTON =
  "grid size-11 flex-none place-items-center rounded-[14px] bg-primary-container text-primary disabled:opacity-45 motion-safe:transition-colors motion-safe:duration-150 [@media(hover:hover)]:enabled:hover:bg-primary-container/80 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"

/**
 * One student's answer to one question, read-only (frames X6, F_X7 side panel, M_answer): who, the topic, the
 * mark and the paper code in mono, the transcribed answer and the mark as awarded. Previous and Next walk the
 * answers of the same question; Close, when given, puts the panel away. Editing a mark arrives with the review
 * panel in Task 15, so nothing here changes one. `headingRef` lets the owner move focus here when the panel opens.
 */
export function AnswerPreview({
  answer,
  topic,
  code,
  onPrev,
  onNext,
  onClose,
  headingRef,
}: {
  answer: ExamAnswer
  topic: string | null
  code: string
  onPrev?: () => void
  onNext?: () => void
  onClose?: () => void
  headingRef?: Ref<HTMLHeadingElement>
}) {
  const blank = answer.awarded === null
  return (
    <aside aria-label="Answer" className="flex min-h-0 flex-col gap-2.5 bg-surface-container-lowest p-5 md:border-s md:border-outline-variant">
      <div className="flex items-center gap-2.5">
        <div className="min-w-0 flex-1">
          <h2 ref={headingRef} tabIndex={-1} className="text-[21px] leading-[1.25] font-bold outline-none">
            {answer.displayName}
          </h2>
          <div className="font-mono text-[12.5px] font-semibold text-on-surface-variant">
            {topic ?? "Question"} · {blank ? "blank" : `${answer.awarded}/${answer.maximum}`} · {code}
          </div>
        </div>
        <button type="button" aria-label="Previous answer" disabled={!onPrev} onClick={onPrev} className={ICON_BUTTON}>
          <CaretLeft aria-hidden />
        </button>
        <button type="button" aria-label="Next answer" disabled={!onNext} onClick={onNext} className={ICON_BUTTON}>
          <CaretRight aria-hidden />
        </button>
        {onClose ? (
          <button type="button" aria-label="Close answer" onClick={onClose} className={cn(ICON_BUTTON, "max-md:hidden")}>
            <X aria-hidden />
          </button>
        ) : null}
      </div>
      <div className="grid gap-0.5 rounded-[14px] bg-surface-container-lowest px-3.5 py-2.5 shadow-[inset_0_0_0_1px_var(--color-outline)]">
        <p className="whitespace-pre-wrap font-sans text-[16px] leading-6 text-on-surface italic">
          {answer.studentAnswer ?? (blank ? "Left blank" : "No transcript for this answer")}
        </p>
      </div>
      <div className="font-display text-[34px] leading-none font-extrabold text-primary">
        {answer.awarded ?? "–"}
        <small className="text-[18px] text-on-surface-variant">/{answer.maximum}</small>
      </div>
    </aside>
  )
}
