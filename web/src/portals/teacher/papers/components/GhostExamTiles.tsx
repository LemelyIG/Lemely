/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { Button } from "@/components/ui/button"

const tonal = "border-0 bg-primary-container text-on-primary-container hover:bg-primary-container"

/** Dashed outlines of the tiles to come: first-run shows where exams will land; sparse nudges towards the next paper. */
export function GhostExamTiles({ variant, onMark }: { variant: "first-run" | "sparse"; onMark: () => void }) {
  if (variant === "first-run") {
    return (
      <div className="grid max-w-[820px] gap-2.5">
        {/* Real copy: full strength and exposed to screen readers. Only the empty outlines below are decoration. */}
        <p className="text-[13px] font-semibold text-on-surface-variant">Your exams will appear here</p>
        <div className="grid grid-cols-1 gap-3.5 opacity-75 md:grid-cols-3" aria-hidden="true">
          {[0, 1, 2].map((i) => (
            <div key={i} className="grid min-h-[120px] content-start gap-1.5 rounded-[22px] p-[18px] outline-2 -outline-offset-2 outline-outline outline-dashed">
              <i className="block h-3.5 w-3/5 rounded-md bg-surface-container-high" />
              <i className="mt-1.5 block h-[34px] w-[35%] rounded-md bg-surface-container-high" />
              <i className="mt-1.5 block h-3 w-full rounded-md bg-surface-container-high" />
            </div>
          ))}
        </div>
      </div>
    )
  }
  return (
    <>
      <div className="grid content-start gap-3 rounded-[22px] p-[18px] outline-2 -outline-offset-2 outline-outline outline-dashed">
        <b className="text-[17px] font-extrabold">Your next paper</b>
        <p className="text-[14px] text-on-surface-variant">Mark a second paper and you’ll see who is improving and who is slipping.</p>
        <Button size="sm" variant="secondary" className={`justify-self-start ${tonal}`} onClick={onMark}>
          Mark papers
        </Button>
      </div>
      <div className="grid content-start gap-3 rounded-[22px] p-[18px] outline-2 -outline-offset-2 outline-outline outline-dashed">
        {/* Not yet available, so the muted ink; a fade would drop this copy under 4.5:1. */}
        <b className="text-[17px] font-extrabold text-on-surface-variant">Trends</b>
        <p className="text-[14px] text-on-surface-variant">After 3 papers, the class gets a trend line and its weakest topics.</p>
      </div>
    </>
  )
}
