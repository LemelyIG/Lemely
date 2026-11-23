/* Hallmark · pre-emit critique: P4 H4 E4 S4 R5 V3 */
import { useRef } from "react"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import type { PracticeRun } from "@/lib/practiceRunTypes"
import { blankPositions, blankSheetCopy, leaveCopy, type RunState } from "./practiceRunModel"

const primaryBtn = "min-h-[50px] w-full rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary shadow-[0_14px_24px_-16px_oklch(0.3_0.07_242/0.7)] disabled:opacity-60"
const quietBtn = "min-h-11 justify-self-center px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant"
const sheetBody = "mx-auto grid max-w-[640px] gap-3.5 rounded-t-[28px] bg-surface-container-lowest px-5 pb-[26px] pt-[22px]"

/* Focus the safe action on open from onOpenAutoFocus, not the autoFocus attribute: the attribute moves focus
   before the sheet records its opener, so closing could not return focus to the control that opened it. */
function focusOnOpen(ref: React.RefObject<HTMLButtonElement | null>) {
  return (event: Event) => {
    event.preventDefault()
    ref.current?.focus()
  }
}

export function LeaveSheet({ open, position, onKeepGoing, onLeave }: { open: boolean; position: number; onKeepGoing: () => void; onLeave: () => void }) {
  const keepRef = useRef<HTMLButtonElement>(null)
  return (
    <Sheet open={open} onOpenChange={(o) => !o && onKeepGoing()}>
      <SheetContent side="bottom" showCloseButton={false} className={sheetBody} onOpenAutoFocus={focusOnOpen(keepRef)}>
        <SheetTitle className="m-0 font-sans text-[22px] font-extrabold text-on-surface">Leave for now?</SheetTitle>
        <SheetDescription className="m-0 font-sans text-[14px] leading-[1.4] text-on-surface-variant">{leaveCopy(position)}</SheetDescription>
        <button ref={keepRef} type="button" onClick={onKeepGoing} className={primaryBtn}>Keep going</button>
        <button type="button" onClick={onLeave} className={quietBtn}>Leave for now</button>
      </SheetContent>
    </Sheet>
  )
}

export function BlankSheet({
  open, run, state, onGoTo, onFinish, onClose, submitting,
}: {
  open: boolean
  run: PracticeRun
  state: RunState
  onGoTo: () => void
  onFinish: () => void
  onClose: () => void
  submitting: boolean
}) {
  const goRef = useRef<HTMLButtonElement>(null)
  const positions = blankPositions(run, state)
  if (positions.length === 0) return null
  const copy = blankSheetCopy(positions)
  return (
    <Sheet open={open} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="bottom" showCloseButton={false} className={sheetBody} onOpenAutoFocus={focusOnOpen(goRef)}>
        <SheetTitle className="m-0 font-sans text-[22px] font-extrabold text-on-surface">{copy.title}</SheetTitle>
        <SheetDescription className="m-0 font-sans text-[14px] leading-[1.4] text-on-surface-variant">{copy.body}</SheetDescription>
        <button ref={goRef} type="button" onClick={onGoTo} className={primaryBtn}>{copy.go}</button>
        <button type="button" onClick={onFinish} disabled={submitting} className={quietBtn}>
          {submitting ? "Submitting…" : "Finish anyway"}
        </button>
      </SheetContent>
    </Sheet>
  )
}
