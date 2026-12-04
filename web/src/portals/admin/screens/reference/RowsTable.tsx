/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useRef, useState } from "react"
import { ArrowDown, ArrowSquareOut, ArrowUp, CheckCircle, Lock, PencilSimple, WarningCircle } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { Chip } from "@/components/ui/chip"
import { Table, TBody, TD, TH, THead, TR } from "@/components/ui/table"
import type { DatasetId, ReferenceRow } from "@/lib/adminReference"
import { gradeChipClass } from "@/lib/grade"
import { cn } from "@/lib/utils"
import { openCorpusFile } from "./openCorpusFile"
import { canEdit, columnsFor, rowCells, rowStatus, TITLE_COLUMN, type ReferenceState } from "./referenceModel"

type Sort = Pick<ReferenceState, "sort" | "dir">

const STATUS_ICON = { ok: CheckCircle, warn: WarningCircle, info: PencilSimple, neutral: Lock } as const

function SortHeader({ label, field, sort, dir, numeric, className, onSort }: Sort & { label: string; field: string; numeric?: boolean; className?: string; onSort: (sort: Sort) => void }) {
  const on = sort === field
  const Arrow = dir === "desc" ? ArrowDown : ArrowUp
  return (
    <TH numeric={numeric} className={className} aria-sort={on ? (dir === "desc" ? "descending" : "ascending") : undefined}>
      <button
        type="button"
        onClick={() => onSort({ sort: field, dir: on && dir === "asc" ? "desc" : "asc" })}
        className={cn(
          "text-eyebrow inline-flex min-h-6 transition-colors items-center gap-1 rounded-sm hover:text-on-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary pointer-coarse:min-h-11",
          on && "text-on-surface",
        )}
      >
        {label}
        {on ? <Arrow size={12} weight="bold" aria-hidden /> : null}
      </button>
    </TH>
  )
}

/** Opens the stored file in a new tab: a five-minute link, asked for on the press and never kept. */
function OpenFile({ sha256, filename }: { sha256: string; filename: string }) {
  const [state, setState] = useState<"idle" | "busy" | { failure: string }>("idle")
  const running = useRef<AbortController | null>(null)
  // A switch of environment unmounts this, and the link with it.
  useEffect(() => () => running.current?.abort(), [])

  const open = async () => {
    const controller = new AbortController()
    running.current = controller
    setState("busy")
    const failure = await openCorpusFile(sha256, controller.signal)
    if (!controller.signal.aborted) setState(failure === null ? "idle" : { failure })
  }

  return (
    <span className="flex flex-col items-start gap-1">
      <button
        type="button"
        aria-label={`Open file ${filename}`}
        aria-busy={state === "busy" || undefined}
        disabled={state === "busy"}
        onClick={() => void open()}
        className="inline-flex min-h-6 items-center gap-1.5 rounded-sm text-dense-sm font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-55 pointer-coarse:min-h-11"
      >
        <ArrowSquareOut size={14} aria-hidden className="flex-none" />
        {state === "busy" ? "Opening…" : "Open file"}
      </button>
      <span role="alert" className="text-dense-sm text-error empty:hidden">
        {typeof state === "object" ? state.failure : null}
      </span>
    </span>
  )
}

function Source({ label, href }: { label: string; href: string | null }) {
  if (href === null) return <span className="block max-w-56 truncate font-mono text-[12px] text-on-surface-variant" title={label}>{label}</span>
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      title={label}
      className="inline-flex min-h-6 max-w-56 transition-colors items-center gap-1.5 rounded-sm font-mono text-[12px] text-on-surface-variant hover:text-primary hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary pointer-coarse:min-h-11"
    >
      <ArrowSquareOut size={14} aria-hidden className="flex-none" />
      <span className="truncate">{label}</span>
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  )
}

export function RowsTable({
  dataset,
  rows,
  names,
  sort,
  dir,
  stale,
  onSort,
  onEdit,
}: Sort & {
  dataset: DatasetId
  rows: readonly ReferenceRow[]
  /** Subject code to name. */
  names: Record<string, string>
  /** The last page, on screen while the next one loads. */
  stale: boolean
  onSort: (sort: Sort) => void
  /** Given only where writing is allowed: staging, and the server says so. */
  onEdit?: (row: ReferenceRow) => void
}) {
  const columns = columnsFor(dataset, rows)
  const title = TITLE_COLUMN[dataset]
  return (
    <div className="relative">
    {/* A refresh shows as a bar, never by fading the rows: their text keeps its contrast. */}
    <div aria-hidden="true" data-refreshing={stale || undefined} className="lm-ref-refresh" />
    <Table
      density="operate"
      tabIndex={0}
      role="region"
      aria-label="Rows"
      aria-busy={stale || undefined}
      className="rounded-none border-x-0 bg-transparent focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
    >
      <THead sticky={false}>
        <TR>
          <SortHeader label={title.label} field={title.sort} sort={sort} dir={dir} onSort={onSort} className="lm-ref-pin bg-surface-container-low" />
          {columns.map((column) =>
            column.grade ? (
              <TH key={column.id} numeric>
                <span className={cn("inline-flex min-w-7 justify-center rounded-sm px-1.5 py-0.5 font-sans text-[12px] font-extrabold leading-none tracking-normal", gradeChipClass(column.grade))}>
                  {column.grade}
                </span>
              </TH>
            ) : column.sort ? (
              <SortHeader key={column.id} label={column.label} field={column.sort} numeric={column.numeric} sort={sort} dir={dir} onSort={onSort} />
            ) : (
              <TH key={column.id} numeric={column.numeric}>
                {column.label}
              </TH>
            ),
          )}
          <TH>Source</TH>
          <TH>Status</TH>
          {onEdit ? (
            <TH>
              <span className="sr-only">Actions</span>
            </TH>
          ) : null}
        </TR>
      </THead>
      <TBody>
        {rows.map((row) => {
          const cells = rowCells(dataset, row, names)
          const status = rowStatus(row)
          const Icon = status.label === "Live" ? null : STATUS_ICON[status.tone]
          const sha256 = dataset === "corpus_files" && typeof row.row?.sha256 === "string" ? row.row.sha256 : null
          return (
            <TR key={row.keyId}>
              <th scope="row" className="lm-ref-pin px-4 py-2 text-start">
                <span className="block max-w-48 break-words font-mono text-dense-lg font-bold tabular-nums text-on-surface">{cells.title}</span>
                <span className="block max-w-48 text-dense-sm font-normal text-on-surface-variant">{cells.sub}</span>
              </th>
              {columns.map((column) => (
                <TD key={column.id} numeric={column.numeric} className="whitespace-nowrap">
                  {cells.values[column.id] ?? "–"}
                </TD>
              ))}
              <TD>{sha256 ? <OpenFile sha256={sha256} filename={cells.title} /> : <Source {...cells.source} />}</TD>
              <TD>
                <Chip tone={status.tone} className="whitespace-nowrap">
                  {Icon ? <Icon size={13} weight="bold" aria-hidden /> : null}
                  {status.label}
                </Chip>
                {status.note ? <span className="mt-1 block max-w-44 text-dense-sm text-on-surface-variant">{status.note}</span> : null}
              </TD>
              {onEdit ? (
                <TD className="text-end">
                  {canEdit(dataset, row) ? (
                    <Button variant="ghost" size="sm" className="pointer-coarse:min-h-11" onClick={() => onEdit(row)}>
                      Edit<span className="sr-only"> {cells.title}</span>
                    </Button>
                  ) : null}
                </TD>
              ) : null}
            </TR>
          )
        })}
      </TBody>
    </Table>
    </div>
  )
}
