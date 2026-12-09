/* Hallmark · pre-emit critique: P4 H3 E4 S4 R5 V3 */
import { useState } from "react"
import { ArrowsOutSimple } from "@phosphor-icons/react"
import { PageViewer } from "@/components/ui/page-viewer"
import { useAnswerCrop, useAnswerPage } from "@/lib/hooks/usePaperResultApi"

/* Absence is absence: no crop renders nothing, never a broken image (useAnswerCrop's contract).
   Given `onOpen`, the crop is a button that opens the whole page; without it, a plain picture. */
export function AnswerCropView({
  url,
  label,
  onDecodeError,
  owner = "Your",
  onOpen,
}: {
  url: string | null
  label: string
  onDecodeError: () => void
  owner?: "Your" | "The"
  onOpen?: () => void
}) {
  if (!url) return null
  if (!onOpen) {
    return (
      <div className="s1-crop">
        <img src={url} alt={`${owner} answer to ${label}`} onError={onDecodeError} />
      </div>
    )
  }
  return (
    <div className="s1-crop">
      <button
        type="button"
        className="s1-crop-open"
        aria-haspopup="dialog"
        aria-label={`${owner} answer to ${label}. Open the whole page`}
        onClick={onOpen}
      >
        <img src={url} alt="" onError={onDecodeError} />
        <span className="s1-crop-pill" data-print="hide" aria-hidden>
          <ArrowsOutSimple size={14} weight="bold" />
          Whole page
        </span>
      </button>
    </div>
  )
}

/* The student's own writing, fetched for the open row. Any failure to fetch or decode resolves to no crop.
   Tapping it opens the whole scanned page with the answer outlined; that page is fetched only then. */
export function AnswerCrop({ attemptId, questionResultId, label, owner = "Your" }: { attemptId: string; questionResultId: string; label: string; owner?: "Your" | "The" }) {
  const crop = useAnswerCrop(attemptId, questionResultId, true)
  const [open, setOpen] = useState(false)
  const page = useAnswerPage(attemptId, questionResultId, open)
  const whose = owner === "Your" ? "your" : "the"
  return (
    <>
      <AnswerCropView url={crop.url} label={label} onDecodeError={crop.onDecodeError} owner={owner} onOpen={() => setOpen(true)} />
      <PageViewer
        open={open && crop.url !== null}
        onClose={() => setOpen(false)}
        title="Whole page"
        label={label}
        hint={`${owner} answer is outlined.`}
        src={page.url}
        failed={page.failed}
        alt={`The whole page, with ${whose} answer to ${label} outlined`}
        onRetry={page.retry}
        onImageError={page.onDecodeError}
      />
    </>
  )
}
