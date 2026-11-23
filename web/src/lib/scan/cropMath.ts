import type { Quad } from "@/lib/scanner"

/* Fix crop maths (mock script in final.html: four corners, pointer drag clamped to the
 * stage, arrow keys move 4px). Corners are TL, TR, BR, BL in stage pixels.
 *
 * Nothing here ever returns NaN or a corner outside the stage: bad numbers collapse to
 * the stage origin or edge, and a saved crop that cannot be read falls back to the default
 * corners. Corners may cross or collapse (a zero-area crop is representable); judging
 * whether the crop is usable is the caller's job, not this module's. */

/** Four corners as fractions of the photo (TL, TR, BR, BL) plus rotation. Same shape as
 * `PageCrop` in the marking types module (Task 8), declared here so this module stands
 * alone; the two are structurally identical, so either assigns to the other. */
export interface PageCrop {
  page: number
  corners: [number, number][]
  rotation: 0 | 90 | 180 | 270
}

export type Corner = [number, number]
export type Corners = [Corner, Corner, Corner, Corner]
export const NUDGE_PX = 4
export const CORNER_LABELS = ["Top left corner", "Top right corner", "Bottom right corner", "Bottom left corner"] as const

const DEFAULT_INSET = 0.06
const MAX_INSET = 0.5

/** Rounds, and turns -0 into 0 so a value never prints or compares as "-0". */
const round = (n: number, places = 4) => Math.round(n * 10 ** places) / 10 ** places + 0

/** A stage side: NaN and negative sizes are zero. */
const side = (n: number) => (n > 0 ? n : 0)

const unit = (n: number) => Math.min(1, Math.max(0, n || 0))

const validIndex = (index: number) => Number.isInteger(index) && index >= 0 && index < 4

export function clampCorner([x, y]: Corner, width: number, height: number): Corner {
  // The trailing `|| 0` sends NaN and -0 to 0; Infinity is handled by the min/max.
  return [Math.max(0, Math.min(side(width), x)) || 0, Math.max(0, Math.min(side(height), y)) || 0]
}

export function moveCorner(corners: Corners, index: number, point: Corner, width: number, height: number): Corners {
  const next = [...corners] as Corners
  if (validIndex(index)) next[index] = clampCorner(point, width, height)
  return next
}

// A Map, not an object: `NUDGE["constructor"]` on a plain object is a function.
const NUDGE = new Map<string, Corner>([
  ["ArrowUp", [0, -NUDGE_PX]],
  ["ArrowDown", [0, NUDGE_PX]],
  ["ArrowLeft", [-NUDGE_PX, 0]],
  ["ArrowRight", [NUDGE_PX, 0]],
])

export function nudgeCorner(corners: Corners, index: number, key: string, width: number, height: number): Corners | null {
  const d = NUDGE.get(key)
  if (!d || !validIndex(index)) return null
  const [x, y] = corners[index]
  return moveCorner(corners, index, [round(x + d[0], 2), round(y + d[1], 2)], width, height)
}

const ROTATIONS: readonly PageCrop["rotation"][] = [0, 90, 180, 270]

export function nextRotation(r: PageCrop["rotation"]): PageCrop["rotation"] {
  return ROTATIONS.includes(r) ? (((r + 90) % 360) as PageCrop["rotation"]) : 0
}

export function defaultCorners(width: number, height: number, inset = DEFAULT_INSET): Corners {
  const w = side(width)
  const h = side(height)
  const k = Number.isFinite(inset) ? Math.min(MAX_INSET, Math.max(0, inset)) : DEFAULT_INSET
  const ix = round(w * k, 2)
  const iy = round(h * k, 2)
  return [[ix, iy], [round(w - ix, 2), iy], [round(w - ix, 2), round(h - iy, 2)], [ix, round(h - iy, 2)]]
}

export function cornersFromQuad(quad: Quad, srcWidth: number, srcHeight: number, width: number, height: number): Corners {
  const readable =
    quad.length === 4 &&
    quad.every((p) => Number.isFinite(p.x) && Number.isFinite(p.y)) &&
    Number.isFinite(srcWidth) &&
    Number.isFinite(srcHeight) &&
    srcWidth > 0 &&
    srcHeight > 0
  if (!readable) return defaultCorners(width, height)
  return quad.map((p): Corner => {
    const [x, y] = clampCorner([(p.x / srcWidth) * width, (p.y / srcHeight) * height], width, height)
    return [round(x, 2), round(y, 2)]
  }) as Corners
}

/** Corners as photo fractions for the server. A stage with no size has no fractions, so
 * it throws rather than send NaN. */
export function toPageCrop(page: number, corners: Corners, width: number, height: number, rotation: PageCrop["rotation"]): PageCrop {
  if (!(Number.isFinite(width) && width > 0 && Number.isFinite(height) && height > 0)) {
    throw new RangeError(`stage size must be positive, got ${width}x${height}`)
  }
  return {
    page,
    corners: corners.map(([x, y]): [number, number] => [round(unit(x / width)), round(unit(y / height))]),
    rotation,
  }
}

const readableCorners = (corners: unknown): corners is [number, number][] =>
  Array.isArray(corners) &&
  corners.length === 4 &&
  corners.every((c) => Array.isArray(c) && c.length === 2 && Number.isFinite(c[0]) && Number.isFinite(c[1]))

export function fromPageCrop(crop: PageCrop, width: number, height: number): Corners {
  if (!readableCorners(crop.corners)) return defaultCorners(width, height)
  const w = side(width)
  const h = side(height)
  return crop.corners.map(([x, y]): Corner => [round(unit(x) * w, 2), round(unit(y) * h, 2)]) as Corners
}
