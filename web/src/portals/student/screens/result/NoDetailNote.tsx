/* Hallmark · pre-emit critique: P4 H3 E4 S4 R5 V3 */

/* Keep-list K4/K5: a record with no per-question detail says so plainly, and never as an error. */
export function NoDetailNote() {
  return (
    <section className="s1-note" data-tone="first">
      <p className="text-display-xs text-primary">No per-question detail for this paper</p>
      <p className="text-body-md text-on-surface-variant">Per-question detail is only kept for papers marked in Lemely.</p>
    </section>
  )
}
