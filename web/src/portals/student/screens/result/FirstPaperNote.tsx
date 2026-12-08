/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V3 */
import { Button } from "@/components/ui/button"

/* states-r1 SR1: the starting line. A ghost of the trend that the next paper will draw, with one
   encouraging action. No Binny on this layout (the mock has none). */
export function FirstPaperNote({ onScan }: { onScan: () => void }) {
  return (
    <section className="s1-note" data-tone="first">
      <svg viewBox="0 0 320 70" className="s1-ghostline" aria-hidden>
        <polyline fill="none" stroke="var(--color-outline)" strokeWidth={3} strokeDasharray="7 7" points="20,52 110,44 200,36 300,20" />
        <circle cx={20} cy={52} r={6} fill="var(--color-primary)" />
      </svg>
      <p className="text-display-xs text-primary">This is your starting line.</p>
      <p className="text-body-md text-on-surface-variant">
        Mark your next paper and Lemely shows how you’re moving, and which topics keep costing you marks.
      </p>
      <Button variant="primary" size="sm" className="justify-self-start" data-print="hide" onClick={onScan}>
        Mark another paper
      </Button>
    </section>
  )
}
