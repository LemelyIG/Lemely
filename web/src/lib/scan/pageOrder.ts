/* What the order step says about each page: kept pure so tests can break it one rule at a time.
 * The state itself lives in captureModel (pages, scanned, hand, sorted, baseline). */

import type { CapturedPage, CaptureState } from "./captureModel"

export interface OrderFact {
  id: string
  /** 1-based place in the current order. */
  place: number
  /** The number printed on the page (null: unreadable; undefined: not read). */
  printed: number | null | undefined
  /** The number could not be read, so the page sits last until the student says which page it is. */
  unclear: boolean
  /** The student moved it. */
  byYou: boolean
  /** Lemely moved it: the place it was scanned at, else 0. */
  from: number
  /** Added since the paper check first showed the pages. */
  isNew: boolean
}

/** Indices (into `seq`) of one longest strictly increasing run: the pages that did not have to move. */
function stayingIndices(seq: readonly number[]): Set<number> {
  const tails: number[] = []
  const prev: number[] = new Array<number>(seq.length).fill(-1)
  seq.forEach((value, i) => {
    let lo = 0
    let hi = tails.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (seq[tails[mid]] < value) lo = mid + 1
      else hi = mid
    }
    if (lo > 0) prev[i] = tails[lo - 1]
    tails[lo] = i
  })
  const keep = new Set<number>()
  for (let i = tails.length > 0 ? tails[tails.length - 1] : -1; i !== -1; i = prev[i]) keep.add(i)
  return keep
}

export function orderFacts(state: CaptureState): OrderFact[] {
  const scanned = state.scanned ?? state.pages.map((p) => p.id)
  const hand = new Set(state.hand ?? [])
  const baseline = new Set(state.baseline ?? [])
  const seq = state.pages.map((p) => scanned.indexOf(p.id))
  const staying = state.sorted ? stayingIndices(seq) : null
  return state.pages.map((p, i) => {
    const unclear = p.printed === null
    const byYou = !unclear && hand.has(p.id)
    const moved = staying !== null && !unclear && !byYou && !staying.has(i)
    return {
      id: p.id,
      place: i + 1,
      printed: p.printed,
      unclear,
      byYou,
      from: moved ? seq[i] + 1 : 0,
      isNew: baseline.size > 0 && !baseline.has(p.id),
    }
  })
}

/**
 * The words under a page's name: what happened to it, in plain terms. `read` is whether any page number has been
 * read (see `numbersRead`). Until one has, nothing is known about the order, so a page nobody touched says nothing:
 * "In order" is a claim that something checked.
 */
export function statusLine(fact: OrderFact, read = true): string {
  if (fact.unclear) return "Number unclear"
  if (fact.byYou) return "Moved by you"
  if (fact.from > 0) return `Moved ${fact.from > fact.place ? "up" : "down"} from ${fact.from}`
  if (fact.isNew) return "New"
  return read ? "In order" : ""
}

/** True once a read has put a number (or an unreadable mark) on at least one page. */
export function numbersRead(state: CaptureState): boolean {
  return state.pages.some((p) => p.printed !== undefined)
}

export interface OrderCounts { moved: number; unclear: number; isNew: number }
export function orderCounts(facts: readonly OrderFact[]): OrderCounts {
  return {
    moved: facts.filter((f) => f.byYou || f.from > 0).length,
    unclear: facts.filter((f) => f.unclear).length,
    isNew: facts.filter((f) => f.isNew).length,
  }
}

/** The one sentence under "Sorted by page number": what Lemely changed, then what it could not. */
export function sortSentence(facts: readonly OrderFact[]): string {
  const moved = facts.filter((f) => f.from > 0)
  const unclear = facts.filter((f) => f.unclear).length
  const parts: string[] = []
  if (moved.length === 1) parts.push(`Page ${moved[0].printed ?? moved[0].place} moved ${moved[0].from > moved[0].place ? "up" : "down"}.`)
  else if (moved.length > 1) parts.push(`${moved.length} pages moved.`)
  if (unclear === 1) parts.push("One number couldn’t be read, so that page stays last.")
  else if (unclear > 1) parts.push(`${unclear} numbers couldn’t be read, so those pages stay last.`)
  return parts.join(" ") || "Every page was already in order."
}

/** Positions (1-based) of the pages that are new, for the check screen. */
export function newPlaces(state: CaptureState): number[] {
  return orderFacts(state).filter((f) => f.isNew).map((f) => f.place)
}

/** "3 pages" for the bar; "3 of 10 pages" while the paper still lacks some. */
export function orderSub(have: number, expected: number | null | undefined): string {
  const noun = have === 1 ? "page" : "pages"
  return expected != null && have < expected ? `${have} of ${expected} pages` : `${have} ${noun}`
}

/** What is wrong with the page itself, said where the page is listed. */
export function issueLine(page: CapturedPage): string | null {
  if (page.issue === "blurry") return "Blurry"
  if (page.issue === "cut_off") return `Cut off at the ${page.edge ?? "edge"}`
  return null
}
