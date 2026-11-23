/* Hallmark · pre-emit critique: P4 H4 E4 S3 R4 V3 */
import { Binny } from "@/components/redesign"
import { Button } from "@/components/ui/button"

/* states-r1 SR2. The mock's paper-specific tip ("Try a Paper 4 next") is not derivable from the
   result, so the note says only what is true. This layout has no next-step card, so this Binny is
   the screen's one; a spacer holds its place while the reveal's flying Binny is still out. */
export function FullMarksNote({ onScan, onShare, showBinny }: { onScan: () => void; onShare?: () => void; showBinny: boolean }) {
  return (
    <>
      <section className="s1-note" data-tone="full">
        {showBinny ? <Binny mood="happy" size={56} motion="idle" aria-hidden /> : <span className="size-14 flex-none" aria-hidden />}
        <div>
          <p className="text-display-xs text-primary">Nothing to win back on this one.</p>
          <p className="mt-0.5 text-body-md text-primary/85">Mark another paper to keep it going.</p>
        </div>
      </section>
      <div className="grid gap-2">
        <Button variant="primary" data-print="hide" onClick={onScan}>
          Mark another paper
        </Button>
        {onShare ? (
          <Button variant="secondary" data-print="hide" onClick={onShare}>
            Share result
          </Button>
        ) : null}
      </div>
    </>
  )
}
