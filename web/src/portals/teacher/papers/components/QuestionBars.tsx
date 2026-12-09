/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { NOT_COUNTED_CELL_LABEL } from "@/lib/notCountedCopy"
import { cn } from "@/lib/utils"
import type { LostMarkModel } from "../papersViewModel"
import { openerKey } from "./answersFocus"

function Row({ q }: { q: LostMarkModel }) {
  return (
    <>
      <span className={cn("font-mono text-sm font-bold", q.weak && "text-error")}>{q.label}</span>
      <span className="min-w-0">
        <span className="block truncate text-dense-sm font-semibold text-on-surface-variant">{q.topic}</span>
        <span className="mt-1 block h-2.5 overflow-hidden rounded-bar bg-surface-container-high">
          <b className={cn("block h-full rounded-bar", q.weak ? "bg-error" : "bg-primary")} style={{ width: q.notCounted ? 0 : `${q.averagePercent}%` }} />
        </span>
      </span>
      <span className="text-end font-mono text-dense font-bold tabular-nums">{q.notCounted ? "–" : `${q.averagePercent}%`}</span>
    </>
  )
}

const ROW = "grid min-h-11 w-full grid-cols-[44px_minmax(0,1fr)_46px] items-center gap-3 rounded-chip px-1 py-2 text-start"

/**
 * Phone view of the class by question (mock .qb): average per question, weak ones in red. Each row opens its
 * answers when `onSelect` is given; without it the rows are plain text.
 */
export function QuestionBars({ bars, onSelect }: { bars: LostMarkModel[]; onSelect?: (questionId: string) => void }) {
  return (
    <ul aria-label="By question" className="grid">
      {bars.map((q) => (
        <li key={q.questionId}>
          {onSelect ? (
            <button
              type="button"
              data-opener={openerKey({ kind: "question", questionId: q.questionId })}
              onClick={() => onSelect(q.questionId)}
              aria-label={`Question ${q.label}, ${q.topic}, ${q.notCounted ? NOT_COUNTED_CELL_LABEL : `class average ${q.averagePercent}%`}`}
              className={cn(
                ROW,
                "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-safe:transition-colors motion-safe:duration-150 [@media(hover:hover)]:hover:bg-surface-container-low",
              )}
            >
              <Row q={q} />
            </button>
          ) : (
            <div className={ROW}>
              <Row q={q} />
            </div>
          )}
        </li>
      ))}
    </ul>
  )
}
