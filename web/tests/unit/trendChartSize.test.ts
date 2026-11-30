// web/tests/unit/trendChartSize.test.ts
//
// The size decision behind the TrendCard line chart (frame S4). The chart is drawn at the width its column is
// measured at, so the decision is a pure function of that number. Vitest here is node-only (no jsdom, no
// ResizeObserver), so the measuring path cannot be mounted; the choice it feeds is pinned here instead.
import { describe, expect, it } from "vitest"
import {
  TREND_FALLBACK_WIDTH,
  TREND_MIN_WIDTH,
  TREND_TALL_FROM,
  trendChartSize,
} from "@/portals/teacher/papers/studentDetailViewModel"

const PHONE_HEIGHT = 130
const TALL_HEIGHT = 170

describe("trendChartSize", () => {
  it("draws at the measured width, so the viewBox is the drawn width and labels keep their set size", () => {
    expect(trendChartSize(307).width).toBe(307) // 390 phone
    expect(trendChartSize(601).width).toBe(601) // 1280 desktop column
    expect(trendChartSize(921).width).toBe(921) // 1600 desktop column
  })

  it("rounds a fractional measurement to whole pixels", () => {
    expect(trendChartSize(601.4)).toEqual({ width: 601, height: TALL_HEIGHT })
  })

  it("uses the short frame on a phone column and the tall frame from tablet and desktop columns", () => {
    expect(trendChartSize(307).height).toBe(PHONE_HEIGHT) // 390 phone
    expect(trendChartSize(347).height).toBe(PHONE_HEIGHT) // widest phone portrait (430)
    expect(trendChartSize(751).height).toBe(TALL_HEIGHT) // 834 tablet
    expect(trendChartSize(601).height).toBe(TALL_HEIGHT) // 1280 desktop
  })

  it("keeps the 1280 desktop height when the column is a few pixels narrower or wider", () => {
    // The column measures 601 at the 1280 reference. A scrollbar, a sidebar tweak or a border moves it by a pixel
    // or two; none of that may swap the tall chart for the phone one.
    for (let w = 591; w <= 611; w += 1) expect(trendChartSize(w).height).toBe(TALL_HEIGHT)
  })

  it("keeps the phone height across the phone range", () => {
    for (let w = 280; w <= 360; w += 1) expect(trendChartSize(w).height).toBe(PHONE_HEIGHT)
  })

  it("switches height at one named width, far from both the phone and the desktop column", () => {
    expect(trendChartSize(TREND_TALL_FROM - 1).height).toBe(PHONE_HEIGHT)
    expect(trendChartSize(TREND_TALL_FROM).height).toBe(TALL_HEIGHT)
    expect(TREND_TALL_FROM).toBeGreaterThan(360 + 60)
    expect(TREND_TALL_FROM).toBeLessThan(601 - 60)
  })

  it("never draws narrower than the minimum, where the axis labels would collide", () => {
    expect(trendChartSize(120).width).toBe(TREND_MIN_WIDTH)
    expect(trendChartSize(0).width).toBe(TREND_MIN_WIDTH)
  })

  it("falls back to the phone frame before anything is measured, or for a bad measurement", () => {
    const fallback = { width: TREND_FALLBACK_WIDTH, height: PHONE_HEIGHT }
    expect(trendChartSize(null)).toEqual(fallback)
    expect(trendChartSize(Number.NaN)).toEqual(fallback)
    expect(trendChartSize(Number.POSITIVE_INFINITY)).toEqual(fallback)
  })
})
