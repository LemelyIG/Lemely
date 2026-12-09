import { describe, expect, it } from "vitest"
import {
  DOUBLE_TAP_SCALE,
  FIT,
  MAX_SCALE,
  MIN_SCALE,
  ZOOM_STEP,
  clampScale,
  clampView,
  panBy,
  pinchTo,
  stepZoom,
  toggleZoom,
  wheelFactor,
  zoomAt,
  zoomPercent,
  type Point,
  type View,
} from "@/lib/pageZoom"

const viewport = { width: 400, height: 600 }
const page = { width: 400, height: 560 }

/** The page point (in unscaled page pixels from the page centre) drawn under a screen point. */
const pageUnder = (view: View, at: Point): Point => ({
  x: (at.x - view.x) / view.scale,
  y: (at.y - view.y) / view.scale,
})

describe("clampScale", () => {
  it("holds the scale between fit and the maximum, and treats junk as fit", () => {
    expect(clampScale(0.2)).toBe(MIN_SCALE)
    expect(clampScale(99)).toBe(MAX_SCALE)
    expect(clampScale(2)).toBe(2)
    expect(clampScale(Number.NaN)).toBe(MIN_SCALE)
    expect(clampScale(Number.POSITIVE_INFINITY)).toBe(MIN_SCALE)
  })
})

describe("clampView", () => {
  it("keeps a page that fits the viewport centred, whatever pan is asked for", () => {
    expect(clampView({ scale: 1, x: 80, y: -40 }, viewport, page)).toEqual({ scale: 1, x: 0, y: 0 })
  })

  it("lets a zoomed page move only until its edge meets the viewport's edge", () => {
    const view = clampView({ scale: 2, x: 5000, y: -5000 }, viewport, page)
    // 400 * 2 = 800 wide in a 400 viewport: 200 either way. 560 * 2 = 1120 tall in 600: 260.
    expect(view).toEqual({ scale: 2, x: 200, y: -260 })
  })

  it("centres an axis the zoomed page still does not fill", () => {
    const wide = { width: 400, height: 200 }
    expect(clampView({ scale: 1.5, x: 0, y: 90 }, viewport, wide).y).toBe(0)
  })

  it("never returns NaN for a non-finite pan", () => {
    const view = clampView({ scale: 2, x: Number.NaN, y: Number.POSITIVE_INFINITY }, viewport, page)
    expect(Number.isFinite(view.x)).toBe(true)
    expect(Number.isFinite(view.y)).toBe(true)
  })
})

describe("zoomAt", () => {
  it("keeps the page point under the anchor where it is", () => {
    const anchor = { x: 60, y: -90 }
    const start: View = { scale: 1.5, x: -20, y: 30 }
    const before = pageUnder(start, anchor)
    const next = zoomAt(start, 3, anchor, viewport, page)
    expect(next.scale).toBe(3)
    const after = pageUnder(next, anchor)
    expect(after.x).toBeCloseTo(before.x, 6)
    expect(after.y).toBeCloseTo(before.y, 6)
  })

  it("is clamped: it never zooms past the maximum and never off the page", () => {
    const next = zoomAt(FIT, 100, { x: 190, y: 290 }, viewport, page)
    expect(next.scale).toBe(MAX_SCALE)
    expect(Math.abs(next.x)).toBeLessThanOrEqual((page.width * MAX_SCALE - viewport.width) / 2)
    expect(Math.abs(next.y)).toBeLessThanOrEqual((page.height * MAX_SCALE - viewport.height) / 2)
  })
})

describe("stepZoom", () => {
  it("steps in by the zoom step, and out again to exactly fit", () => {
    const zoomed = stepZoom(FIT, 1, { x: 0, y: 0 }, viewport, page)
    expect(zoomed.scale).toBeCloseTo(ZOOM_STEP, 9)
    expect(stepZoom(zoomed, -1, { x: 0, y: 0 }, viewport, page)).toEqual(FIT)
  })

  it("stops at the maximum", () => {
    let view: View = FIT
    for (let i = 0; i < 20; i += 1) view = stepZoom(view, 1, { x: 0, y: 0 }, viewport, page)
    expect(view.scale).toBe(MAX_SCALE)
  })

  it("zooming out below fit stays on fit", () => {
    expect(stepZoom(FIT, -1, { x: 10, y: 10 }, viewport, page)).toEqual(FIT)
  })
})

describe("panBy", () => {
  it("moves a zoomed page and stops at its edge", () => {
    const zoomed: View = { scale: 2, x: 0, y: 0 }
    expect(panBy(zoomed, 50, -20, viewport, page)).toEqual({ scale: 2, x: 50, y: -20 })
    expect(panBy(zoomed, 9999, 0, viewport, page).x).toBe(200)
  })

  it("does nothing to a page at fit", () => {
    expect(panBy(FIT, 50, 50, viewport, page)).toEqual(FIT)
  })
})

describe("toggleZoom", () => {
  it("zooms in on the tapped point from fit, and back out to fit from zoomed", () => {
    const anchor = { x: 80, y: 120 }
    const zoomed = toggleZoom(FIT, anchor, viewport, page)
    expect(zoomed.scale).toBe(DOUBLE_TAP_SCALE)
    expect(pageUnder(zoomed, anchor).x).toBeCloseTo(anchor.x, 6)
    expect(toggleZoom(zoomed, anchor, viewport, page)).toEqual(FIT)
  })
})

describe("pinchTo", () => {
  const start: View = { scale: 1, x: 0, y: 0 }

  it("scales by how far the fingers spread", () => {
    const mid = { x: 0, y: 0 }
    expect(pinchTo(start, mid, 100, mid, 250, viewport, page).scale).toBeCloseTo(2.5, 9)
    expect(pinchTo(start, mid, 100, mid, 40, viewport, page).scale).toBe(MIN_SCALE)
  })

  it("keeps the page point under the fingers' midpoint under the midpoint as it moves", () => {
    const startMid = { x: 40, y: 50 }
    const mid = { x: 70, y: 20 }
    const base: View = { scale: 2, x: 30, y: -60 }
    const before = pageUnder(base, startMid)
    const next = pinchTo(base, startMid, 120, mid, 180, viewport, page)
    const after = pageUnder(next, mid)
    expect(next.scale).toBeCloseTo(3, 9)
    expect(after.x).toBeCloseTo(before.x, 6)
    expect(after.y).toBeCloseTo(before.y, 6)
  })

  it("ignores a degenerate gesture instead of dividing by zero", () => {
    const mid = { x: 0, y: 0 }
    expect(pinchTo(start, mid, 0, mid, 80, viewport, page)).toEqual(start)
    expect(pinchTo(start, mid, 80, mid, Number.NaN, viewport, page)).toEqual(start)
  })
})

describe("wheelFactor", () => {
  it("zooms in on a wheel up and out on a wheel down, and is symmetric", () => {
    expect(wheelFactor(-100, 0, false)).toBeGreaterThan(1)
    expect(wheelFactor(100, 0, false)).toBeLessThan(1)
    expect(wheelFactor(-100, 0, false) * wheelFactor(100, 0, false)).toBeCloseTo(1, 9)
  })

  it("treats a trackpad pinch (ctrl) as the steeper curve", () => {
    expect(wheelFactor(-10, 0, true)).toBeGreaterThan(wheelFactor(-10, 0, false))
  })

  it("reads lines and pages as bigger steps than pixels, and caps one event", () => {
    expect(wheelFactor(-3, 1, false)).toBeGreaterThan(wheelFactor(-3, 0, false))
    expect(wheelFactor(-1, 2, false)).toBeGreaterThan(wheelFactor(-1, 1, false))
    expect(wheelFactor(-100000, 0, false)).toBe(wheelFactor(-240, 0, false))
  })
})

describe("zoomPercent", () => {
  it("reads fit as 100% and rounds", () => {
    expect(zoomPercent(1)).toBe(100)
    expect(zoomPercent(1.5)).toBe(150)
    expect(zoomPercent(2.504)).toBe(250)
    expect(zoomPercent(40)).toBe(MAX_SCALE * 100)
  })
})
