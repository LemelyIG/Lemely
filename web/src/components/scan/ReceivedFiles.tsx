/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { formatFileSize } from "@/components/ui/file-drop"
import { Icon } from "./scanIcons"

export interface ReceivedFile { key: string; name: string; size: number; skipped: string | null; state: "sending" | "sent" | "failed"
  /** An object url of the first page, drawn in the browser; absent until ready. */
  thumb?: string }

function detail(f: ReceivedFile): string {
  if (f.skipped) return `skipped · ${f.skipped}`
  if (f.state === "sending") return `sending · ${formatFileSize(f.size)}`
  if (f.state === "failed") return "couldn’t send"
  return `1 paper · ${formatFileSize(f.size)}`
}

/** What the teacher handed over and what happened to each file (mock `.recv`). */
export function ReceivedFiles({ files, note }: { files: ReceivedFile[]; note: string }) {
  const received = files.filter((f) => !f.skipped && f.state !== "failed").length
  return (
    <div className="grid gap-3 rounded-card bg-surface-container-lowest px-5 py-5 ring-1 ring-inset ring-outline-variant">
      <div className="flex items-center gap-3" role="status">
        {received > 0 ? <span className="grid size-10 place-items-center rounded-pill bg-success text-on-primary"><Icon.Tick /></span> : null}
        <b className="text-display-md text-primary">{received > 0 ? `${received} ${received === 1 ? "file" : "files"} received` : "No files sent"}</b>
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
            <small className="flex-none font-mono text-xs font-semibold text-on-surface-variant">{detail(f)}</small>
          </li>
        ))}
      </ul>
      <p className="text-dense-lg text-on-surface-variant">{note}</p>
    </div>
  )
}
