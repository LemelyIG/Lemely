/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { Binny, type BinnyMood } from "@/components/redesign"
import { Button } from "@/components/ui/button"
import type { NextStep } from "./resultModel"

/*
 * Mock `.nx`: the one next step, with Binny in the slot beside the headline. The slot keeps its
 * 72x79 footprint whether Binny is in it or not, so the reveal's hand-over never moves the text
 * and Binny never lands on content.
 */
export function NextStepCard({
  step,
  binnyMood,
  binnyPops,
  showBinny,
  onPractise,
  onPlan,
  onScan,
}: {
  step: NextStep
  binnyMood: BinnyMood
  /** True for the frame the overlay hands over: the card Binny pops in. */
  binnyPops: boolean
  /** False while the reveal's flying Binny is still on screen (one Binny at a time). */
  showBinny: boolean
  onPractise: () => void
  onPlan: () => void
  onScan: () => void
}) {
  return (
    <section className="s1-nx" aria-labelledby="s1-next">
      <div className="flex items-end gap-3">
        <h2 id="s1-next" className="s1-nx-title flex-1">
          {step.headline}
        </h2>
        <div className="s1-nx-binny" data-pop={binnyPops || undefined}>
          {showBinny ? <Binny mood={binnyMood} motion={binnyPops ? "pop" : "idle"} size={72} aria-hidden /> : null}
        </div>
      </div>
      <p className="text-body-sm text-pretty text-on-surface/80">{step.body}</p>
      {step.primary.href ? (
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" data-print="hide" onClick={onPractise}>
            {step.primary.label}
          </Button>
        </div>
      ) : null}
      <div className="flex flex-wrap gap-1.5">
        {step.studyPlanHref ? (
          <button type="button" data-print="hide" onClick={onPlan} className="s1-nx-more">
            Today’s study session
          </button>
        ) : null}
        <button type="button" data-print="hide" onClick={onScan} className="s1-nx-more">
          Mark another paper
        </button>
      </div>
    </section>
  )
}
