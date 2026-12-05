import { describe, expect, it } from "vitest"
import type { CapturedPage } from "@/lib/scan/captureModel"
import type { Quad } from "@/lib/scanner"
import {
  containedRect,
  cornersToStage,
  imageBox,
  initialFractions,
  moveFraction,
  nudgeFraction,
} from "@/lib/scan/cropStage"

const FULL: [number, number][] = [[0, 0], [1, 0], [1, 1], [0, 1]]
const page = (over: Partial<CapturedPage>): CapturedPage => ({
  id: "a", url: "u", originalUrl: "o", sourceWidth: 4000, sourceHeight: 3000, quad: null, issue: null, edge: null, crop: null, ...over,
})

describe("containedRect", () => {
  it("letterboxes a landscape photo in a tall stage", () => {
    expect(containedRect(4000, 3000, 390, 600, 0)).toEqual({ x: 0, y: 153.75, w: 390, h: 292.5 })
  })
  it("swaps the photo's sides at 90 and 270 degrees", () => {
    expect(containedRect(4000, 3000, 390, 600, 90)).toEqual({ x: 0, y: 40, w: 390, h: 520 })
    expect(containedRect(4000, 3000, 390, 600, 270)).toEqual(containedRect(4000, 3000, 390, 600, 90))
  })
  it("is empty rather than NaN for a photo or stage with no size", () => {
    expect(containedRect(0, 3000, 390, 600, 0)).toEqual({ x: 0, y: 0, w: 0, h: 0 })
    expect(containedRect(4000, 3000, 0, 0, 0)).toEqual({ x: 0, y: 0, w: 0, h: 0 })
  })
})

describe("imageBox", () => {
  it("is the rect itself unrotated and with swapped sides, same centre, when turned", () => {
    const rect = { x: 0, y: 0, w: 390, h: 520 }
    expect(imageBox(rect, 0)).toEqual(rect)
    expect(imageBox(rect, 90)).toEqual({ x: -65, y: 65, w: 520, h: 390 })
  })
})

describe("cornersToStage", () => {
  const rect = { x: 10, y: 20, w: 200, h: 100 }
  it("maps the photo's corners to the rect's corners", () => {
    expect(cornersToStage(FULL, 0, rect)).toEqual([[10, 20], [210, 20], [210, 120], [10, 120]])
  })
  it("turns the corners with the photo, so the top-left corner follows the photo's corner", () => {
    // 90 clockwise: the photo's top-left ends at the top-right of the turned rect.
    expect(cornersToStage(FULL, 90, rect)[0]).toEqual([210, 20])
    expect(cornersToStage(FULL, 180, rect)[0]).toEqual([210, 120])
    expect(cornersToStage(FULL, 270, rect)[0]).toEqual([10, 120])
  })
})

describe("moveFraction", () => {
  const rect = { x: 10, y: 20, w: 200, h: 100 }
  it("reads a stage point as a fraction of the photo", () => {
    expect(moveFraction(FULL, 2, [110, 70], 0, rect)[2]).toEqual([0.5, 0.5])
  })
  it("clamps a point outside the photo to its edge", () => {
    expect(moveFraction(FULL, 0, [-50, 900], 0, rect)[0]).toEqual([0, 1])
  })
  it("un-turns the point when the photo is rotated", () => {
    // At 90 the photo's top-left sits at the stage's top-right.
    expect(moveFraction(FULL, 0, [210, 20], 90, rect)[0]).toEqual([0, 0])
    expect(moveFraction(FULL, 0, [210, 120], 90, rect)[0]).toEqual([1, 0])
  })
  it("leaves the other corners and the input alone", () => {
    const out = moveFraction(FULL, 0, [110, 70], 0, rect)
    expect(out.slice(1)).toEqual(FULL.slice(1))
    expect(FULL[0]).toEqual([0, 0])
  })
})

describe("nudgeFraction", () => {
  const rect = { x: 0, y: 0, w: 400, h: 200 }
  it("moves a corner 4 stage pixels", () => {
    expect(nudgeFraction(FULL, 0, "ArrowRight", 0, rect)![0]).toEqual([0.01, 0])
    expect(nudgeFraction(FULL, 2, "ArrowUp", 0, rect)![2]).toEqual([1, 0.98])
  })
  it("moves along the screen arrow even when the photo is turned", () => {
    // At 90 the photo's top-left sits at the stage's top-right: ArrowLeft goes inwards.
    const out = nudgeFraction(FULL, 0, "ArrowLeft", 90, { x: 0, y: 0, w: 200, h: 400 })![0]
    expect(out[0]).toEqual(0)
    expect(out[1]).toBeCloseTo(0.02, 4)
  })
  it("ignores other keys", () => {
    expect(nudgeFraction(FULL, 0, "Enter", 0, rect)).toBeNull()
  })
  it("stops at the photo's edge", () => {
    expect(nudgeFraction(FULL, 0, "ArrowLeft", 0, rect)![0]).toEqual([0, 0])
  })
})

describe("initialFractions", () => {
  it("prefers a saved crop", () => {
    const crop = { page: 1, corners: [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]] as [number, number][], rotation: 90 as const }
    expect(initialFractions(page({ crop }))).toEqual(crop.corners)
  })
  it("uses the detected quad as fractions of the source photo", () => {
    const quad: Quad = [{ x: 400, y: 300 }, { x: 3600, y: 300 }, { x: 3600, y: 2700 }, { x: 400, y: 2700 }]
    expect(initialFractions(page({ quad }))).toEqual([[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]])
  })
  it("falls back to a 6% inset when there is neither", () => {
    expect(initialFractions(page({}))[0]).toEqual([0.06, 0.06])
    expect(initialFractions(page({}))[2]).toEqual([0.94, 0.94])
  })
})
