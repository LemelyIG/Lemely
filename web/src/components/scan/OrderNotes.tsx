/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Binny } from "@/components/redesign/Binny"
import { Walkthrough } from "@/components/redesign/Walkthrough"
import { pageNumberReaderInstalled } from "@/lib/scan/pageNumbers"
import { sortSentence, type OrderFact } from "@/lib/scan/pageOrder"
import type { CapturedPage } from "@/lib/scan/captureModel"
import { Icon } from "./scanIcons"
import { btnLink, btnOutline, btnPrimary } from "./styles"

/** What Lemely did to the order, with the page numbers in a strip so the story reads at a glance. */
export function OrderSummary({ facts, sorted, pending, onUndo, onSortAgain }: {
  facts: readonly OrderFact[]
  sorted: boolean
  pending: boolean
  onUndo: () => void
  onSortAgain: () => void
}) {
  return (
    <section aria-label="What changed in the order" className="grid gap-2.5 rounded-inner bg-surface-container-lowest p-3.5 ring-1 ring-inset ring-outline-variant">
      <div className="flex items-center gap-2.5">
        <span className="grid size-7 flex-none place-items-center rounded-full bg-primary text-on-primary"><Icon.Tick width={16} height={16} /></span>
        <b className="flex-1 text-md font-extrabold">{sorted ? "Sorted by page number" : "Back to the order you scanned"}</b>
        <button type="button" onClick={sorted ? onUndo : onSortAgain} disabled={pending} className={`${btnLink} -me-1.5`}>{sorted ? "Undo" : "Sort again"}</button>
      </div>
      <ol aria-hidden="true" className="flex flex-wrap gap-1">
        {facts.map((f) => (
          <li
            key={f.id}
            className={`grid h-7 min-w-6.5 place-items-center rounded-lg px-1 font-mono text-dense font-semibold ${f.unclear ? "bg-error text-on-error" : f.byYou || f.from > 0 ? "bg-primary text-on-primary" : "bg-surface-container text-on-surface-variant"}`}
          >
            {f.unclear ? "?" : (f.printed ?? f.place)}
          </li>
        ))}
      </ol>
      <p className="text-dense text-on-surface-variant">{sorted ? sortSentence(facts) : "Nothing is sorted. Use Sort again to put them in order."}</p>
    </section>
  )
}

/** A page whose number could not be read: say so, and ask which page it is. */
export function WhichPage({ page, unclearCount, total, pending, onPlace }: {
  page: CapturedPage
  unclearCount: number
  total: number
  pending: boolean
  onPlace: (place: number) => void
}) {
  return (
    <div className="grid gap-3">
      <div role="alert" className="flex items-center gap-3 rounded-inner bg-error-container px-3.5 py-3 text-on-error-container">
        <img src={page.url} alt="" className="aspect-3/4 w-11 flex-none rounded-md object-cover object-top ring-2 ring-error" />
        <p className="flex-1 text-sm font-semibold leading-[1.35]">
          {unclearCount === 1 ? "We couldn’t read the number on one page." : `We couldn’t read the number on ${unclearCount} pages.`}
          <span className="mt-0.5 block text-dense font-medium">We put it last. Tell us which page it is.</span>
        </p>
      </div>
      <div role="group" aria-labelledby="which-page" className="grid gap-2">
        <b id="which-page" className="text-md font-extrabold">Which page is it?</b>
        <div className="grid grid-cols-4 gap-2 tablet:grid-cols-8">
          {Array.from({ length: total }, (_, i) => (
            <button key={i} type="button" onClick={() => onPlace(i + 1)} disabled={pending} aria-label={`Page ${i + 1}`} className={`${btnOutline} px-0 font-mono text-md`}>{i + 1}</button>
          ))}
        </div>
      </div>
    </div>
  )
}

/** The first time a student adds pages: three short steps, with Binny, then it folds away for good. */
export function AddPagesTip({ role, onDone }: { role: "student" | "teacher"; onDone: () => void }) {
  const sorts = pageNumberReaderInstalled()
  const steps = [
    ...(sorts ? [{ title: "We put your pages in order by page number." }] : []),
    { title: "Wrong? Drag a page, or use the arrows." },
    { title: "Happy? Tap Looks right." },
  ]
  return (
    <section aria-labelledby="add-tip" className="grid gap-3 rounded-card bg-surface-container-lowest p-4 shadow-panel">
      <div className="flex items-center gap-3">
        <span className="grid h-17.5 w-16 flex-none place-items-center rounded-tile bg-primary-container">
          <Binny mood="happy" size={role === "student" ? 52 : 46} headCrop={role === "teacher"} />
        </span>
        <h2 id="add-tip" className="text-lg font-extrabold leading-tight">Adding pages? Here’s how it works.</h2>
      </div>
      <Walkthrough steps={steps} />
      <button type="button" className={btnPrimary} onClick={onDone}>Got it</button>
    </section>
  )
}
