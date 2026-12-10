/* How big a captured page may be, in pixels and in bytes. A capture is never refused for its size
 * or its shape: one that is too big is scaled down, keeping its aspect, so a 16:9, a 9:16 and a 4:3
 * frame all come through. Nothing here looks at the ratio of the sides. */

/** The server's page target (`MAX_PAGE_PX` in lemely/io/_scan_common.py; a vitest reads that file and
 * fails if the two drift). A page above it is scaled down there, so a capture above it is wasted. */
export const MAX_PAGE_PX = 16_000_000

/** What a capture is brought down to: a 4K UHD frame (8.3 Mpx), so a 4K stream passes untouched and a
 * 12 Mpx phone still comes down to 3.3 x 2.5 k. The marking models are shown at most 2576 px on a
 * page's long edge (`image_fit.py`), so more buys nothing and costs upload bytes. */
export const CAPTURE_TARGET_PX = 3840 * 2160

/** The most one page's JPEG may weigh. The upload cap is 25 MB for the whole scan
 * (`MAX_UPLOAD_BYTES` in lemely/web/upload_utils.py), so this keeps a 16-page paper inside it. */
export const PAGE_BYTE_BUDGET = 1_500_000

/** JPEG qualities tried in turn, best first, until one fits the budget. */
const JPEG_QUALITIES = [0.92, 0.82, 0.72, 0.62] as const

export interface Size {
  width: number
  height: number
}

/** `width` x `height` scaled down, never up, so the pixels are at most `cap` (and never over the
 * server's page target). The shape is kept to the pixel. Null only when there is no size to scale. */
export function fitToPixelCap(width: number, height: number, cap = CAPTURE_TARGET_PX): Size | null {
  if (!(Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0)) return null
  const limit = Math.min(cap, MAX_PAGE_PX)
  if (width * height <= limit) return { width, height }
  const scale = Math.sqrt(limit / (width * height))
  // Floored, so the product cannot round up past the cap; a very thin frame keeps at least a pixel.
  return { width: Math.max(1, Math.floor(width * scale)), height: Math.max(1, Math.floor(height * scale)) }
}

/** `encode(quality)` at falling qualities until the blob fits `budget`; the smallest one when none
 * does (a page is kept soft rather than refused). Null when the browser cannot encode at all. */
export async function encodeWithinBudget(
  encode: (quality: number) => Promise<Blob | null>,
  budget = PAGE_BYTE_BUDGET,
): Promise<Blob | null> {
  let best: Blob | null = null
  for (const quality of JPEG_QUALITIES) {
    const blob = await encode(quality)
    if (!blob) return best
    best = blob
    if (blob.size <= budget) return blob
  }
  return best
}
