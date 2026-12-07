/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
// web/src/portals/student/screens/practice/result/MasteryBar.tsx  (.lvl3)
import type { MasteryView } from "./practiceResultModel"

export function MasteryBar({ view }: { view: MasteryView }) {
  return (
    <div className="grid gap-2">
      <div className="grid grid-cols-[60fr_15fr_25fr] whitespace-nowrap font-sans text-[12px] font-semibold text-on-surface-variant">
        <span>Work on</span><span>Getting there</span><span className="text-end">Secure</span>
      </div>
      <div role="img" aria-label={view.aria} className="relative h-3.5 rounded-[7px] bg-[linear-gradient(90deg,var(--md-error-container)_0_60%,var(--md-surface-container-high)_60%_75%,var(--md-primary-container)_75%)]">
        <i
          className="pr-fill absolute inset-y-0 left-0 rounded-[7px] bg-success-text opacity-85"
          style={{ width: `${view.afterPct}%`, ["--from" as string]: `${view.beforePct ?? view.afterPct}%` }}
        />
        {view.beforePct !== null ? <b aria-hidden className="absolute -top-[3px] h-5 w-0.5 bg-on-surface opacity-35" style={{ left: `${view.beforePct}%` }} /> : null}
      </div>
      <p className="m-0 font-sans text-[14px] leading-[1.4] text-on-surface-variant">
        {view.hint.lead}
        {view.hint.strong ? <b className="text-on-surface">{view.hint.strong}</b> : null}
        {view.hint.tail}
      </p>
    </div>
  )
}
