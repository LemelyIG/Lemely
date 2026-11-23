import type { Quad } from "@/lib/scanner"

/* Bad-page detection for scanner capture (mock "Bad page": a blurry page blocks and must
 * be retaken; "Your pages": a cut-off page is flagged first with Fix crop).
 * Variance of the Laplacian on the downscaled luma the scanner already computes. Sharp
 * handwriting at 320px scores well above 100; a shaken photo scores under 40.
 *
 * Fail-safe direction: a frame that cannot be measured (too small, short buffer, NaN)
 * reads as blurry, so a corrupt capture is retaken rather than sent. A quad that cannot
 * be read (NaN corner) reads as not cut off, because an invented edge would send the
 * student to Fix crop with nothing to fix. */

export const BLUR_VARIANCE_THRESHOLD = 40

export function laplacianVariance(luma: Float32Array, width: number, height: number): number {
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 3 || height < 3) return 0
  if (luma.length < width * height) return 0
  let sum = 0
  let sumSq = 0
  let n = 0
  for (let y = 1; y < height - 1; y++) {
    for (let x = 1; x < width - 1; x++) {
      const i = y * width + x
      const v = 4 * luma[i] - luma[i - 1] - luma[i + 1] - luma[i - width] - luma[i + width]
      sum += v
      sumSq += v * v
      n += 1
    }
  }
  const mean = sum / n
  // Rounding can leave a hair under zero on a flat frame.
  return Math.max(0, sumSq / n - mean * mean)
}

export function isBlurry(luma: Float32Array, width: number, height: number, threshold = BLUR_VARIANCE_THRESHOLD): boolean {
  const limit = Number.isNaN(threshold) ? BLUR_VARIANCE_THRESHOLD : threshold
  // Written as a negated >= so a NaN variance (NaN pixels) is blurry too.
  return !(laplacianVariance(luma, width, height) >= limit)
}

export type Edge = "top" | "bottom" | "left" | "right"
export type PageIssue = "blurry" | "cut_off"

/** The page edge that runs off the frame, bottom first (the usual miss). Judged by the
 * quad's extreme corners, so a rotated page counts as cut off when a corner leaves. */
export function cutOffEdge(quad: Quad, width: number, height: number, margin = 2): Edge | null {
  const xs = quad.map((p) => p.x)
  const ys = quad.map((p) => p.y)
  if (Math.max(...ys) >= height - margin) return "bottom"
  if (Math.min(...ys) <= margin) return "top"
  if (Math.min(...xs) <= margin) return "left"
  if (Math.max(...xs) >= width - margin) return "right"
  return null
}

export function assessPage(input: {
  luma: Float32Array
  lumaWidth: number
  lumaHeight: number
  quad: Quad | null
  frameWidth: number
  frameHeight: number
}): { issue: PageIssue | null; edge: Edge | null } {
  if (isBlurry(input.luma, input.lumaWidth, input.lumaHeight)) return { issue: "blurry", edge: null }
  const edge = input.quad ? cutOffEdge(input.quad, input.frameWidth, input.frameHeight) : null
  return edge ? { issue: "cut_off", edge } : { issue: null, edge: null }
}
