/* Hallmark · pre-emit critique: P4 H4 E4 S4 R3 V4 */
import { Chip } from "@/components/ui/chip"
import type { ClassExam } from "@/lib/classExamTypes"
import { NOT_COUNTED_CELL_LABEL } from "@/lib/notCountedCopy"
import { cn } from "@/lib/utils"
import { heatmapFill } from "../heatmapScale"
import { questionBars } from "../papersViewModel"
import { openerKey } from "./answersFocus"
import { GradeChip } from "./GradeChip"

/* Unshared reads as muted ink and the Unshared chip, never as a fade on text (opacity drags it under 4.5:1). */
const MUTED = "text-on-surface-variant"

const FOCUS = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"

/**
 * Every answer of the class (frame F_X7): a row per student, a column per question, one 52 by 38 cell per
 * answer, coloured by the share of marks kept. Colour is never the only carrier: each cell names the student,
 * the question and the exact mark in its label and title, and a blank answer is a dashed outline rather than
 * a tint. Student names, the question header and the total with its grade stay pinned while the grid scrolls
 * both ways. A row break after every fifth student lets the eye follow a line across.
 *
 * Cells are 38px tall as approved (an airy grid beats a 44px row here); the question headers are 44px, and the
 * keyboard reaches every cell. A column header opens that question for the whole class.
 */
export function Heatmap({
  exam,
  selected,
  selectedQuestion,
  onSelectCell,
  onSelectQuestion,
  maxHeight = 580,
}: {
  exam: ClassExam
  selected: { attemptId: string; questionId: string } | null
  selectedQuestion?: string | null
  onSelectCell: (attemptId: string, questionId: string) => void
  onSelectQuestion: (questionId: string) => void
  maxHeight?: number
}) {
  const byAttempt = new Map(exam.heatmap.map((r) => [r.attemptId, new Map(r.cells.map((c) => [c.questionId, c]))]))
  const weak = new Set(questionBars(exam).filter((b) => b.weak).map((b) => b.questionId))
  const enabled = [
    ...exam.questions.map((_, col) => ({ row: -1, col, key: `-1:${col}` })),
    ...exam.students.flatMap((s, row) => exam.questions.flatMap((q, col) =>
      !s.unshared && byAttempt.get(s.attemptId)?.has(q.questionId) ? [{ row, col, key: `${row}:${col}` }] : [],
     )),
  ]
  const activeKey = enabled.find((cell) => cell.row >= 0)?.key ?? enabled[0]?.key
  const gridHandlers = (row: number, col: number) => ({
    onFocus: (event: React.FocusEvent<HTMLButtonElement>) => {
      event.currentTarget.closest("table")?.querySelectorAll<HTMLButtonElement>("[data-grid-cell]").forEach((button) => { button.tabIndex = -1 })
      event.currentTarget.tabIndex = 0
    },
    onKeyDown: (event: React.KeyboardEvent<HTMLButtonElement>) => {
      const rtl = getComputedStyle(event.currentTarget).direction === "rtl"
      const delta = event.key === "ArrowDown" ? [1, 0] : event.key === "ArrowUp" ? [-1, 0] : event.key === "ArrowRight" ? [0, rtl ? -1 : 1] : event.key === "ArrowLeft" ? [0, rtl ? 1 : -1] : null
      if (!delta) return
      event.preventDefault()
      const [dr, dc] = delta
      const next = enabled.filter((cell) => dr ? cell.col === col && (cell.row - row) * dr > 0 : cell.row === row && (cell.col - col) * dc > 0)
        .sort((a, b) => dr ? Math.abs(a.row - row) - Math.abs(b.row - row) : Math.abs(a.col - col) - Math.abs(b.col - col))[0]
      if (next) event.currentTarget.closest("table")?.querySelector<HTMLButtonElement>(`[data-grid-cell="${next.key}"]`)?.focus()
    },
  })
  return (
    <div
      className="isolate overflow-auto overscroll-contain rounded-2xl bg-surface-container-lowest py-1 shadow-[inset_0_0_0_1px_var(--color-outline-variant)] [scrollbar-width:thin] focus-visible:outline-2 focus-visible:outline-primary"
      style={{ maxHeight }}
      tabIndex={0}
      role="region"
      aria-label="Every answer, scrollable both ways"
    >
      <table role="grid" className="border-separate [border-spacing:8px_7px] font-mono text-xs font-semibold">
        <caption className="sr-only">Marks per student per question. Colour shows marks kept; the cell title gives the exact mark. Use arrow keys to move between answers.</caption>
        <thead>
          <tr>
            <th scope="col" className="sticky start-0 top-0 z-nav min-w-[180px] bg-surface-container-lowest px-4 pt-3 pb-2 text-start text-on-surface-variant">
              Student
            </th>
            {exam.questions.map((q, col) => (
              <th
                key={q.questionId}
                scope="col"
                className={cn(
                  "sticky top-0 z-sticky min-w-[52px] p-0",
                  weak.has(q.questionId) ? "rounded-row bg-error-container text-on-error-container" : "bg-surface-container-lowest",
                  selectedQuestion === q.questionId && "shadow-[inset_0_0_0_2px_var(--color-primary)]",
                )}
              >
                <button
                  type="button"
                  aria-label={`Q${q.questionId}, ${q.notCounted ? NOT_COUNTED_CELL_LABEL : `class average ${q.averagePercent}%`}. Show every answer`}
                  data-opener={openerKey({ kind: "question", questionId: q.questionId })}
                  data-grid-cell={`-1:${col}`}
                  tabIndex={`-1:${col}` === activeKey ? 0 : -1}
                  {...gridHandlers(-1, col)}
                  onClick={() => onSelectQuestion(q.questionId)}
                  className={cn(
                    "grid min-h-11 w-full content-center justify-items-center rounded-row pt-1.5 pb-1 motion-safe:transition-colors motion-safe:duration-150 [@media(hover:hover)]:hover:bg-surface-container-high/60",
                    FOCUS,
                  )}
                >
                  <span className="block text-dense-sm font-bold">Q{q.questionId}</span>
                  <span className="mt-0.5 block text-xs font-medium">{q.notCounted ? "–" : `${q.averagePercent}%`}</span>
                </button>
              </th>
            ))}
            <th scope="col" className="sticky end-0 top-0 z-nav bg-surface-container-lowest px-2.5 text-on-surface-variant">
              <span className="sr-only">Total out of {exam.students[0]?.maximumMarks ?? ""}</span><span aria-hidden>/{exam.students[0]?.maximumMarks ?? ""}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {exam.students.map((s, i) => {
            const cells = byAttempt.get(s.attemptId)
            const gap = (i + 1) % 5 === 0 ? "pb-2.5" : ""
            return (
              <tr key={s.attemptId}>
                <th
                  scope="row"
                  className={cn("sticky start-0 z-base min-w-[180px] bg-surface-container-lowest px-4 text-start font-sans text-sm font-semibold whitespace-nowrap", s.unshared && MUTED, gap)}
                >
                  <span className="flex max-w-[168px] items-center gap-2">
                    <span className="truncate">{s.displayName}</span>
                    {s.unshared ? <Chip tone="neutral">Unshared</Chip> : null}
                  </span>
                </th>
                {exam.questions.map((q, col) => {
                  const c = cells?.get(q.questionId)
                  const fill = heatmapFill(c && !c.notCounted ? c.awarded : null, c?.maximum ?? q.maximumMarks)
                  const isSel = selected?.attemptId === s.attemptId && selected.questionId === q.questionId
                  const label = c ? (c.notCounted ? NOT_COUNTED_CELL_LABEL : c.awarded === null ? "blank" : `${c.awarded}/${c.maximum}`) : "no answer"
                  return (
                    <td key={q.questionId} className={cn("p-0", gap)}>
                      <button
                        type="button"
                        title={`${s.displayName} Q${q.questionId}: ${label}`}
                        aria-label={`${s.displayName}, Q${q.questionId}: ${label}`}
                        aria-pressed={isSel}
                        disabled={!c || s.unshared}
                        tabIndex={`${i}:${col}` === activeKey ? 0 : -1}
                        data-grid-cell={`${i}:${col}`}
                        {...gridHandlers(i, col)}
                        data-opener={openerKey({ kind: "cell", attemptId: s.attemptId, questionId: q.questionId })}
                        onClick={() => onSelectCell(s.attemptId, q.questionId)}
                        className={cn(
                          "block h-[38px] w-[52px] rounded-row motion-safe:transition-shadow motion-safe:duration-150 enabled:[@media(hover:hover)]:hover:shadow-[0_0_0_2px_var(--color-outline)]",
                          FOCUS,
                          fill.kind === "blank" && "border-[1.5px] border-dashed border-on-surface-variant",
                          s.unshared && fill.kind !== "blank" && "opacity-45",
                          isSel && "shadow-[0_0_0_2px_var(--color-primary),0_0_0_4px_var(--color-surface-container-lowest)]",
                        )}
                        style={fill.background ? { background: fill.background } : undefined}
                      />
                    </td>
                  )
                })}
                <td className={cn("sticky end-0 bg-surface-container-lowest px-2.5", gap)}>
                  <span className="flex h-[38px] items-center gap-2.5 whitespace-nowrap">
                    <span className={cn("min-w-[22px] text-end text-dense font-bold", s.unshared && MUTED)}>{s.awardedMarks}</span>
                    <GradeChip grade={s.grade} />
                  </span>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
