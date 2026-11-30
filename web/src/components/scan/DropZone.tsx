/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useRef } from "react"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import { SCAN_ACCEPT } from "@/lib/scanAccept"
import { InlineAlert } from "./InlineAlert"
import { Icon } from "./scanIcons"
import { btnPrimary } from "./styles"

/** `drop` is the desktop wording, `pick` the phone's: a phone has nothing to drag from. */
const COPY = {
  teacher: {
    drop: "Drop scanned papers here",
    pick: "Add scanned papers",
    body: "One student’s paper, or a whole class set in one PDF.",
    note: "For a class set, make sure each student’s name is on their cover page.",
  },
  student: { drop: "Drop your paper here", pick: "Add your paper", body: "One paper, as a PDF or photos of every page.", note: null },
}

/** The desktop drop target (mock `.drop`). On a phone or tablet the same panel is a plain file
 * and photo picker: no dashed drop outline and no wording about dragging. Desktop never gets a camera. */
const DROP_OUTLINE = "ring-2 ring-inset ring-outline outline-2 -outline-offset-10 outline-dashed outline-inverse-primary"
const PICK_OUTLINE = "ring-1 ring-inset ring-outline-variant"

export function DropZone({ role, onFiles, onPickScheme, schemeName, error }: {
  role: "student" | "teacher"
  onFiles: (files: File[]) => void
  onPickScheme: () => void
  schemeName: string | null
  error: string | null
}) {
  const input = useRef<HTMLInputElement>(null)
  const touch = useCameraAllowed()
  return (
    <div className={`grid justify-items-center gap-3 rounded-sheet bg-surface-container-lowest text-center ${touch ? `p-6 ${PICK_OUTLINE}` : `p-11 ${DROP_OUTLINE}`}`}>
      <span className="text-primary"><Icon.Upload /></span>
      <h2 className="text-display-md">{touch ? COPY[role].pick : COPY[role].drop}</h2>
      <p className="max-w-[52ch] text-on-surface-variant">{COPY[role].body}</p>
      {COPY[role].note ? <p className="max-w-[52ch] text-sm text-on-surface-variant">{COPY[role].note}</p> : null}
      <button type="button" className={btnPrimary} onClick={() => input.current?.click()}>Choose files</button>
      <button type="button" className="min-h-11 text-md font-bold text-primary" onClick={onPickScheme}>
        {schemeName ? `Mark scheme: ${schemeName}` : "Add your own mark scheme (optional)"}
      </button>
      <span className="font-mono text-xs font-semibold text-on-surface-variant">PDF, JPG or PNG · up to 25 MB</span>
      {error ? <div className="w-full"><InlineAlert>{error}</InlineAlert></div> : null}
      <input ref={input} type="file" accept={SCAN_ACCEPT} multiple hidden onChange={(e) => { const f = [...(e.target.files ?? [])]; e.target.value = ""; if (f.length) onFiles(f) }} />
    </div>
  )
}
