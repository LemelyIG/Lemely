import type { PageCrop } from "@/lib/markingTypes"
import type { CapturedPage } from "@/lib/scan/captureModel"
import { clampCorner, cornersFromQuad, defaultCorners, nudgeCorner, type Corner, type Corners } from "@/lib/scan/cropMath"

/* Fix crop stage geometry. The photo is shown `object-contain` and may be turned in 90 degree
 * steps, so the stage box is not the photo. Corners are kept as fractions of the ORIGINAL
 * (unturned) photo, which is what the server and the re-warp read; everything here converts
 * between those and stage pixels. Pure and DOM-free so it runs under Vitest in Node.
 * Corners are clamped to the photo's edges and never NaN. */

type Rotation = PageCrop["rotation"]
export interface Rect { x: number; y: number; w: number; h: number }
export type Fractions = [number, number][]

const EMPTY: Rect = { x: 0, y: 0, w: 0, h: 0 }
const round = (n: number) => Math.round(n * 1e4) / 1e4 + 0
const positive = (n: number) => Number.isFinite(n) && n > 0
const turned = (r: Rotation) => r === 90 || r === 270

/** Where a photo of `nw` x `nh` (turned by `rotation`) lands in an `sw` x `sh` stage, `object-contain`. */
export function containedRect(nw: number, nh: number, sw: number, sh: number, rotation: Rotation): Rect {
  if (!(positive(nw) && positive(nh) && positive(sw) && positive(sh))) return EMPTY
  const dw = turned(rotation) ? nh : nw
  const dh = turned(rotation) ? nw : nh
  const scale = Math.min(sw / dw, sh / dh)
  const w = dw * scale
  const h = dh * scale
  return { x: (sw - w) / 2, y: (sh - h) / 2, w, h }
}

/** The box the unturned `<img>` must occupy so that, once CSS-rotated about its centre, it fills `rect`. */
export function imageBox(rect: Rect, rotation: Rotation): Rect {
  if (!turned(rotation)) return rect
  const cx = rect.x + rect.w / 2
  const cy = rect.y + rect.h / 2
  return { x: cx - rect.h / 2, y: cy - rect.w / 2, w: rect.h, h: rect.w }
}

/** A point of the unturned photo (0..1) as it appears after turning clockwise. */
function turn([x, y]: Corner, rotation: Rotation): Corner {
  if (rotation === 90) return [1 - y, x]
  if (rotation === 180) return [1 - x, 1 - y]
  if (rotation === 270) return [y, 1 - x]
  return [x, y]
}

function unturn([u, v]: Corner, rotation: Rotation): Corner {
  if (rotation === 90) return [v, 1 - u]
  if (rotation === 180) return [1 - u, 1 - v]
  if (rotation === 270) return [1 - v, u]
  return [u, v]
}

export function cornersToStage(fractions: Fractions, rotation: Rotation, rect: Rect): Corners {
  return fractions.map((f): Corner => {
    const [u, v] = turn(f, rotation)
    return [rect.x + u * rect.w, rect.y + v * rect.h]
  }) as Corners
}

/** Move corner `index` to a stage point; the result stays inside the photo. */
export function moveFraction(fractions: Fractions, index: number, point: Corner, rotation: Rotation, rect: Rect): Fractions {
  if (!(positive(rect.w) && positive(rect.h)) || !Number.isInteger(index) || index < 0 || index >= fractions.length) return fractions
  const [lx, ly] = clampCorner([point[0] - rect.x, point[1] - rect.y], rect.w, rect.h)
  const [x, y] = unturn([lx / rect.w, ly / rect.h], rotation)
  return fractions.map((f, i): [number, number] => (i === index ? [round(x), round(y)] : f))
}

/** Arrow-key nudge of 4 stage pixels (the screen direction, whatever the turn), or null for other keys. */
export function nudgeFraction(fractions: Fractions, index: number, key: string, rotation: Rotation, rect: Rect): Fractions | null {
  if (!(positive(rect.w) && positive(rect.h)) || !Number.isInteger(index) || index < 0 || index >= fractions.length) return null
  const local = cornersToStage(fractions, rotation, rect).map(([x, y]): Corner => [x - rect.x, y - rect.y]) as Corners
  const next = nudgeCorner(local, index, key, rect.w, rect.h)
  if (!next) return null
  return moveFraction(fractions, index, [next[index][0] + rect.x, next[index][1] + rect.y], rotation, rect)
}

/** Starting corners: the saved crop, else the detected page, else a 6% inset. */
export function initialFractions(page: CapturedPage): Fractions {
  if (page.crop && page.crop.corners.length === 4) return page.crop.corners.map(([x, y]): [number, number] => [x, y])
  const { sourceWidth: w, sourceHeight: h, quad } = page
  if (quad && positive(w) && positive(h)) {
    return cornersFromQuad(quad, w, h, w, h).map(([x, y]): [number, number] => [round(x / w), round(y / h)])
  }
  return defaultCorners(1, 1)
}
