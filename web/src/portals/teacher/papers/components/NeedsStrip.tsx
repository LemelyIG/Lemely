/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { cn } from "@/lib/utils"
import type { NeedsItem } from "../papersViewModel"

/** The problems strip (mock .needs): what needs the teacher, each with its one action. Renders nothing when clear. */
export function NeedsStrip({ items, stacked }: { items: NeedsItem[]; stacked?: boolean }) {
  if (items.length === 0) return null
  return (
    <section aria-label="Needs you" className={cn("flex gap-1 rounded-[18px] bg-error-container p-1.5", stacked ? "flex-col" : "flex-col md:flex-row")}>
      {items.map((n, i) => (
        <div
          key={n.label}
          className={cn(
            "flex min-w-0 flex-1 items-center gap-2.5 rounded-[13px] px-3 py-2",
            i > 0 &&
              (stacked
                ? "shadow-[0_-1px_0_color-mix(in_oklch,var(--color-on-error-container)_12%,transparent)]"
                : "shadow-[0_-1px_0_color-mix(in_oklch,var(--color-on-error-container)_12%,transparent)] md:shadow-[-1px_0_0_color-mix(in_oklch,var(--color-on-error-container)_15%,transparent)]"),
          )}
        >
          <b className="font-display text-[26px] leading-none font-extrabold tabular-nums text-on-error-container">{n.count}</b>
          <span className="min-w-0 flex-1 text-[13.5px] leading-tight font-semibold text-on-error-container">{n.label}</span>
          <Link
            to={n.to}
            className="inline-flex min-h-11 flex-none items-center rounded-[14px] bg-surface-container-lowest px-3 text-body-sm font-bold text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-safe:transition-colors motion-safe:duration-150 [@media(hover:hover)]:hover:bg-surface-container-low"
          >
            {n.action}
          </Link>
        </div>
      ))}
    </section>
  )
}
