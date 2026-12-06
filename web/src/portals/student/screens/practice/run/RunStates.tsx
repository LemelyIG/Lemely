/* Hallmark · pre-emit critique: P4 H4 E4 S4 R3 V3 */
import { WifiSlash, X } from "@phosphor-icons/react"
import { Binny } from "@/components/redesign"
import { PageHeading } from "@/components/ui/page-heading"
import { SkeletonBlock, SkeletonLine } from "@/components/ui/skeleton"
import type { RunErrorCopy } from "./practiceRunModel"

const iconBtn =
  "grid size-11 flex-none place-items-center rounded-[14px] bg-surface-container-high text-on-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"

/** K6: the run skeleton (dots row, question lines, two field blocks, the button). */
export function RunSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="mx-auto flex w-full max-w-[640px] flex-col gap-4 px-4 pt-4">
      <div className="flex items-center gap-3">
        <SkeletonBlock announce={false} className="size-11 rounded-[14px]" />
        <SkeletonLine announce={false} className="h-2 flex-1" />
        <SkeletonBlock announce={false} className="size-11 rounded-[14px]" />
      </div>
      <SkeletonLine announce={false} className="h-3" width="10rem" />
      <SkeletonBlock announce={false} className="h-16" />
      <SkeletonBlock announce={false} className="h-28 rounded-[16px]" />
      <SkeletonBlock announce={false} className="h-[54px] rounded-[18px]" />
    </div>
  )
}

/** ER frame. Also covers missing id, 403, 404 and an empty set (K7-K11). */
export function RunError({ copy, onRetry, onBack }: { copy: RunErrorCopy; onRetry?: () => void; onBack: () => void }) {
  return (
    <div className="mx-auto flex min-h-[70dvh] w-full max-w-[640px] flex-col px-4 pt-4">
      <div className="flex">
        <button type="button" aria-label="Close" onClick={onBack} className={iconBtn}>
          <X size={20} aria-hidden />
        </button>
      </div>
      <div className="flex flex-1 flex-col items-center justify-center gap-3 text-center">
        <Binny mood="sad" size={96} motion="none" aria-hidden />
        <PageHeading repeatsTitle={false} className="m-0 font-sans text-[22px] font-extrabold text-primary">{copy.title}</PageHeading>
        <p className="m-0 max-w-[30ch] text-[14px] text-on-surface-variant">{copy.body}</p>
        {copy.retry && onRetry ? (
          <button type="button" onClick={onRetry} className="mt-2 min-h-[54px] w-full max-w-[300px] rounded-[18px] bg-primary px-7 font-sans text-[16px] font-bold text-on-primary shadow-[0_14px_24px_-16px_oklch(0.3_0.07_242/0.7)]">
            Try again
          </button>
        ) : null}
        <button type="button" onClick={onBack} className="min-h-11 px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant">
          Back to Practice
        </button>
      </div>
    </div>
  )
}

/** OF frame banner (K27). */
export function OfflineBanner() {
  return (
    <div role="status" className="mx-[18px] mt-2 flex items-center gap-2 rounded-[12px] bg-tertiary-container px-3 py-2.5 font-sans text-[13.5px] font-semibold leading-[1.35] text-on-tertiary-container">
      <WifiSlash size={16} aria-hidden className="flex-none" />
      Offline. Your answer is saved here and checks when you're back.
    </div>
  )
}
