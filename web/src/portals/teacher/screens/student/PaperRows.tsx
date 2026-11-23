/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { type ReactNode } from "react"
import { ListGroup, ListRow } from "@/components/ui/list-group"
import { TableOrList } from "@/components/ui/table-or-list"
import { SectionTitle } from "../../papers/components/SectionTitle"
import { GradeChip } from "../../papers/components/GradeChip"
import type { PaperRowModel } from "../../papers/studentDetailViewModel"

/**
 * Every paper this student sat, newest first (S8): hairline rows, or the native list on a phone app. `action` is
 * the control at the end of a row; without it the row has no action column at all. `footer` sits under the rows.
 */
export function PaperRows({
  rows,
  footer,
  action,
}: {
  rows: PaperRowModel[]
  footer?: ReactNode
  action?: (row: PaperRowModel) => ReactNode
}) {
  return (
    <section className="grid content-start gap-2.5 rounded-[24px] bg-surface-container-lowest px-5 py-[18px] shadow-[inset_0_0_0_1px_var(--color-outline-variant)]">
      <SectionTitle title="Papers" />
      <TableOrList
        label="Papers"
        storageKey="lemely.studentAttempts.view"
        list={
          <ListGroup>
            {rows.map((p) => (
              <ListRow
                key={p.key}
                title={p.title}
                subtitle={`${p.when}${p.toReview ? ` · ${p.toReview}` : ""}`}
                trailing={
                  <span className="flex items-center gap-2">
                    <span className="font-mono text-[15px] font-bold tabular-nums text-on-surface">
                      {p.marks}
                      <small className="text-on-surface-variant">/{p.outOf}</small>
                    </span>
                    <GradeChip grade={p.grade} />
                    {action?.(p)}
                  </span>
                }
              />
            ))}
          </ListGroup>
        }
        table={
          <ul className="grid">
            {rows.map((p, i) => (
              <li key={p.key} className={i ? "shadow-[0_-1px_0_var(--color-outline-variant)]" : ""}>
                <div
                  className={
                    action
                      ? "grid grid-cols-[minmax(0,1fr)_auto_auto_auto] items-center gap-3.5 px-1.5 py-2.5 md:grid-cols-[minmax(0,1fr)_90px_44px_auto]"
                      : "grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-3.5 px-1.5 py-2.5 md:grid-cols-[minmax(0,1fr)_90px_44px]"
                  }
                >
                  <div className="min-w-0">
                    <b className="block truncate text-[15px] font-bold">{p.title}</b>
                    <div className="font-mono text-[12px] font-semibold text-on-surface-variant">
                      {p.when}
                      {p.toReview ? (
                        <>
                          {" · "}
                          <span className="text-error">{p.toReview}</span>
                        </>
                      ) : null}
                    </div>
                  </div>
                  <span className="text-end font-mono text-[15px] font-bold tabular-nums">
                    {p.marks}
                    <small className="text-on-surface-variant">/{p.outOf}</small>
                  </span>
                  <GradeChip grade={p.grade} />
                  {action ? <span>{action(p)}</span> : null}
                </div>
              </li>
            ))}
          </ul>
        }
      />
      {footer}
    </section>
  )
}
