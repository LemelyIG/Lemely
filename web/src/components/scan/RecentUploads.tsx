/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { LinkActionKind, RecentRow } from "@/lib/marking/viewModel"
import { InlineAlert } from "./InlineAlert"
import { LinkLineView, type LinkChooser } from "./LinkLine"
import { btnOutline, btnPrimary, btnTonal } from "./styles"

export type { RecentRow }

const TONE = { ok: "text-success-text", bad: "text-error", muted: "text-on-surface-variant", chip: "" } as const
const ACTION = { primary: btnPrimary, outline: btnOutline, tonal: btnTonal } as const

/** Recent uploads (mock `.rec`). L12 passes class-set rows as `extraRows`, which render first. */
export function RecentUploads({ rows, extraRows = [], loading, error, onRetry, onAction, onLinkAction, onOpenBatch, onChip, chooserFor, pendingPaperId = null }: {
  rows: RecentRow[]
  extraRows?: RecentRow[]
  loading: boolean
  error: boolean
  onRetry: () => void
  onAction: (row: RecentRow) => void
  /** A press on a single paper's "Marked as" line, other than the student picker. */
  onLinkAction: (row: RecentRow, kind: LinkActionKind) => void
  /** The title of a batch of several papers: its papers and their names. */
  onOpenBatch: (row: RecentRow) => void
  /** The "N to review" chip: where the papers to review are. */
  onChip: (to: string) => void
  /** How a single paper's student picker saves a choice. */
  chooserFor?: (row: RecentRow) => LinkChooser | undefined
  /** The paper whose action is in flight; its button waits. */
  pendingPaperId?: string | null
}) {
  const all = [...extraRows, ...rows]
  return (
    <section className="grid gap-1.5">
      <h2 className="mb-1.5 text-display-sm">Recent uploads</h2>
      {error ? <InlineAlert action={{ label: "Try again", onClick: onRetry }}>Couldn’t check on papers already being marked.</InlineAlert> : null}
      {loading ? (
        <div className="grid gap-2" aria-busy="true">{[0, 1, 2].map((i) => <span key={i} className="h-14 rounded-row bg-surface-container motion-safe:animate-pulse" />)}</div>
      ) : all.length === 0 && !error ? (
        <p className="text-on-surface-variant">Papers you upload show here while they’re marked.</p>
      ) : (
        <ul className="grid">
          {all.map((row) => (
            <li key={row.key} className="grid grid-cols-1 items-center gap-2 border-b border-outline-variant px-1 py-3.5 tablet:grid-cols-[1fr_200px_160px] tablet:gap-4">
              <div className="min-w-0">
                {row.batchId && (row.paperCount ?? 1) > 1 ? (
                  <button type="button" className="block max-w-full min-h-11 truncate text-left text-md font-bold underline-offset-2 hover:underline" aria-label={`Check names for ${row.title}`} onClick={() => onOpenBatch(row)}>{row.title}</button>
                ) : (
                  <b className="block truncate text-md font-bold">{row.title}</b>
                )}
                <div className="font-mono text-dense-sm font-semibold text-on-surface-variant">{row.sub}</div>
                {row.link ? <LinkLineView className="mt-2" line={row.link} onAction={(kind) => onLinkAction(row, kind)} chooser={chooserFor?.(row)} /> : null}
              </div>
              <div>
                {row.status.tone === "chip" ? (
                  <span className="inline-flex rounded-chip bg-error-container px-2.5 py-0.5 text-dense-sm font-semibold text-on-error-container">{row.status.text}</span>
                ) : (
                  <div className="grid gap-1.5">
                    {row.status.bar !== undefined ? (
                      <div className="h-1.5 overflow-hidden rounded-bar bg-surface-container-high"><b className="block h-full origin-left rtl:origin-right bg-primary transition-transform duration-500 ease-out motion-reduce:transition-none" style={{ transform: `scaleX(${row.status.bar})` }} /></div>
                    ) : null}
                    <span className={`font-mono text-dense-sm font-semibold ${TONE[row.status.tone]}`}>{row.status.text}</span>
                    {row.chip ? (
                      <button type="button" className="inline-flex min-h-11 items-center justify-self-start rounded-chip bg-error-container px-2.5 text-dense-sm font-semibold text-on-error-container" onClick={() => onChip(row.chip!.to)}>{row.chip.text}</button>
                    ) : null}
                  </div>
                )}
              </div>
              {row.action ? (
                <button type="button" className={`${ACTION[row.action.tone]} justify-self-start tablet:justify-self-end`} aria-label={`${row.action.label}, ${row.title}`} disabled={pendingPaperId !== null && row.paperId === pendingPaperId} onClick={() => onAction(row)}>
                  {row.action.label}
                </button>
              ) : <span />}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
