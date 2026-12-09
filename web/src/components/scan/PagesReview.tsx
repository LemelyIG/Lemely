/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useRef, useState } from "react"
import { useCameraAllowed } from "@/lib/scan/entryMode"
import { problemAction } from "@/lib/scan/stepRules"
import { canSendPages, countLabel, firstProblem, pageLabel, type CaptureState } from "@/lib/scan/captureModel"
import { AppBar } from "./AppBar"
import { InlineAlert } from "./InlineAlert"
import { downloadUrl } from "./downloadBlob"
import { Icon } from "./scanIcons"
import { PHONE_PAGE_HEIGHT, btnPrimary } from "./styles"

/** Focus target after a pick lands here (CorrectPaper). */
export const PAGES_GRID_ID = "scan-pages-grid"

/** "Your pages": the captured pages as a grid, the first problem with a one-tap fix, and the way on. */
export function PagesReview({ capture, onBack, onEdit, onRemove, onAddPage, onNext, nextLabel = "Next: check paper", pending = false }: {
  capture: CaptureState
  onBack: () => void
  onEdit: (pageId: string) => void
  /** Drop a page that cannot be retaken (a blurry one, on a device with no camera). */
  onRemove: (pageId: string) => void
  onAddPage: () => void
  onNext: () => void
  nextLabel?: string
  /** A send is under way: the pages are being put into one file and uploaded, so nothing here may change or send again. */
  pending?: boolean
}) {
  const problem = firstProblem(capture)
  const touch = useCameraAllowed()
  const fix = problem ? problemAction(problem, touch) : null
  const [pdfError, setPdfError] = useState<string | null>(null)
  const n = capture.pages.length

  const assembling = useRef(false)

  async function downloadPdf() {
    if (assembling.current) return
    assembling.current = true
    setPdfError(null)
    try {
      const { assemblePagesToPdf } = await import("@/lib/pdf/assemblePages")
      const blobs = await Promise.all(capture.pages.map((p) => fetch(p.url).then((r) => r.blob())))
      const file = await assemblePagesToPdf(blobs, { filename: "scan.pdf" })
      downloadUrl(URL.createObjectURL(file), "scan.pdf")
    } catch {
      setPdfError("Could not put your pages into one PDF. Try again, or remove the last page.")
    } finally {
      assembling.current = false
    }
  }

  return (
    <div className={`flex flex-col bg-surface ${PHONE_PAGE_HEIGHT}`}>
      <AppBar title="Your pages" sub={countLabel(n)} onBack={onBack} onDownload={n > 0 ? () => void downloadPdf() : undefined} disabled={pending} />
      <div className="grid flex-1 content-start gap-4 overflow-auto px-4 pb-2 pt-1">
        {problem && fix ? (
          <InlineAlert action={pending ? undefined : { label: fix.label, onClick: () => (fix.kind === "remove" ? onRemove : onEdit)(problem.pageId) }}>
            {problem.message}
          </InlineAlert>
        ) : null}
        {pdfError ? <InlineAlert>{pdfError}</InlineAlert> : null}
        <ul id={PAGES_GRID_ID} tabIndex={-1} className="grid grid-cols-3 gap-3 outline-none tablet:grid-cols-5" aria-label="Pages">
          {capture.pages.map((page, i) => (
            <li key={page.id} className="grid justify-items-center gap-1.5">
              <button
                type="button"
                onClick={() => onEdit(page.id)}
                disabled={pending}
                aria-label={`Fix crop, page ${i + 1}`}
                className={`relative h-[118px] w-full overflow-hidden rounded-row bg-surface-container-lowest ${page.issue ? "ring-2 ring-inset ring-error" : "ring-1 ring-inset ring-outline"}`}
              >
                <img src={page.url} alt="" className="h-full w-full object-cover object-top" />
                <span className="photo-stage absolute bottom-1.5 end-1.5 grid size-[26px] place-items-center rounded-lg bg-inverse-surface/75 text-inverse-on-surface"><Icon.Pencil /></span>
              </button>
              <b className={`font-mono text-xs font-semibold ${page.issue ? "text-error" : "text-on-surface-variant"}`}>{pageLabel(i, page)}</b>
            </li>
          ))}
          <li className="grid">
            <button type="button" onClick={onAddPage} disabled={pending} className="grid h-[118px] w-full place-content-center justify-items-center gap-1 rounded-row text-dense font-bold text-primary outline-2 -outline-offset-2 outline-dashed outline-outline">
              <Icon.Plus />Add page
            </button>
          </li>
        </ul>
      </div>
      <div className="grid gap-2 bg-surface px-4 pb-[26px] pt-3 shadow-[0_-12px_14px_-10px_var(--color-surface)] tablet:shadow-none">
        <button type="button" className={btnPrimary} onClick={onNext} disabled={pending || !canSendPages(capture)}>{nextLabel}</button>
      </div>
    </div>
  )
}
