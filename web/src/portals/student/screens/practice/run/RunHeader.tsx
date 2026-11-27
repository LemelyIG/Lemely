/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V3 */
// web/src/portals/student/screens/practice/run/RunHeader.tsx
import { Flag, X } from "@phosphor-icons/react"
import { cn } from "@/lib/utils"
import { ComboChip } from "@/components/redesign"
import type { PracticeRun } from "@/lib/practiceRunTypes"
import { progressDots, wonMeta } from "./practiceRunModel"
import type { PracticeRunController } from "./usePracticeRunController"

const DOT: Record<string, string> = {
  ok: "bg-success-text",
  part: "bg-grade-c",
  no: "bg-error",
  now: "bg-primary shadow-[0_0_0_3px_var(--md-primary-container)]",
  todo: "bg-surface-container-highest",
}

export function RunHeader({ run, ctl }: { run: PracticeRun; ctl: PracticeRunController }) {
  const dots = progressDots(run, ctl.state)
  const won = wonMeta(run, ctl.state)
  const flagged = ctl.current ? !!ctl.state.flagged[ctl.current.questionRef] : false
  return (
    <>
      <div className="flex items-center gap-3 px-4 pb-1.5 pt-4">
        <button type="button" aria-label="Leave for now" onClick={ctl.openLeave} className="grid size-11 flex-none place-items-center rounded-[14px] bg-surface-container-high text-on-surface">
          <X size={20} aria-hidden />
        </button>
        <nav aria-label={dots[ctl.state.index]?.label} className="grid min-w-0 flex-1 grid-cols-[repeat(auto-fit,minmax(44px,1fr))] gap-x-1.5">
          {dots.map((d, i) => (
            <button
              key={run.questions[i].questionRef}
              type="button"
              aria-label={`Go to question ${i + 1}`}
              aria-current={i === ctl.state.index ? "step" : undefined}
              onClick={() => ctl.onGoTo(i)}
              className="grid min-h-11 items-center"
            >
              <i className={cn("block h-2 rounded-[4px]", DOT[d.tone])} />
            </button>
          ))}
        </nav>
        <button
          type="button"
          aria-label="Flag for review"
          aria-pressed={flagged}
          onClick={() => ctl.onToggleFlag()}
          className={cn("grid size-11 flex-none place-items-center rounded-[14px]", flagged ? "bg-primary-container text-primary" : "text-on-surface-variant")}
        >
          <Flag size={18} weight={flagged ? "fill" : "regular"} aria-hidden />
        </button>
      </div>
      <div className="flex items-center gap-2.5 px-[18px] pb-1 pt-1.5 font-sans text-[13px] font-medium text-on-surface-variant">
        <span>
          <b className="font-mono text-[15px] font-extrabold text-success-text">+{won.won}</b> {won.suffix}
        </span>
        <span className="h-1.5 flex-1 overflow-hidden rounded-[3px] bg-surface-container-highest" aria-hidden>
          <i className="pr-wbar block h-full rounded-[3px] bg-success-text" style={{ width: `${won.pct * 100}%` }} />
        </span>
        <ComboChip count={ctl.state.combo} />
      </div>
    </>
  )
}
