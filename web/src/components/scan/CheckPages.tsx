/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { PageTiles } from "./MarkingBoard"
import { Icon } from "./scanIcons"
import { btnLink } from "./styles"

/**
 * Every page of the scan on the check screen, in order. Pages added since the paper was first checked are
 * ringed and tagged New until the student confirms; "Review order" goes back to the order step with every
 * page kept. On a phone it is a block in the column; on a desktop it is a panel beside the paper.
 */
export function CheckPages({ className = "", thumbs, expected, fresh, kept, onReviewOrder }: {
  /** Where the screen puts it (the desktop grid cell). */
  className?: string
  thumbs: (string | null)[]
  /** How many pages the paper has, so a missing page keeps its place in the grid. */
  expected: number | null
  /** 1-based places of the new pages. */
  fresh: readonly number[]
  /** The paper is being changed: the pages stay as they are. A phone shows them as a line under the picker instead. */
  kept: boolean
  onReviewOrder?: () => void
}) {
  const n = thumbs.length
  const news = fresh.length > 0 && !kept
  const chip = "rounded-chip px-2 text-xs leading-5.5"
  return (
    <section aria-label="Your pages" className={`grid gap-2 tablet:gap-3.5 tablet:rounded-card tablet:bg-surface-container-lowest tablet:p-4.5 tablet:shadow-panel ${kept ? "max-tablet:hidden" : ""} ${className}`}>
      <div className="flex min-h-11 items-center gap-2">
        <h2 className="text-md font-extrabold tablet:text-lg">Your pages</h2>
        <span className={`${chip} bg-primary-container font-mono font-semibold text-on-primary-container`}>{kept ? `${n} ${n === 1 ? "page" : "pages"} · kept` : n}</span>
        {news ? <span className={`${chip} bg-primary font-bold text-on-primary`}>{fresh.length} new</span> : null}
        <span className="flex-1" />
        {kept ? (
          <span className="grid size-6 place-items-center rounded-full bg-success text-surface" aria-hidden="true"><Icon.Tick width={16} height={16} /></span>
        ) : onReviewOrder ? (
          <button type="button" className={`${btnLink} -me-1.5`} onClick={onReviewOrder}>Review order</button>
        ) : null}
      </div>
      <PageTiles dense thumbs={thumbs} total={expected ?? undefined} fresh={news ? new Set(fresh.map((p) => p - 1)) : undefined} />
      {news ? <p className="sr-only">{`New pages: ${listPlaces(fresh)}.`}</p> : null}
      {news ? (
        <p className="flex items-center gap-2 text-dense font-semibold text-on-surface-variant max-tablet:hidden"><span aria-hidden="true" className="size-3.5 rounded-sm bg-primary" />New pages stay marked until you tap Yes, mark it.</p>
      ) : null}
    </section>
  )
}

/** "5, 8 and 9". */
function listPlaces(places: readonly number[]): string {
  if (places.length <= 1) return places.join("")
  return `${places.slice(0, -1).join(", ")} and ${places[places.length - 1]}`
}
