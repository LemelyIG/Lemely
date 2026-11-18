/* Hallmark · pre-emit critique: P4 H3 E4 S4 R4 V4 */
import type { GradeSegment } from "../papersViewModel"

/** One stacked bar of grade counts, or marking progress while a set is still being marked. */
export function GradeBar({ segments, marking }: { segments: GradeSegment[]; marking?: { done: number; total: number } }) {
  if (marking) {
    return (
      <div
        role="img"
        aria-label={`${marking.done} of ${marking.total} marked`}
        className="flex h-3.5 gap-0.5 overflow-hidden rounded-[7px] bg-surface-container-high"
      >
        <i className="block h-full bg-primary" style={{ flex: marking.done }} />
        <i className="block h-full" style={{ flex: Math.max(0, marking.total - marking.done) }} />
      </div>
    )
  }
  return (
    <div
      role="img"
      aria-label={segments.map((s) => `${s.grade}: ${s.count}`).join(", ")}
      className="flex h-3.5 gap-0.5 overflow-hidden rounded-[7px]"
    >
      {segments.map((s) => (
        <i key={s.grade} className={`block h-full ${s.className}`} style={{ flex: s.count }} title={`${s.grade}: ${s.count}`} />
      ))}
    </div>
  )
}
