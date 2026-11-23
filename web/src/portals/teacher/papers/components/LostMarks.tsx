/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import type { LostMarkModel } from "../papersViewModel"
import { openerKey } from "./answersFocus"

const tonal = "border-0 bg-primary-container text-on-primary-container hover:bg-primary-container"

function Track({ q, thin }: { q: LostMarkModel; thin?: boolean }) {
  return (
    <span className={cn("block overflow-hidden rounded bg-surface-container-high", thin ? "mt-1.5 h-2" : "h-2")}>
      <b className={cn("block h-full rounded", q.weak ? "bg-error" : "bg-primary")} style={{ width: `${q.averagePercent}%` }} />
    </span>
  )
}

function RowBody({ q }: { q: LostMarkModel }) {
  return (
    <>
      <span className="font-mono text-[15px] font-bold text-primary">{q.label}</span>
      <span className="min-w-0">
        <span className="block truncate text-[15px] font-bold">{q.topic}</span>
        <Track q={q} thin />
      </span>
      <span className={cn("text-end font-display text-[24px] leading-none font-extrabold tabular-nums", q.weak ? "text-error" : "text-primary")}>
        {q.averagePercent}%
      </span>
    </>
  )
}

const ROW = "grid min-h-11 w-full grid-cols-[44px_minmax(0,1fr)_56px] items-center gap-3 rounded-[14px] px-3 py-2.5 text-start"

/**
 * Where the class lost marks: three cards with See answers / Assign practice, or rows beside the answers pane.
 * Without `onSeeAnswers` nothing here opens answers: the rows are plain text, not buttons, and the cards drop
 * See answers and keep Assign practice. Each opener marks itself so focus can return to it when the answers close.
 */
export function LostMarks({
  items,
  layout,
  selectedId,
  onSeeAnswers,
  onAssign,
}: {
  items: LostMarkModel[]
  layout: "cards" | "rows"
  selectedId?: string
  onSeeAnswers?: (questionId: string) => void
  onAssign: () => void
}) {
  if (layout === "rows") {
    return (
      <ul className="grid gap-0.5">
        {items.map((q) => {
          const selected = q.questionId === selectedId
          return (
            <li key={q.questionId}>
              {onSeeAnswers ? (
                <button
                  type="button"
                  aria-pressed={selected}
                  data-opener={openerKey({ kind: "question", questionId: q.questionId })}
                  onClick={() => onSeeAnswers(q.questionId)}
                  className={cn(
                    ROW,
                    "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-safe:transition-colors motion-safe:duration-150",
                    selected
                      ? "bg-surface-container-lowest shadow-[inset_0_0_0_2px_var(--color-primary)]"
                      : "[@media(hover:hover)]:hover:bg-surface-container-low",
                  )}
                >
                  <RowBody q={q} />
                </button>
              ) : (
                <div className={ROW}>
                  <RowBody q={q} />
                </div>
              )}
            </li>
          )
        })}
      </ul>
    )
  }
  return (
    <div className="grid grid-cols-1 gap-3.5 md:grid-cols-3">
      {items.map((q) => (
        <div key={q.questionId} className="grid min-w-0 gap-2.5 rounded-[20px] bg-surface-container-lowest p-4 shadow-[inset_0_0_0_1px_var(--color-outline-variant)]">
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-[15px] font-bold text-primary">{q.label}</span>
            <span className="min-w-0 flex-1 text-[15px] font-bold">{q.topic}</span>
            <span className={cn("font-display text-[24px] leading-none font-extrabold tabular-nums", q.weak ? "text-error" : "text-primary")}>
              {q.averagePercent}%
            </span>
          </div>
          <Track q={q} />
          <div className="flex gap-1.5">
            {onSeeAnswers ? (
              <Button
                size="sm"
                variant="secondary"
                className={cn("flex-1", tonal)}
                data-opener={openerKey({ kind: "question", questionId: q.questionId })}
                onClick={() => onSeeAnswers(q.questionId)}
              >
                See answers
              </Button>
            ) : null}
            <Button size="sm" variant="secondary" className="flex-1" onClick={onAssign}>
              Assign practice
            </Button>
          </div>
        </div>
      ))}
    </div>
  )
}
