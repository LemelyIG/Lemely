/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretRight } from "@phosphor-icons/react"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { CLASS_PICKER_COPY } from "@/lib/marking/linkCopy"
import type { ClassResult } from "@/lib/markingTypes"

/** One row per class the released papers landed in; choosing one opens that class's results. */
export function ClassPickerList({ classes, onPick }: {
  classes: readonly ClassResult[]
  onPick: (result: ClassResult) => void
}) {
  return (
    <ul className="grid gap-2">
      {classes.map((c) => (
        <li key={`${c.classId}:${c.examKey}`}>
          <button
            type="button"
            onClick={() => onPick(c)}
            className="flex min-h-14 w-full items-center justify-between gap-3 rounded-inner bg-surface-container-lowest px-4 text-left text-md font-semibold ring-1 ring-inset ring-outline-variant transition-[transform,background-color] duration-150 ease-out hover:bg-surface-container motion-safe:active:scale-[.98]"
          >
            <span className="min-w-0 truncate">{CLASS_PICKER_COPY.row(c.className, c.papers)}</span>
            <CaretRight aria-hidden weight="bold" className="size-4 flex-none text-on-surface-variant" />
          </button>
        </li>
      ))}
    </ul>
  )
}

/** "Which class?" for a released batch whose papers went to more than one class. */
export function ClassPicker({ open, onOpenChange, classes, onPick }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  classes: readonly ClassResult[]
  onPick: (result: ClassResult) => void
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="bottom" className="mx-auto grid max-h-[85dvh] gap-3 overflow-y-auto rounded-t-sheet px-4 pb-[calc(28px+env(safe-area-inset-bottom))] pt-2.5 sm:max-w-[520px]">
        <SheetTitle className="text-xl font-extrabold">{CLASS_PICKER_COPY.title}</SheetTitle>
        <SheetDescription className="sr-only">Choose which class’s results to open.</SheetDescription>
        <ClassPickerList classes={classes} onPick={onPick} />
      </SheetContent>
    </Sheet>
  )
}
