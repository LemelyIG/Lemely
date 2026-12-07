/* Hallmark · pre-emit critique: P4 H4 E3 S4 R4 V3 */
// web/src/portals/student/screens/practice/result/ResultStates.tsx  (K35–K38)
import { Binny, GhostRows } from "@/components/redesign"
import { PageHeading } from "@/components/ui/page-heading"
import { ProgressBar } from "@/components/ui/progress-bar"
import { SkeletonBlock } from "@/components/ui/skeleton"

const quiet = "min-h-11 px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant"
const primary = "min-h-[50px] w-full max-w-[300px] rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary"

export function ResultSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="mx-auto grid w-full max-w-[640px] gap-4 px-5 pt-6">
      <SkeletonBlock announce={false} className="mx-auto size-[110px] rounded-full" />
      <SkeletonBlock announce={false} className="mx-auto h-9 w-48" />
      <GhostRows rows={5} withLeading />
    </div>
  )
}

export function ResultMessage({ title, body, action, onAction, back, onBack }: { title: string; body: string; action?: string; onAction?: () => void; back: string; onBack: () => void }) {
  return (
    <div className="mx-auto flex min-h-[60dvh] w-full max-w-[640px] flex-col items-center justify-center gap-3 px-5 text-center">
      <Binny mood="open" size={96} motion="none" aria-hidden />
      <PageHeading repeatsTitle={false} className="m-0 font-sans text-[22px] font-extrabold text-primary">{title}</PageHeading>
      <p className="m-0 max-w-[32ch] font-sans text-[14px] text-on-surface-variant">{body}</p>
      {action && onAction ? <button type="button" onClick={onAction} className={primary}>{action}</button> : null}
      <button type="button" onClick={onBack} className={quiet}>{back}</button>
    </div>
  )
}

export function ResultMarking({ onLater }: { onLater: () => void }) {
  return (
    <div className="mx-auto flex min-h-[60dvh] w-full max-w-[640px] flex-col items-center justify-center gap-4 px-5 text-center">
      <Binny mood="thinking" size={96} motion="idle" aria-hidden />
      <PageHeading repeatsTitle={false} className="m-0 font-sans text-[22px] font-extrabold text-primary">Adding up your marks</PageHeading>
      <p className="m-0 font-sans text-[14px] text-on-surface-variant">This page updates on its own.</p>
      <div className="w-full max-w-[300px]"><ProgressBar indeterminate ariaLabel="Marking your practice set" /></div>
      <button type="button" onClick={onLater} className={quiet}>Come back to this later</button>
    </div>
  )
}
