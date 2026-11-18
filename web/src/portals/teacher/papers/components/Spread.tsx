/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { cn } from "@/lib/utils"
import type { HistogramColumn } from "../papersViewModel"

const GHOST_HEIGHTS = [30, 55, 80, 65, 45, 25, 12]

/** The calm spread (mock .spread): the class average big beside a grade histogram, counts under the letters, no sentence. */
export function Spread({
  average,
  caption,
  columns,
  ghost,
  compact,
}: {
  average: number | null
  caption: string
  columns: HistogramColumn[]
  ghost?: boolean
  compact?: boolean
}) {
  return (
    <section
      aria-label="Spread of grades"
      className={cn("grid grid-cols-[auto_minmax(0,1fr)] items-end", compact ? "gap-4" : "gap-9 pt-11 pb-2")}
    >
      <div className="grid gap-2.5">
        <div className={cn("font-display leading-none font-extrabold tracking-[-0.04em] tabular-nums text-primary", compact ? "text-[48px]" : "text-[56px]")}>
          {average ?? "–"}
          <small className="text-[24px] text-on-surface-variant">%</small>
        </div>
        <div className="font-mono text-[12.5px] font-semibold text-on-surface-variant">{caption}</div>
      </div>
      <div
        role="img"
        aria-label={ghost ? "Grades will appear here" : columns.map((c) => `${c.grade}: ${c.count}`).join(", ")}
        className={cn("grid", compact ? "h-[76px] gap-1.5" : "h-[104px] gap-2.5")}
        style={{ gridTemplateColumns: `repeat(${columns.length}, minmax(0,1fr))` }}
      >
        {columns.map((c, i) => (
          <div key={c.grade} className="grid h-full grid-rows-[minmax(0,1fr)_auto] items-end">
            <div
              className={cn(
                "w-full self-end ease-out-soft motion-safe:transition-[height] motion-safe:duration-300",
                compact ? "rounded-t-[6px] rounded-b-[3px]" : "rounded-t-[8px] rounded-b-[3px]",
                ghost ? "outline-2 -outline-offset-2 outline-outline outline-dashed" : c.className,
              )}
              style={{ height: `${ghost ? (GHOST_HEIGHTS[i] ?? 20) : c.heightPct}%` }}
            />
            <span className="mt-1 justify-self-center text-center font-display text-[14px] font-extrabold text-on-surface-variant">
              {c.grade}
              {ghost || compact ? null : <small className="mt-px block font-mono text-[12px] font-semibold tabular-nums">{c.count}</small>}
            </span>
          </div>
        ))}
      </div>
    </section>
  )
}
