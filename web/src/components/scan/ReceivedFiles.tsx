/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CircleNotch } from "@phosphor-icons/react"
import { formatFileSize } from "@/components/ui/file-drop"
import { receivedSummary } from "@/lib/marking/receivedSummary"
import { Icon } from "./scanIcons"

export interface ReceivedFile { key: string; name: string; size: number; skipped: string | null; state: "sending" | "sent" | "failed"
  /** An object url of the first page, drawn in the browser; absent until ready. */
  thumb?: string
  /** Share of the file sent so far, 0 to 1, while it is sending; absent when the size is not known. */
  progress?: number }

function detail(f: ReceivedFile): string {
  if (f.skipped) return `skipped · ${f.skipped}`
  if (f.state === "sending") return f.progress === undefined ? `sending · ${formatFileSize(f.size)}` : `sending · ${Math.round(f.progress * 100)}%`
  if (f.state === "failed") return "couldn’t send"
  return `1 paper · ${formatFileSize(f.size)}`
}

/** What the teacher handed over and what happened to each file (mock `.recv`). */
export function ReceivedFiles({ files, note, onRetry }: {
  files: ReceivedFile[]
  note: string
  /** Offered on a file that could not be sent; it goes up again into the same upload. */
  onRetry?: (key: string) => void
}) {
  const summary = receivedSummary(files)
  return (
    <div className="grid gap-3 rounded-card bg-surface-container-lowest px-5 py-5 ring-1 ring-inset ring-outline-variant">
      <div className="flex items-center gap-3" role="status" data-state={summary.tone}>
        {summary.tone === "done" ? (
          <span className="grid size-10 place-items-center rounded-pill bg-success text-on-primary"><Icon.Tick /></span>
        ) : summary.tone === "sending" ? (
          <span aria-hidden className="grid size-10 place-items-center rounded-pill bg-primary-container text-primary">
            <CircleNotch weight="bold" className="size-5 motion-safe:animate-spin" />
          </span>
        ) : null}
        <b className="text-display-md text-primary">{summary.headline}</b>
      </div>
      <ul className="rounded-button bg-surface-container-low">
        {files.map((f) => (
          <li key={f.key} className={`flex flex-col gap-0.5 border-t border-outline-variant px-3.5 py-2 text-sm first:border-t-0 tablet:flex-row tablet:items-center tablet:justify-between tablet:gap-3 ${f.skipped ? "text-on-surface-variant" : ""}`}>
            <span className="flex min-w-0 items-center gap-2.5">
              <span className="grid h-10 w-8 flex-none place-items-center overflow-hidden rounded bg-surface-container ring-1 ring-inset ring-outline-variant/60" aria-hidden>
                {f.thumb ? <img src={f.thumb} alt="" className="size-full object-cover object-top" /> : null}
              </span>
              <span className="min-w-0 truncate">{f.name}</span>
            </span>
            <span className="flex flex-none items-center gap-3">
              {f.state === "sending" && !f.skipped && f.progress !== undefined ? (
                <span
                  role="progressbar"
                  aria-label={`Sending ${f.name}`}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.round(f.progress * 100)}
                  className="block h-1.5 w-28 overflow-hidden rounded-bar bg-surface-container-high"
                >
                  <b className="block h-full origin-left rtl:origin-right bg-primary transition-transform duration-200 ease-out motion-reduce:transition-none" style={{ transform: `scaleX(${f.progress})` }} />
                </span>
              ) : null}
              <small className="font-mono text-xs font-semibold text-on-surface-variant">{detail(f)}</small>
              {f.state === "failed" && !f.skipped && onRetry ? (
                <button type="button" className="min-h-11 px-1 text-sm font-bold text-primary underline-offset-2 hover:underline" aria-label={`Try again, ${f.name}`} onClick={() => onRetry(f.key)}>Try again</button>
              ) : null}
            </span>
          </li>
        ))}
      </ul>
      <p className="text-dense-lg text-on-surface-variant">{note}</p>
    </div>
  )
}
