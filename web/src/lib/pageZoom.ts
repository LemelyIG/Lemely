/*
 * The zoom and pan arithmetic of the whole-page viewer, kept pure so it runs under
 * vitest's Node environment (D3.20) and the component only wires events to it.
 *
 * Coordinates are measured from the viewport's centre, in CSS pixels. A `View` is how
 * the page is drawn: scaled by `scale` about its own centre, then moved by (`x`, `y`).
 * `scale` 1 is "fit": the page at the size it first appears, centred.
 */

export interface Point {
  x: number
  y: number
}

export interface Size {
  width: number
  height: number
}

export interface View extends Point {
  scale: number
}

export const MIN_SCALE = 1
export const MAX_SCALE = 6
/** One press of the zoom buttons or the +/- keys. */
export const ZOOM_STEP = 1.5
/** The scale a double tap or double click zooms to. */
export const DOUBLE_TAP_SCALE = 2.5

export const FIT: View = { scale: MIN_SCALE, x: 0, y: 0 }

const clamp = (value: number, low: number, high: number): number => Math.min(high, Math.max(low, value))

export function clampScale(scale: number): number {
  return Number.isFinite(scale) ? clamp(scale, MIN_SCALE, MAX_SCALE) : MIN_SCALE
}

/**
 * Keeps the page from being dragged off the screen: where it is larger than the viewport
 * it may move only until its edge meets the viewport's edge, and where it is smaller (or
 * equal) it stays centred.
 */
export function clampView(view: View, viewport: Size, page: Size): View {
  const scale = clampScale(view.scale)
  const slackX = Math.max(0, (page.width * scale - viewport.width) / 2)
  const slackY = Math.max(0, (page.height * scale - viewport.height) / 2)
  return {
    scale,
    // `0 - slack`, not `-slack`: a page with no slack must clamp to +0, never -0.
    x: clamp(Number.isFinite(view.x) ? view.x : 0, 0 - slackX, slackX),
    y: clamp(Number.isFinite(view.y) ? view.y : 0, 0 - slackY, slackY),
  }
}

/** Zooms to `scale`, keeping the page point under `anchor` where it is on the screen. */
export function zoomAt(view: View, scale: number, anchor: Point, viewport: Size, page: Size): View {
  const next = clampScale(scale)
  const ratio = next / view.scale
  return clampView(
    { scale: next, x: anchor.x - (anchor.x - view.x) * ratio, y: anchor.y - (anchor.y - view.y) * ratio },
    viewport,
    page,
  )
}

/** One step in (`1`) or out (`-1`); stepping out to the minimum lands exactly on fit. */
export function stepZoom(view: View, direction: 1 | -1, anchor: Point, viewport: Size, page: Size): View {
  const scale = direction === 1 ? view.scale * ZOOM_STEP : view.scale / ZOOM_STEP
  if (clampScale(scale) <= MIN_SCALE) return FIT
  return zoomAt(view, scale, anchor, viewport, page)
}

/** Moves the page by (`dx`, `dy`) screen pixels, held inside the viewport's reach. */
export function panBy(view: View, dx: number, dy: number, viewport: Size, page: Size): View {
  return clampView({ ...view, x: view.x + dx, y: view.y + dy }, viewport, page)
}

/** Double tap: back to fit when already zoomed in, otherwise in on the tapped point. */
export function toggleZoom(view: View, anchor: Point, viewport: Size, page: Size): View {
  return view.scale > MIN_SCALE * 1.05 ? FIT : zoomAt(view, DOUBLE_TAP_SCALE, anchor, viewport, page)
}

/**
 * A two-finger pinch. `start` is the view when the second finger landed, `startMid` and
 * `startDistance` the fingers' midpoint and spread then; `mid` and `distance` are now.
 * The page point that was under the first midpoint follows the midpoint, so pinching also pans.
 */
export function pinchTo(
  start: View,
  startMid: Point,
  startDistance: number,
  mid: Point,
  distance: number,
  viewport: Size,
  page: Size,
): View {
  if (!(startDistance > 0) || !Number.isFinite(distance)) return clampView(start, viewport, page)
  const scale = clampScale(start.scale * (distance / startDistance))
  const ratio = scale / start.scale
  return clampView(
    { scale, x: mid.x - (startMid.x - start.x) * ratio, y: mid.y - (startMid.y - start.y) * ratio },
    viewport,
    page,
  )
}

/** Browsers report a wheel step in pixels, lines or pages. */
const LINE_PX = 16
const PAGE_PX = 400

/**
 * The factor a wheel event scales the page by. A trackpad pinch arrives as a wheel event
 * with `ctrlKey` set and small deltas, so it gets a steeper curve than a mouse wheel.
 */
export function wheelFactor(deltaY: number, deltaMode: number, ctrlKey: boolean): number {
  const pixels = deltaMode === 1 ? deltaY * LINE_PX : deltaMode === 2 ? deltaY * PAGE_PX : deltaY
  const capped = clamp(pixels, -240, 240)
  return Math.exp(-capped * (ctrlKey ? 0.01 : 0.0018))
}

/** The percentage the zoom readout shows: fit is 100%. */
export function zoomPercent(scale: number): number {
  return Math.round(clampScale(scale) * 100)
}
