import type { PageCrop } from "@/lib/markingTypes"
import type { Quad } from "@/lib/scanner"
import type { Edge, PageIssue } from "@/lib/scan/pageQuality"

/* The page stack (mock C5). A blurry page blocks Done and is replaced by the next
 * capture ("Page 4 blurry · retaking"). A cut-off page passes capture but blocks
 * "Next: check paper" until its crop is saved or it is retaken. */

export interface CapturedPage {
  id: string
  /** Corrected (or cropped) page, what gets sent. */
  url: string
  /** The raw frame, kept so Fix crop can re-warp from the original. */
  originalUrl: string
  sourceWidth: number
  sourceHeight: number
  /** The detected quad in source pixels, or null for a manual shot with no page found. */
  quad: Quad | null
  issue: PageIssue | null
  edge: Edge | null
  crop: PageCrop | null
  /** The number printed on the page: a number once read (or given by the student), null when it could not be read, undefined before any read. */
  printed?: number | null
}

export interface CaptureState {
  pages: CapturedPage[]
  /** The page the next capture replaces. */
  retakeId: string | null
  /** Bumps on every capture; drives the Captured flash and badge bump. */
  flash: number
  /** Page ids in the order they were scanned. A sort or a drag changes `pages`, never this. */
  scanned?: readonly string[]
  /** Pages the student moved by hand since the last sort. */
  hand?: readonly string[]
  /** True while `pages` sits in printed-number order: a sort ran and was not undone. */
  sorted?: boolean
  /** Which pages, as `id|image`, went up with the last send: a changed crop or order is a changed scan. */
  sentKey?: string
  /** The pages the paper check first showed. Pages that are not in it were added since and stay marked as new. */
  baseline?: readonly string[]
}

export type CaptureAction =
  | { type: "captured"; page: CapturedPage }
  | { type: "remove"; id: string }
  | { type: "retake"; id: string }
  | { type: "crop_saved"; id: string; crop: PageCrop; url: string }
  /** The numbers read off the pages; a page that already has one keeps it. */
  | { type: "numbers"; read: Record<string, number | null> }
  /** Put the pages in printed-number order; a page with no readable number goes last. */
  | { type: "sort" }
  /** Back to the order the pages were scanned in. */
  | { type: "unsort" }
  | { type: "move"; id: string; to: number }
  /** The student says which page an unreadable one is (1-based): it takes that number and that place. */
  | { type: "place"; id: string; page: number }
  /** The pages went up: remember them, and which ones the paper check saw first. */
  | { type: "sent" }
  | { type: "reset" }

export const initialCapture: CaptureState = { pages: [], retakeId: null, flash: 0 }

/** The key a send is judged by: the pages in their order, each with the image that goes up. */
export function pagesKey(pages: readonly CapturedPage[]): string {
  return pages.map((p) => `${p.id}|${p.url}`).join(",")
}

/** Pages changed since they last went up (added, removed, re-cropped, reordered). */
export function pagesChanged(state: CaptureState): boolean {
  return state.sentKey !== undefined && state.sentKey !== pagesKey(state.pages)
}

function relocate(pages: CapturedPage[], id: string, to: number): CapturedPage[] {
  const from = pages.findIndex((p) => p.id === id)
  if (from === -1) return pages
  const target = Math.max(0, Math.min(pages.length - 1, to))
  if (target === from) return pages
  const next = [...pages]
  const [page] = next.splice(from, 1)
  next.splice(target, 0, page)
  return next
}

export function captureReducer(state: CaptureState, action: CaptureAction): CaptureState {
  switch (action.type) {
    case "captured": {
      const { page } = action
      const index = state.retakeId ? state.pages.findIndex((p) => p.id === state.retakeId) : -1
      const pages = index === -1 ? [...state.pages, page] : state.pages.map((p, i) => (i === index ? page : p))
      const scanned = state.scanned ?? state.pages.map((p) => p.id)
      const replaced = index === -1 ? null : state.pages[index].id
      return {
        ...state,
        pages,
        retakeId: page.issue === "blurry" ? page.id : null,
        flash: state.flash + 1,
        scanned: replaced ? scanned.map((id) => (id === replaced ? page.id : id)) : [...scanned, page.id],
        hand: state.hand?.filter((id) => id !== replaced),
        // A page added after a sort is not in place yet.
        sorted: replaced ? state.sorted : false,
      }
    }
    case "remove":
      return {
        ...state,
        pages: state.pages.filter((p) => p.id !== action.id),
        retakeId: state.retakeId === action.id ? null : state.retakeId,
        scanned: state.scanned?.filter((id) => id !== action.id),
        hand: state.hand?.filter((id) => id !== action.id),
      }
    case "numbers":
      return { ...state, pages: state.pages.map((p) => (p.printed === undefined && p.id in action.read ? { ...p, printed: action.read[p.id] } : p)) }
    case "sort": {
      const scanned = state.scanned ?? state.pages.map((p) => p.id)
      const at = (p: CapturedPage): number => scanned.indexOf(p.id)
      const pages = [...state.pages].sort((a, b) => {
        const an = a.printed ?? Number.POSITIVE_INFINITY
        const bn = b.printed ?? Number.POSITIVE_INFINITY
        return an === bn ? at(a) - at(b) : an - bn
      })
      return { ...state, pages, scanned, hand: [], sorted: true }
    }
    case "unsort": {
      const scanned = state.scanned ?? state.pages.map((p) => p.id)
      const pages = [...state.pages].sort((a, b) => scanned.indexOf(a.id) - scanned.indexOf(b.id))
      return { ...state, pages, scanned, hand: [], sorted: false }
    }
    case "move": {
      const pages = relocate(state.pages, action.id, action.to)
      return pages === state.pages ? state : { ...state, pages, hand: [...new Set([...(state.hand ?? []), action.id])] }
    }
    case "place": {
      const pages = relocate(state.pages, action.id, action.page - 1).map((p) => (p.id === action.id ? { ...p, printed: action.page } : p))
      return { ...state, pages, hand: [...new Set([...(state.hand ?? []), action.id])] }
    }
    case "sent":
      return { ...state, sentKey: pagesKey(state.pages), baseline: state.baseline ?? state.pages.map((p) => p.id) }
    case "retake":
      return { ...state, retakeId: action.id }
    case "crop_saved":
      return {
        ...state,
        pages: state.pages.map((p) =>
          p.id === action.id
            ? { ...p, crop: action.crop, url: action.url, issue: p.issue === "cut_off" ? null : p.issue, edge: null }
            : p,
        ),
      }
    case "reset":
      return initialCapture
  }
}

export function canFinishCapture(state: CaptureState): boolean {
  return state.pages.length > 0 && !state.pages.some((p) => p.issue === "blurry")
}

export function canSendPages(state: CaptureState): boolean {
  return state.pages.length > 0 && state.pages.every((p) => p.issue === null)
}

export function firstProblem(
  state: CaptureState,
): { pageId: string; pageNo: number; message: string; action: "fix_crop" | "retake" } | null {
  const index = state.pages.findIndex((p) => p.issue !== null)
  if (index === -1) return null
  const page = state.pages[index]
  const pageNo = index + 1
  return page.issue === "blurry"
    ? { pageId: page.id, pageNo, message: `Page ${pageNo} is blurry.`, action: "retake" }
    : { pageId: page.id, pageNo, message: `Page ${pageNo} is cut off at the ${page.edge ?? "edge"}.`, action: "fix_crop" }
}

export type HintTone = "info" | "busy" | "error"

export function captureHint(
  state: CaptureState,
  live: { quadFound: boolean; stable: boolean; justCaptured: boolean; auto: boolean },
): { text: string; tone: HintTone } | null {
  const retakeIndex = state.retakeId ? state.pages.findIndex((p) => p.id === state.retakeId) : -1
  if (retakeIndex !== -1 && state.pages[retakeIndex].issue === "blurry") {
    return { text: `Page ${retakeIndex + 1} blurry · retaking`, tone: "error" }
  }
  if (live.justCaptured) return { text: "Captured", tone: "info" }
  if (live.quadFound && live.auto && !live.stable) return { text: "Hold still", tone: "busy" }
  return null
}

export function pageLabel(index: number, page: CapturedPage): string {
  if (page.issue === "cut_off") return `${index + 1} · cut off`
  if (page.issue === "blurry") return `${index + 1} · blurry`
  return String(index + 1)
}

export function countLabel(n: number): string {
  return `${n} ${n === 1 ? "page" : "pages"}`
}

/** Saved crops for upload, renumbered to the final page order. */
export function pageCrops(state: CaptureState): PageCrop[] {
  return state.pages.flatMap((p, i) => (p.crop ? [{ ...p.crop, page: i + 1 }] : []))
}
