import { describe, expect, it } from "vitest"
import {
  assessPage,
  BLUR_VARIANCE_THRESHOLD,
  cutOffEdge,
  isBlurry,
  laplacianVariance,
} from "@/lib/scan/pageQuality"
import type { Quad } from "@/lib/scanner"

function checker(w: number, h: number): Float32Array {
  const out = new Float32Array(w * h)
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) out[y * w + x] = (x + y) % 2 === 0 ? 255 : 0
  return out
}
const flat = (w: number, h: number) => new Float32Array(w * h).fill(128)
const quad = (x0: number, y0: number, x1: number, y1: number): Quad => [
  { x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: y1 }, { x: x0, y: y1 },
]

/** 4x3 frame with one bright pixel of value `c` at (1,1): the two interior Laplacian
 * responses are 4c and -c, so the variance is exactly 6.25 * c * c. */
function spike(c: number): Float32Array {
  const out = new Float32Array(4 * 3)
  out[1 * 4 + 1] = c
  return out
}

describe("pageQuality", () => {
  it("sharp text has high variance, a flat page none", () => {
    expect(laplacianVariance(checker(20, 20), 20, 20)).toBeGreaterThan(1000)
    expect(laplacianVariance(flat(20, 20), 20, 20)).toBe(0)
    expect(laplacianVariance(flat(2, 2), 2, 2)).toBe(0)
    expect(isBlurry(flat(20, 20), 20, 20)).toBe(true)
    expect(isBlurry(checker(20, 20), 20, 20)).toBe(false)
  })

  it("cut-off edge, bottom first", () => {
    expect(cutOffEdge(quad(10, 10, 300, 239), 320, 240)).toBe("bottom")
    expect(cutOffEdge(quad(10, 1, 300, 200), 320, 240)).toBe("top")
    expect(cutOffEdge(quad(0, 10, 300, 200), 320, 240)).toBe("left")
    expect(cutOffEdge(quad(10, 10, 319, 200), 320, 240)).toBe("right")
    expect(cutOffEdge(quad(10, 10, 300, 200), 320, 240)).toBeNull()
  })

  it("assessPage: blurry beats cut-off; no quad is fine", () => {
    const base = { lumaWidth: 20, lumaHeight: 20, frameWidth: 320, frameHeight: 240 }
    expect(assessPage({ ...base, luma: flat(20, 20), quad: quad(10, 10, 300, 239) })).toEqual({ issue: "blurry", edge: null })
    expect(assessPage({ ...base, luma: checker(20, 20), quad: quad(10, 10, 300, 239) })).toEqual({ issue: "cut_off", edge: "bottom" })
    expect(assessPage({ ...base, luma: checker(20, 20), quad: null })).toEqual({ issue: null, edge: null })
  })

  describe("laplacianVariance edges", () => {
    it("is zero when either side is under 3px", () => {
      expect(laplacianVariance(checker(2, 9), 2, 9)).toBe(0)
      expect(laplacianVariance(checker(9, 2), 9, 2)).toBe(0)
      expect(laplacianVariance(new Float32Array(0), 0, 0)).toBe(0)
    })

    it("a single interior pixel has no spread, so no variance", () => {
      expect(laplacianVariance(checker(3, 3), 3, 3)).toBe(0)
    })

    it("a luma buffer shorter than width*height reads as zero, never NaN", () => {
      const v = laplacianVariance(new Float32Array(5), 20, 20)
      expect(v).toBe(0)
    })

    it("non-finite or fractional sizes read as zero", () => {
      expect(laplacianVariance(checker(20, 20), Number.NaN, 20)).toBe(0)
      expect(laplacianVariance(checker(20, 20), 20, Number.NaN)).toBe(0)
      expect(laplacianVariance(checker(20, 20), Infinity, 20)).toBe(0)
      expect(laplacianVariance(checker(20, 20), 19.5, 20)).toBe(0)
    })

    it("matches the closed form on a spike", () => {
      expect(laplacianVariance(spike(2), 4, 3)).toBe(25)
      expect(laplacianVariance(spike(4), 4, 3)).toBe(100)
    })

    it("is never negative", () => {
      const noise = new Float32Array(30 * 30).fill(0.1)
      expect(laplacianVariance(noise, 30, 30)).toBeGreaterThanOrEqual(0)
    })
  })

  describe("isBlurry thresholds", () => {
    it("default threshold is 40", () => {
      expect(BLUR_VARIANCE_THRESHOLD).toBe(40)
    })

    it("variance exactly on the threshold is sharp, a hair under is blurry", () => {
      expect(isBlurry(spike(2), 4, 3, 25)).toBe(false)
      expect(isBlurry(spike(2), 4, 3, 25.0001)).toBe(true)
      expect(isBlurry(spike(2), 4, 3, 24.9999)).toBe(false)
    })

    it("straddles the default threshold of 40", () => {
      expect(laplacianVariance(spike(2.5), 4, 3)).toBeLessThan(40) // 39.0625
      expect(isBlurry(spike(2.5), 4, 3)).toBe(true)
      expect(laplacianVariance(spike(2.6), 4, 3)).toBeGreaterThan(40) // 42.25
      expect(isBlurry(spike(2.6), 4, 3)).toBe(false)
    })

    it("a custom threshold of 0 never blocks, Infinity always does", () => {
      expect(isBlurry(flat(20, 20), 20, 20, 0)).toBe(false)
      expect(isBlurry(checker(20, 20), 20, 20, Infinity)).toBe(true)
    })

    it("a NaN threshold falls back to the default", () => {
      expect(isBlurry(flat(20, 20), 20, 20, Number.NaN)).toBe(true)
      expect(isBlurry(checker(20, 20), 20, 20, Number.NaN)).toBe(false)
    })

    it("a frame full of NaN is blurry, not waved through", () => {
      const bad = new Float32Array(20 * 20).fill(Number.NaN)
      expect(isBlurry(bad, 20, 20)).toBe(true)
      expect(isBlurry(bad, 20, 20, 0)).toBe(true)
    })

    it("a frame too small to measure is blurry", () => {
      expect(isBlurry(flat(2, 2), 2, 2)).toBe(true)
    })
  })

  describe("cutOffEdge boundaries", () => {
    it("bottom trips at height - margin, not before", () => {
      expect(cutOffEdge(quad(10, 10, 300, 238), 320, 240)).toBe("bottom")
      expect(cutOffEdge(quad(10, 10, 300, 237.99), 320, 240)).toBeNull()
    })

    it("top trips at margin, not after", () => {
      expect(cutOffEdge(quad(10, 2, 300, 200), 320, 240)).toBe("top")
      expect(cutOffEdge(quad(10, 2.01, 300, 200), 320, 240)).toBeNull()
    })

    it("left trips at margin, right at width - margin", () => {
      expect(cutOffEdge(quad(2, 10, 300, 200), 320, 240)).toBe("left")
      expect(cutOffEdge(quad(2.01, 10, 300, 200), 320, 240)).toBeNull()
      expect(cutOffEdge(quad(10, 10, 318, 200), 320, 240)).toBe("right")
      expect(cutOffEdge(quad(10, 10, 317.99, 200), 320, 240)).toBeNull()
    })

    it("honours a custom margin, zero included", () => {
      expect(cutOffEdge(quad(10, 10, 300, 239), 320, 240, 0)).toBeNull()
      expect(cutOffEdge(quad(10, 10, 300, 240), 320, 240, 0)).toBe("bottom")
      expect(cutOffEdge(quad(10, 10, 300, 230), 320, 240, 10)).toBe("bottom")
    })

    it("reports the first edge in order when several run off", () => {
      expect(cutOffEdge(quad(-5, -5, 400, 300), 320, 240)).toBe("bottom")
      expect(cutOffEdge(quad(-5, -5, 300, 200), 320, 240)).toBe("top")
      expect(cutOffEdge(quad(-5, 10, 400, 200), 320, 240)).toBe("left")
    })

    it("corners beyond the frame count as cut off", () => {
      expect(cutOffEdge(quad(10, 10, 300, 900), 320, 240)).toBe("bottom")
      expect(cutOffEdge(quad(10, -40, 300, 200), 320, 240)).toBe("top")
      expect(cutOffEdge(quad(-40, 10, 300, 200), 320, 240)).toBe("left")
      expect(cutOffEdge(quad(10, 10, 900, 200), 320, 240)).toBe("right")
    })

    it("a rotated page is judged by its extreme corner, not its sides", () => {
      const diamondInside: Quad = [{ x: 160, y: 20 }, { x: 300, y: 120 }, { x: 160, y: 220 }, { x: 20, y: 120 }]
      expect(cutOffEdge(diamondInside, 320, 240)).toBeNull()
      const diamondTouching: Quad = [{ x: 160, y: 20 }, { x: 319, y: 120 }, { x: 160, y: 220 }, { x: 20, y: 120 }]
      expect(cutOffEdge(diamondTouching, 320, 240)).toBe("right")
    })

    it("a collapsed (zero-area) quad inside the frame is not cut off", () => {
      expect(cutOffEdge(quad(100, 100, 100, 100), 320, 240)).toBeNull()
      expect(cutOffEdge(quad(100, 100, 100, 239), 320, 240)).toBe("bottom")
    })

    it("a quad with a NaN corner is not reported as cut off", () => {
      const q = quad(10, 10, 300, 200)
      q[2] = { x: Number.NaN, y: Number.NaN }
      expect(cutOffEdge(q, 320, 240)).toBeNull()
    })

    it("NaN frame size or margin never invents an edge", () => {
      expect(cutOffEdge(quad(10, 10, 300, 200), Number.NaN, Number.NaN)).toBeNull()
      expect(cutOffEdge(quad(10, 10, 300, 239), 320, 240, Number.NaN)).toBeNull()
    })

    it("does not mutate the quad", () => {
      const q = quad(10, 10, 300, 239)
      const before = JSON.stringify(q)
      cutOffEdge(q, 320, 240)
      expect(JSON.stringify(q)).toBe(before)
    })
  })

  describe("assessPage combinations", () => {
    const base = { lumaWidth: 20, lumaHeight: 20, frameWidth: 320, frameHeight: 240 }

    it("a sharp page fully inside the frame is clean", () => {
      expect(assessPage({ ...base, luma: checker(20, 20), quad: quad(10, 10, 300, 200) })).toEqual({ issue: null, edge: null })
    })

    it("blurry with no quad is still blurry", () => {
      expect(assessPage({ ...base, luma: flat(20, 20), quad: null })).toEqual({ issue: "blurry", edge: null })
    })

    it("an unmeasurable luma (NaN size) is blurry", () => {
      expect(assessPage({ ...base, lumaWidth: Number.NaN, luma: checker(20, 20), quad: quad(10, 10, 300, 200) })).toEqual({
        issue: "blurry",
        edge: null,
      })
    })

    it("each cut-off edge surfaces with its name", () => {
      const sharp = checker(20, 20)
      expect(assessPage({ ...base, luma: sharp, quad: quad(10, -3, 300, 200) })).toEqual({ issue: "cut_off", edge: "top" })
      expect(assessPage({ ...base, luma: sharp, quad: quad(-3, 10, 300, 200) })).toEqual({ issue: "cut_off", edge: "left" })
      expect(assessPage({ ...base, luma: sharp, quad: quad(10, 10, 330, 200) })).toEqual({ issue: "cut_off", edge: "right" })
    })
  })
})
