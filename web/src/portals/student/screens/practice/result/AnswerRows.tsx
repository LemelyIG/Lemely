/* Hallmark · pre-emit critique: P4 H4 E4 S4 R5 V3 */
// web/src/portals/student/screens/practice/result/AnswerRows.tsx  (.qr2 rows)
import { cn } from "@/lib/utils"
import { H2Row, HairRow, HairRows } from "@/components/redesign"
import type { AnswerRowView } from "./practiceResultModel"

const MARK: Record<AnswerRowView["tone"], string> = {
  full: "bg-success-container text-success-text",
  part: "bg-[color-mix(in_oklch,var(--grade-c)_16%,var(--md-surface-container-lowest))] text-grade-c-shell",
  zero: "bg-error-container text-on-error-container",
}

export function AnswerRows({ rows, onOpen }: { rows: AnswerRowView[]; onOpen: (ref: string) => void }) {
  if (rows.length === 0) {
    return <p className="m-0 font-sans text-[14px] text-on-surface-variant">No questions in this set.</p>
  }
  return (
    <section className="grid">
      <H2Row title="Your answers" />
      <HairRows aria-label="Your answers">
        {rows.map((r) => (
          <HairRow
            key={r.questionRef}
            leading={<span className="w-[34px] font-mono text-[13px] font-bold text-on-surface-variant">Q{r.position}</span>}
            title={r.title}
            sub={r.sub ? <span className="text-on-surface-variant">{r.sub}</span> : undefined}
            trailing={<span className={cn("rounded-[8px] px-2 py-[3px] font-mono text-[14px] font-bold", MARK[r.tone])}>{r.mark}</span>}
            onClick={() => onOpen(r.questionRef)}
          />
        ))}
      </HairRows>
    </section>
  )
}
