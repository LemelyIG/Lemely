/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CheckSquare, FileArrowUp, ScanSmiley } from "@phosphor-icons/react"
import { Binny, Walkthrough } from "@/components/redesign"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

/** The class first-run card (frames Z_class, M_empty): the one Binny on the screen, three steps, one action. */
export function ClassFirstRun({
  className,
  compact,
  onMark,
  headingId = "class-first-run",
}: {
  className: string
  compact?: boolean
  onMark: () => void
  /** Give each copy its own id when both the compact and full card are in the DOM (one is hidden by CSS). */
  headingId?: string
}) {
  const steps = compact
    ? [
        { icon: FileArrowUp, title: "Upload the class set", body: "One PDF, or one per student." },
        { icon: ScanSmiley, title: "Lemely reads names and marks", body: "About 2 minutes a paper." },
        { icon: CheckSquare, title: "You check what needs you", body: "Usually a handful of answers." },
      ]
    : [
        { icon: FileArrowUp, title: "Upload the class set", body: "One PDF of every paper, or one per student." },
        { icon: ScanSmiley, title: "Lemely reads names and marks", body: "About 2 minutes a paper. Close the tab if you like." },
        { icon: CheckSquare, title: "You check what needs you", body: "Only the answers Lemely is unsure of. Usually a handful." },
      ]
  return (
    <section
      aria-labelledby={headingId}
      className={cn(
        "grid max-w-[820px] rounded-board bg-surface-container-lowest shadow-[inset_0_0_0_1px_var(--color-outline-variant)]",
        compact ? "gap-4 p-5" : "gap-[22px] p-7",
      )}
    >
      <div className="flex items-center gap-4">
        <Binny mood="open" size={compact ? 48 : 56} motion="none" headCrop aria-hidden />
        <div className="min-w-0">
          <h2 id={headingId}className="font-display text-3xl leading-[1.15] font-extrabold tracking-[-0.03em] text-balance text-primary">
            Mark {className}’s first paper
          </h2>
          {compact ? null : (
            <p className="mt-1 max-w-[46ch] text-on-surface-variant">Drop a class set and Lemely does the rest. Here’s how it goes.</p>
          )}
        </div>
      </div>
      <Walkthrough steps={steps} />
      <div className={cn("flex gap-2.5", compact ? "flex-col" : "items-center")}>
        <Button variant="primary" className="max-md:min-h-11" onClick={onMark}>
          Mark papers
        </Button>
      </div>
    </section>
  )
}
