/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import type { PointerEvent as ReactPointerEvent, ReactNode } from "react"
import type { CapturedPage } from "@/lib/scan/captureModel"
import { issueLine, statusLine, type OrderFact } from "@/lib/scan/pageOrder"
import { Icon } from "./scanIcons"

type Bind = {
  onPointerDown: (e: ReactPointerEvent<HTMLElement>) => void
  onPointerMove: (e: ReactPointerEvent<HTMLElement>) => void
  onPointerUp: (e: ReactPointerEvent<HTMLElement>) => void
  onPointerCancel: (e: ReactPointerEvent<HTMLElement>) => void
  onContextMenu: (e: { preventDefault: () => void }) => void
  onClickCapture: (e: { preventDefault: () => void; stopPropagation: () => void }) => void
}

const ROW = "grid grid-cols-[36px_46px_minmax(0,1fr)_auto] items-center gap-3 min-h-19 select-none py-2 pe-1 touch-pan-y shadow-[inset_0_-1px_0_var(--color-outline-variant)] transition-colors duration-150"
const ARROW = "grid size-11 place-items-center rounded-button text-primary transition-colors duration-150 hover:bg-primary-container disabled:pointer-events-none disabled:opacity-40"

/**
 * One page in the order list: grip, thumbnail, name and what happened to it, Move earlier and Move later.
 * A moved page is tinted and says so in words; so is a page whose number could not be read. Colour never
 * carries it alone.
 */
export function OrderRow({ page, fact, read, count, selected, over, lifted, pending, bind, onSelect, onEdit, onMove }: {
  page: CapturedPage
  fact: OrderFact
  /** Whether any page number has been read: until one has, an untouched page says nothing about its order. */
  read: boolean
  count: number
  selected: boolean
  /** A dragged page would land here. */
  over: boolean
  /** This page is being dragged. */
  lifted: boolean
  pending: boolean
  bind: Bind
  onSelect: () => void
  onEdit: () => void
  onMove: (to: number) => void
}) {
  const issue = issueLine(page)
  const bad = issue !== null || fact.unclear
  const moved = fact.byYou || fact.from > 0
  const tone = bad ? "bg-error-container/70" : moved ? "bg-primary-container/60" : selected ? "tablet:bg-primary-container/50" : ""
  const ring = bad ? "ring-2 ring-error" : moved ? "ring-2 ring-primary" : "ring-1 ring-outline"
  const note = issue ?? statusLine(fact, read)
  let cue: ReactNode = null
  if (!issue && fact.unclear) cue = <Icon.Question />
  else if (!issue && fact.from > 0) cue = fact.from > fact.place ? <Icon.ArrowUp /> : <Icon.ArrowDown />
  const noteTone = bad ? "text-on-error-container" : moved ? "text-on-primary-container" : "text-on-surface-variant"
  return (
    <li
      data-slot={fact.place - 1}
      data-page={page.id}
      {...bind}
      onFocus={onSelect}
      // A press picks the row for the preview, as a click would; a key reaches it through focus.
      onPointerDown={(e) => { onSelect(); bind.onPointerDown(e) }}
      className={`${ROW} ${tone} ${lifted ? "opacity-40" : ""} ${over ? "rounded-row outline-2 -outline-offset-2 outline-primary" : ""}`}
    >
      <span data-grip aria-hidden="true" className="grid h-11 touch-none cursor-grab place-items-center text-on-surface-variant active:cursor-grabbing"><Icon.Grip /></span>
      <button type="button" onClick={onEdit} disabled={pending} aria-label={`Fix crop, page ${fact.place}`} className={`relative aspect-3/4 w-11.5 overflow-hidden rounded-md bg-surface-container-lowest ${ring}`}>
        <img src={page.url} alt="" draggable={false} className="size-full object-cover object-top" />
      </button>
      <div className="grid min-w-0 gap-px">
        <b className="text-md font-bold">Page {fact.place}</b>
        <span className={`flex items-center gap-1 text-xs font-medium ${noteTone}`}>{cue}{note}</span>
      </div>
      <div className="flex">
        <button type="button" data-move="earlier" aria-label={`Move page ${fact.place} earlier`} disabled={pending || fact.place === 1} onClick={() => onMove(fact.place - 2)} className={ARROW}><Icon.Up /></button>
        <button type="button" data-move="later" aria-label={`Move page ${fact.place} later`} disabled={pending || fact.place === count} onClick={() => onMove(fact.place)} className={ARROW}><Icon.Down /></button>
      </div>
    </li>
  )
}

/**
 * The row a page will take once added: a button for the next page, a quiet line for the ones after.
 * `wideOnly` keeps the button off a phone, where the bar already has an Add page button.
 */
export function GhostRow({ number, onAdd, pending, later = false, wideOnly = false }: { number: number; onAdd?: () => void; pending?: boolean; later?: boolean; wideOnly?: boolean }) {
  const mark = (
    <span className="grid aspect-3/4 w-11.5 place-items-center rounded-md outline-2 -outline-offset-2 outline-dashed outline-outline">
      {later ? <b className="font-mono text-md font-semibold text-on-surface-variant">{number}</b> : <Icon.Plus />}
    </span>
  )
  if (later) {
    return (
      <li className="grid min-h-19 grid-cols-[36px_46px_minmax(0,1fr)] items-center gap-3 py-2 shadow-[inset_0_-1px_0_var(--color-outline-variant)]">
        <span />{mark}
        <div className="grid gap-px"><b className="text-md font-bold text-on-surface-variant">Page {number}</b><span className="text-xs font-medium text-on-surface-variant">Not added yet</span></div>
      </li>
    )
  }
  return (
    <li className={`shadow-[inset_0_-1px_0_var(--color-outline-variant)] ${wideOnly ? "max-tablet:hidden" : ""}`}>
      <button type="button" onClick={onAdd} disabled={pending} className="grid min-h-19 w-full grid-cols-[36px_46px_minmax(0,1fr)] items-center gap-3 py-2 text-start text-primary transition-colors duration-150 hover:bg-primary-container/40 disabled:pointer-events-none disabled:opacity-50">
        <span />{mark}
        <div className="grid gap-px"><b className="text-md font-bold">Add page</b><span className="text-xs font-medium text-on-surface-variant">Page {number}</span></div>
      </button>
    </li>
  )
}
