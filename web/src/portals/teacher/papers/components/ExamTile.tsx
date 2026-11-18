/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Link } from "react-router-dom"
import { Chip } from "@/components/ui/chip"
import type { ExamTileModel } from "../papersViewModel"
import { GradeBar } from "./GradeBar"

/** One exam on the class screen (mock .tile): paper name first, code second, the average big, grades as one bar. */
export function ExamTile({ model, to }: { model: ExamTileModel; to: string }) {
  return (
    <Link
      to={to}
      className="grid min-w-0 gap-3 rounded-[22px] bg-surface-container-lowest p-[18px] text-on-surface shadow-[inset_0_0_0_1px_var(--color-outline-variant)] ease-out-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary motion-safe:transition-transform motion-safe:duration-150 [@media(hover:hover)]:hover:-translate-y-0.5"
    >
      <div className="min-w-0">
        <div className="flex items-baseline justify-between gap-2">
          <b className="block min-w-0 truncate text-[17px] leading-[1.2] font-extrabold tracking-[-0.01em]">{model.title}</b>
          {model.chip ? (
            <Chip tone="err" className="flex-none">
              {model.chip.label}
            </Chip>
          ) : null}
        </div>
        <div className="mt-[3px] font-mono text-[12px] font-semibold text-on-surface-variant">{model.codeLine}</div>
      </div>
      <div className="flex flex-wrap items-baseline gap-x-2.5">
        <span className="font-display text-[44px] leading-none font-extrabold tracking-[-0.02em] tabular-nums text-primary">
          {model.big}
          <span className="text-[22px] text-on-surface-variant">{model.bigUnit}</span>
        </span>
        <span className="font-mono text-[12.5px] font-semibold text-on-surface-variant">{model.sub}</span>
      </div>
      <GradeBar segments={model.segments} />
    </Link>
  )
}
