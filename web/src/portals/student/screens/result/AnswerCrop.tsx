/* Hallmark · pre-emit critique: P4 H3 E4 S4 R5 V3 */
import { useAnswerCrop } from "@/lib/hooks/usePaperResultApi"

/* Absence is absence: no crop renders nothing, never a broken image (useAnswerCrop's contract). */
export function AnswerCropView({ url, label, onDecodeError }: { url: string | null; label: string; onDecodeError: () => void }) {
  if (!url) return null
  return (
    <div className="s1-crop">
      <img src={url} alt={`Your answer to ${label}`} onError={onDecodeError} />
    </div>
  )
}

/* The student's own writing, fetched for the open row. Any failure to fetch or decode resolves to no crop. */
export function AnswerCrop({ attemptId, questionResultId, label }: { attemptId: string; questionResultId: string; label: string }) {
  const crop = useAnswerCrop(attemptId, questionResultId, true)
  return <AnswerCropView url={crop.url} label={label} onDecodeError={crop.onDecodeError} />
}
