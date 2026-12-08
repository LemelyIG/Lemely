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
}

export interface CaptureState {
  pages: CapturedPage[]
  /** The page the next capture replaces. */
  retakeId: string | null
  /** Bumps on every capture; drives the Captured flash and badge bump. */
  flash: number
}

export type CaptureAction =
  | { type: "captured"; page: CapturedPage }
  | { type: "remove"; id: string }
  | { type: "retake"; id: string }
  | { type: "crop_saved"; id: string; crop: PageCrop; url: string }
  | { type: "reset" }

export const initialCapture: CaptureState = { pages: [], retakeId: null, flash: 0 }

export function captureReducer(state: CaptureState, action: CaptureAction): CaptureState {
  switch (action.type) {
    case "captured": {
      const { page } = action
      const index = state.retakeId ? state.pages.findIndex((p) => p.id === state.retakeId) : -1
      const pages = index === -1 ? [...state.pages, page] : state.pages.map((p, i) => (i === index ? page : p))
      return { pages, retakeId: page.issue === "blurry" ? page.id : null, flash: state.flash + 1 }
    }
    case "remove":
      return {
        ...state,
        pages: state.pages.filter((p) => p.id !== action.id),
        retakeId: state.retakeId === action.id ? null : state.retakeId,
      }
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
