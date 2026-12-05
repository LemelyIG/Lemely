/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V3 */
import type { SummaryLine } from "../model/subjectModel"
import { gradeTextClass } from "./gradeTone"

function Grade({ grade }: { grade: string }) {
  return <b className={`ms-1 font-display text-lg font-extrabold ${gradeTextClass(grade)}`}>{grade}</b>
}

/** The mock's `.tgt` line: Predicted, Target, paper count. */
export function SubjectSummary({ line }: { line: SummaryLine }) {
  const parts = [
    <span key="p">
      Predicted <Grade grade={line.predicted} />
    </span>,
    line.target ? (
      <span key="t">
        Target <Grade grade={line.target} />
      </span>
    ) : null,
    <span key="n">{line.papers}</span>,
  ].filter(Boolean)
  return (
    <p className="m-0 flex flex-wrap items-baseline gap-x-4 gap-y-1 text-sm font-medium text-on-surface-variant">
      {parts.map((part, i) => (
        <span key={i} className="inline-flex items-baseline">
          {i > 0 ? (
            <span aria-hidden="true" className="me-4 text-outline">
              ·
            </span>
          ) : null}
          {part}
        </span>
      ))}
    </p>
  )
}
