/* Hallmark · pre-emit critique: P4 H5 E4 S4 R4 V3 */
import { Chip } from "@/components/ui/chip"
import type { PaperResult } from "@/lib/paperResultTypes"
import { BOUNDARY_ESTIMATED_LINE, deltaLabel, gradeAriaLabel, gradeColour, heroLine, scoreAriaLabel } from "./resultModel"

/**
 * The mark, large, in tabular-figure display type (the mock's `.s1-score`; Mono stays on the paper
 * line and other small figures). `dark` is the full result (score, grade, delta and
 * the model's line on the primary surface); `light` is the first-paper and full-marks layouts, which
 * carry a chip instead and sit on the page. The line and the delta are the model's, never written here.
 */
export function ResultHero({
  result,
  variant,
  chip,
}: {
  result: PaperResult
  variant: "dark" | "light"
  chip?: { label: string; tone: "info" | "ok" }
}) {
  const delta = deltaLabel(result.deltaVsLast)
  const dark = variant === "dark"
  return (
    <section className="s1-hero" data-variant={variant} aria-label={result.viewer === "student" ? "Your mark" : "Mark"}>
      <div>
        <p className="s1-score">
          <span aria-hidden>
            {result.awardedMarks}
            <small>/{result.maxMarks}</small>
          </span>
          <span className="sr-only">{scoreAriaLabel(result)}</span>
        </p>
        <div className="mt-2.5 flex flex-wrap items-center gap-3">
          {result.grade ? (
            <span role="img" aria-label={gradeAriaLabel(result.grade)} className="s1-gchip" style={{ background: gradeColour(result.grade) }}>
              <span aria-hidden>{result.grade}</span>
            </span>
          ) : null}
          {chip ? <Chip tone={chip.tone}>{chip.label}</Chip> : null}
          {dark && delta ? <span className="s1-delta">{delta}</span> : null}
        </div>
      </div>
      {dark ? <p className="s1-line text-inverse-on-surface">{heroLine(result)}</p> : null}
      {result.gradeNote ? (
        <p className={dark ? "text-body-sm text-inverse-on-surface/70" : "text-body-sm text-on-surface-variant"}>{result.gradeNote}</p>
      ) : null}
      {result.boundaryEstimated ? (
        <p className={dark ? "text-body-sm text-inverse-on-surface/70" : "text-body-sm text-on-surface-variant"}>{BOUNDARY_ESTIMATED_LINE}</p>
      ) : null}
    </section>
  )
}
