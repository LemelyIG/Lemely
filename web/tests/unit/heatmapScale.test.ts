// web/tests/unit/heatmapScale.test.ts
import { describe, expect, it } from "vitest"
import { heatmapFill } from "@/portals/teacher/papers/heatmapScale"

describe("heatmapFill", () => {
  it("buckets a mark into the five-step colour ramp", () => {
    expect(heatmapFill(4, 4).kind).toBe("full")
    expect(heatmapFill(3, 4).kind).toBe("high")
    expect(heatmapFill(2, 4).kind).toBe("mid")
    expect(heatmapFill(1, 4).kind).toBe("low")
    expect(heatmapFill(0, 4).kind).toBe("zero")
  })
  it("draws a blank as an outline with no fill", () => {
    expect(heatmapFill(null, 4)).toEqual({ kind: "blank", background: null })
  })
  it("treats a zero-mark question as full when awarded matches", () => {
    expect(heatmapFill(0, 0).kind).toBe("full")
  })
  it("uses tokens, never literal colours", () => {
    for (const a of [0, 1, 2, 3, 4]) expect(heatmapFill(a, 4).background).toMatch(/var\(--color-/)
  })
})
