import { describe, expect, it } from "vitest"
import { exactPercent, percentOf } from "@/lib/percent"

/* The whole-number percent matches lemely.core.rounding: raw marks to 2 dp first (the stored precision), then half up. */
describe("percentOf", () => {
  it.each([
    [23, 40, 58],
    [57, 200, 29],
    [29, 200, 15],
    [13, 40, 33],
  ])("%i of %i is %i", (awarded, maximum, expected) => {
    expect(percentOf(awarded, maximum)).toBe(expected)
  })

  it("is 0 with no marks available", () => {
    expect(percentOf(0, 0)).toBe(0)
    expect(exactPercent(5, 0)).toBe(0)
  })

  it("keeps two decimals for grading and sorting", () => {
    expect(exactPercent(13, 40)).toBe(32.5)
    expect(exactPercent(23, 40)).toBe(57.5)
  })
})
