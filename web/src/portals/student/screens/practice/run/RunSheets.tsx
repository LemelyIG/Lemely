import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import type { PracticeRun } from "@/lib/practiceRunTypes"
import { blankPositions, blankSheetCopy, leaveCopy, type RunState } from "./practiceRunModel"

const primaryBtn = "min-h-[50px] w-full rounded-[18px] bg-primary font-sans text-[15.5px] font-bold text-on-primary disabled:opacity-60"
const quietBtn = "min-h-11 justify-self-center px-3.5 font-sans text-[14px] font-semibold text-on-surface-variant"
const sheetBody = "mx-auto grid max-w-[640px] gap-3.5 rounded-t-[28px] bg-surface-container-lowest px-5 pb-[26px] pt-[22px]"

export function LeaveSheet({ open, position, onKeepGoing, onLeave }: { open: boolean; position: number; onKeepGoing: () => void; onLeave: () => void }) {
  return (
    <Sheet open={open} onOpenChange={(o) => !o && onKeepGoing()}>
      <SheetContent side="bottom" showCloseButton={false} className={sheetBody}>
        <SheetTitle className="m-0 font-sans text-[22px] font-extrabold text-on-surface">Leave for now?</SheetTitle>
        <SheetDescription className="m-0 font-sans text-[14px] leading-[1.4] text-on-surface-variant">{leaveCopy(position)}</SheetDescription>
        <button type="button" onClick={onKeepGoing} className={primaryBtn} autoFocus>Keep going</button>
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
  const positions = blankPositions(run, state)
  if (positions.length === 0) return null
  const copy = blankSheetCopy(positions)
  return (
    <Sheet open={open} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="bottom" showCloseButton={false} className={sheetBody}>
        <SheetTitle className="m-0 font-sans text-[22px] font-extrabold text-on-surface">{copy.title}</SheetTitle>
        <SheetDescription className="m-0 font-sans text-[14px] leading-[1.4] text-on-surface-variant">{copy.body}</SheetDescription>
        <button type="button" onClick={onGoTo} className={primaryBtn} autoFocus>{copy.go}</button>
        <button type="button" onClick={onFinish} disabled={submitting} className={quietBtn}>
          {submitting ? "Submitting…" : "Finish anyway"}
        </button>
      </SheetContent>
    </Sheet>
  )
}
