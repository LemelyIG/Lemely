/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useRef } from "react"
import { DROP_ZONE_COPY } from "@/lib/marking/linkCopy"
import { SCAN_ACCEPT } from "@/lib/scanAccept"
import { InlineAlert } from "./InlineAlert"
import { Icon } from "./scanIcons"
import { btnPrimary } from "./styles"

const COPY = {
  teacher: {
    title: "Drop scanned papers here",
    body: DROP_ZONE_COPY.line1,
    note: DROP_ZONE_COPY.line2,
  },
  student: { title: "Drop your paper here", body: "One paper, as a PDF or photos of every page.", note: null },
}

/** The desktop drop target (mock `.drop`). Desktop never gets a camera. */
export function DropZone({ role, onFiles, onPickScheme, schemeName, error, noClasses = false, onGoToClasses }: {
  role: "student" | "teacher"
  onFiles: (files: File[]) => void
  onPickScheme: () => void
  schemeName: string | null
  error: string | null
  /** A teacher with no classes: papers are still marked, but nothing can link to a student. */
  noClasses?: boolean
  /** Opens the classes page without a full reload; the link still works without it. */
  onGoToClasses?: () => void
}) {
  const input = useRef<HTMLInputElement>(null)
  return (
    <div className="grid justify-items-center gap-3 rounded-sheet bg-surface-container-lowest p-11 text-center ring-2 ring-inset ring-outline outline-2 -outline-offset-10 outline-dashed outline-inverse-primary">
      <span className="text-primary"><Icon.Upload /></span>
      <h2 className="text-display-md">{COPY[role].title}</h2>
      <p className="max-w-[52ch] text-on-surface-variant">{COPY[role].body}</p>
      {COPY[role].note ? <p className="max-w-[52ch] text-sm text-on-surface-variant">{COPY[role].note}</p> : null}
      <button type="button" className={btnPrimary} onClick={() => input.current?.click()}>Choose files</button>
      <button type="button" className="min-h-11 min-w-0 max-w-full text-md font-bold text-primary [overflow-wrap:anywhere]" onClick={onPickScheme}>
        {schemeName ? `Mark scheme: ${schemeName}` : "Add your own mark scheme (optional)"}
      </button>
      <span className="font-mono text-xs font-semibold text-on-surface-variant">PDF, JPG or PNG · up to 25 MB</span>
      {noClasses && role === "teacher" ? (
        <p className="max-w-[52ch] text-sm font-semibold">
          {DROP_ZONE_COPY.noClasses}{" "}
          <a
            href="/teacher/classes"
            className="inline-flex min-h-11 items-center text-primary underline-offset-2 hover:underline"
            onClick={(e) => {
              if (!onGoToClasses) return
              e.preventDefault()
              onGoToClasses()
            }}
          >
            {DROP_ZONE_COPY.goToClasses}
          </a>
        </p>
      ) : null}
      {error ? <div className="w-full"><InlineAlert>{error}</InlineAlert></div> : null}
      <input ref={input} type="file" accept={SCAN_ACCEPT} multiple hidden onChange={(e) => { const f = [...(e.target.files ?? [])]; e.target.value = ""; if (f.length) onFiles(f) }} />
    </div>
  )
}
