/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { countLabel } from "@/lib/scan/captureModel"
import { btnPrimary } from "./styles"

/** Pages already captured or picked and not yet sent, shown on a screen that is not the pages grid
 * (the way back from it, or a device that changed its input), so they are never out of sight. */
export function PagesReady({ count, onReview }: { count: number; onReview: () => void }) {
  if (count === 0) return null
  return (
    <div className="flex items-center justify-between gap-3 rounded-inner bg-primary-container p-4 text-primary">
      <p className="text-md font-bold">{countLabel(count)} ready to send</p>
      <button type="button" className={`${btnPrimary} shrink-0`} onClick={onReview}>Review pages</button>
    </div>
  )
}
