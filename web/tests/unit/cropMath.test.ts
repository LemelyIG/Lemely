import { describe, expect, it } from "vitest"
import {
  clampCorner,
  CORNER_LABELS,
  cornersFromQuad,
  defaultCorners,
  fromPageCrop,
  moveCorner,
  NUDGE_PX,
  nextRotation,
  nudgeCorner,
  toPageCrop,
  type Corners,
} from "@/lib/scan/cropMath"

const c = defaultCorners(390, 624)

describe("cropMath", () => {
  it("default corners inset 6%", () => {
    expect(c[0]).toEqual([23.4, 37.44])
    expect(c[2]).toEqual([366.6, 586.56])
  })
  it("clamps and moves", () => {
    expect(clampCorner([-5, 700], 390, 624)).toEqual([0, 624])
    expect(moveCorner(c, 1, [500, -1], 390, 624)[1]).toEqual([390, 0])
  })
  it("arrow keys move 4px, other keys are ignored", () => {
    expect(nudgeCorner(c, 0, "ArrowRight", 390, 624)?.[0]).toEqual([27.4, 37.44])
    expect(nudgeCorner(c, 0, "ArrowUp", 390, 624)?.[0]).toEqual([23.4, 33.44])
    expect(nudgeCorner(c, 0, "Enter", 390, 624)).toBeNull()
  })
  it("rotation cycles", () => {
    expect([nextRotation(0), nextRotation(90), nextRotation(180), nextRotation(270)]).toEqual([90, 180, 270, 0])
  })
  it("round-trips through a PageCrop", () => {
    const crop = toPageCrop(3, c, 390, 624, 90)
    expect(crop).toEqual({ page: 3, corners: [[0.06, 0.06], [0.94, 0.06], [0.94, 0.94], [0.06, 0.94]], rotation: 90 })
    expect(fromPageCrop(crop, 390, 624)).toEqual(c)
  })
  it("scales a scanner quad into stage space", () => {
    const quad = [{ x: 0, y: 0 }, { x: 320, y: 0 }, { x: 320, y: 240 }, { x: 0, y: 240 }] as const
    expect(cornersFromQuad(quad as never, 320, 240, 160, 120)).toEqual([[0, 0], [160, 0], [160, 120], [0, 120]])
  })
})

describe("cropMath constants", () => {
  it("nudges 4px and names the four corners TL, TR, BR, BL", () => {
    expect(NUDGE_PX).toBe(4)
    expect(CORNER_LABELS).toEqual(["Top left corner", "Top right corner", "Bottom right corner", "Bottom left corner"])
  })
})

describe("clampCorner", () => {
  it("leaves in-bounds points alone and keeps the edges themselves", () => {
    expect(clampCorner([10, 20], 100, 200)).toEqual([10, 20])
    expect(clampCorner([0, 0], 100, 200)).toEqual([0, 0])
    expect(clampCorner([100, 200], 100, 200)).toEqual([100, 200])
  })
  it("clamps each axis independently", () => {
    expect(clampCorner([-1, 50], 100, 200)).toEqual([0, 50])
    expect(clampCorner([50, 201], 100, 200)).toEqual([50, 200])
    expect(clampCorner([101, -1], 100, 200)).toEqual([100, 0])
  })
  it("clamps infinities to the stage", () => {
    expect(clampCorner([Infinity, -Infinity], 100, 200)).toEqual([100, 0])
  })
  it("sends NaN to the stage origin, never through", () => {
    const [x, y] = clampCorner([Number.NaN, Number.NaN], 100, 200)
    expect(x).toBe(0)
    expect(y).toBe(0)
  })
  it("does not return negative zero", () => {
    const [x, y] = clampCorner([-0, -0], 100, 200)
    expect(Object.is(x, 0)).toBe(true)
    expect(Object.is(y, 0)).toBe(true)
  })
  it("a zero-size stage pins everything to the origin", () => {
    expect(clampCorner([50, 50], 0, 0)).toEqual([0, 0])
  })
  it("a negative or NaN stage size pins to the origin rather than inverting", () => {
    expect(clampCorner([50, 50], -10, -10)).toEqual([0, 0])
    expect(clampCorner([50, 50], Number.NaN, Number.NaN)).toEqual([0, 0])
  })
})

describe("moveCorner", () => {
  it("replaces only the chosen corner and leaves the input untouched", () => {
    const before = JSON.stringify(c)
    const next = moveCorner(c, 2, [200, 300], 390, 624)
    expect(next[2]).toEqual([200, 300])
    expect(next[0]).toEqual(c[0])
    expect(next[1]).toEqual(c[1])
    expect(next[3]).toEqual(c[3])
    expect(next).not.toBe(c)
    expect(JSON.stringify(c)).toBe(before)
  })
  it("an out-of-range or fractional index changes nothing", () => {
    for (const index of [-1, 4, 99, 1.5, Number.NaN]) {
      const next = moveCorner(c, index, [1, 1], 390, 624)
      expect(next).toEqual(c)
      expect(next).toHaveLength(4)
    }
  })
  it("lets corners cross, so a zero-area or bow-tie crop stays representable", () => {
    const collapsed = moveCorner(moveCorner(c, 1, [100, 100], 390, 624), 0, [100, 100], 390, 624)
    expect(collapsed[0]).toEqual(collapsed[1])
    const crossed = moveCorner(c, 0, [390, 624], 390, 624)
    expect(crossed[0]).toEqual([390, 624])
  })
})

describe("nudgeCorner", () => {
  it("all four arrows move 4px in the right direction", () => {
    expect(nudgeCorner(c, 0, "ArrowLeft", 390, 624)?.[0]).toEqual([19.4, 37.44])
    expect(nudgeCorner(c, 0, "ArrowDown", 390, 624)?.[0]).toEqual([23.4, 41.44])
  })
  it("never lets a nudge leave the stage", () => {
    const corners: Corners = [[1, 2], [389, 2], [389, 623], [1, 623]]
    expect(nudgeCorner(corners, 0, "ArrowLeft", 390, 624)?.[0]).toEqual([0, 2])
    expect(nudgeCorner(corners, 0, "ArrowUp", 390, 624)?.[0]).toEqual([1, 0])
    expect(nudgeCorner(corners, 2, "ArrowRight", 390, 624)?.[2]).toEqual([390, 623])
    expect(nudgeCorner(corners, 2, "ArrowDown", 390, 624)?.[2]).toEqual([389, 624])
  })
  it("a nudge at the edge is a no-op that still returns corners", () => {
    const corners: Corners = [[0, 0], [390, 0], [390, 624], [0, 624]]
    expect(nudgeCorner(corners, 0, "ArrowLeft", 390, 624)).toEqual(corners)
  })
  it("rounds away float drift over repeated nudges", () => {
    let corners: Corners | null = [[0.1, 0.2], [100, 0.2], [100, 100], [0.1, 100]]
    for (let i = 0; i < 5; i++) corners = nudgeCorner(corners!, 0, "ArrowRight", 390, 624)
    expect(corners?.[0][0]).toBe(20.1)
  })
  it("ignores every key that is not an arrow, including prototype names", () => {
    for (const key of ["Enter", "Tab", " ", "arrowup", "ArrowUpLeft", "", "constructor", "toString", "__proto__", "hasOwnProperty"]) {
      expect(nudgeCorner(c, 0, key, 390, 624)).toBeNull()
    }
  })
  it("a bad corner index is ignored like an unknown key", () => {
    for (const index of [-1, 4, 1.5, Number.NaN]) {
      expect(nudgeCorner(c, index, "ArrowLeft", 390, 624)).toBeNull()
    }
  })
  it("a NaN corner recovers to the stage instead of staying NaN", () => {
    const corners = [[Number.NaN, 10], c[1], c[2], c[3]] as unknown as Corners
    const moved = nudgeCorner(corners, 0, "ArrowRight", 390, 624)?.[0]
    expect(moved?.every(Number.isFinite)).toBe(true)
  })
  it("does not mutate the input", () => {
    const before = JSON.stringify(c)
    nudgeCorner(c, 1, "ArrowDown", 390, 624)
    expect(JSON.stringify(c)).toBe(before)
  })
})

describe("nextRotation", () => {
  it("four turns come back to where they started", () => {
    let r: 0 | 90 | 180 | 270 = 90
    for (let i = 0; i < 4; i++) r = nextRotation(r)
    expect(r).toBe(90)
  })
  it("an invalid rotation resets to 0 rather than propagating", () => {
    expect(nextRotation(45 as never)).toBe(0)
    expect(nextRotation(360 as never)).toBe(0)
    expect(nextRotation(-90 as never)).toBe(0)
    expect(nextRotation(Number.NaN as never)).toBe(0)
    expect(nextRotation(undefined as never)).toBe(0)
  })
})

describe("defaultCorners", () => {
  it("is TL, TR, BR, BL", () => {
    const [tl, tr, br, bl] = defaultCorners(100, 200, 0.1)
    expect(tl).toEqual([10, 20])
    expect(tr).toEqual([90, 20])
    expect(br).toEqual([90, 180])
    expect(bl).toEqual([10, 180])
  })
  it("inset 0 is the whole stage", () => {
    expect(defaultCorners(100, 200, 0)).toEqual([[0, 0], [100, 0], [100, 200], [0, 200]])
  })
  it("inset 0.5 collapses to the centre, anything bigger is held there", () => {
    const centre = [[50, 100], [50, 100], [50, 100], [50, 100]]
    expect(defaultCorners(100, 200, 0.5)).toEqual(centre)
    expect(defaultCorners(100, 200, 0.9)).toEqual(centre)
  })
  it("a negative inset is held at the stage edge", () => {
    expect(defaultCorners(100, 200, -0.5)).toEqual([[0, 0], [100, 0], [100, 200], [0, 200]])
  })
  it("a NaN inset falls back to 6%", () => {
    expect(defaultCorners(390, 624, Number.NaN)).toEqual(c)
  })
  it("a zero-size stage gives zero-area corners, not NaN", () => {
    expect(defaultCorners(0, 0)).toEqual([[0, 0], [0, 0], [0, 0], [0, 0]])
  })
  it("a negative or NaN stage gives zero-area corners, not mirrored ones", () => {
    expect(defaultCorners(-100, Number.NaN)).toEqual([[0, 0], [0, 0], [0, 0], [0, 0]])
  })
})

describe("cornersFromQuad", () => {
  const sq = (x0: number, y0: number, x1: number, y1: number) =>
    [{ x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: y1 }, { x: x0, y: y1 }] as never

  it("scales each axis by its own ratio", () => {
    expect(cornersFromQuad(sq(32, 24, 288, 216), 320, 240, 390, 624)).toEqual([
      [39, 62.4], [351, 62.4], [351, 561.6], [39, 561.6],
    ])
  })
  it("keeps a rotated quad's corner order", () => {
    const diamond = [{ x: 160, y: 0 }, { x: 320, y: 120 }, { x: 160, y: 240 }, { x: 0, y: 120 }] as never
    expect(cornersFromQuad(diamond, 320, 240, 160, 120)).toEqual([[80, 0], [160, 60], [80, 120], [0, 60]])
  })
  it("clamps corners that lie outside the source frame into the stage", () => {
    expect(cornersFromQuad(sq(-20, -10, 340, 250), 320, 240, 160, 120)).toEqual([[0, 0], [160, 0], [160, 120], [0, 120]])
  })
  it("rounds to 2 places", () => {
    const [tl] = cornersFromQuad(sq(1, 1, 2, 2), 3, 3, 10, 10)
    expect(tl).toEqual([3.33, 3.33])
  })
  it("a zero or NaN source size falls back to the default corners", () => {
    const fallback = defaultCorners(160, 120)
    expect(cornersFromQuad(sq(0, 0, 10, 10), 0, 240, 160, 120)).toEqual(fallback)
    expect(cornersFromQuad(sq(0, 0, 10, 10), 320, 0, 160, 120)).toEqual(fallback)
    expect(cornersFromQuad(sq(0, 0, 10, 10), Number.NaN, 240, 160, 120)).toEqual(fallback)
    expect(cornersFromQuad(sq(0, 0, 10, 10), -320, 240, 160, 120)).toEqual(fallback)
  })
  it("a quad with a NaN point falls back to the default corners", () => {
    const q = [{ x: Number.NaN, y: 0 }, { x: 320, y: 0 }, { x: 320, y: 240 }, { x: 0, y: 240 }] as never
    expect(cornersFromQuad(q, 320, 240, 160, 120)).toEqual(defaultCorners(160, 120))
  })
  it("a collapsed quad stays collapsed", () => {
    const q = sq(100, 100, 100, 100)
    const corners = cornersFromQuad(q, 320, 240, 160, 120)
    expect(corners[0]).toEqual(corners[2])
    expect(corners[1]).toEqual(corners[3])
  })
})

describe("toPageCrop and fromPageCrop", () => {
  it("rounds fractions to 4 places", () => {
    const corners: Corners = [[1, 1], [2, 1], [2, 2], [1, 2]]
    const crop = toPageCrop(1, corners, 3, 3, 0)
    expect(crop.corners[0]).toEqual([0.3333, 0.3333])
    expect(crop.corners[1]).toEqual([0.6667, 0.3333])
  })
  it("keeps page and rotation as given", () => {
    expect(toPageCrop(7, c, 390, 624, 270)).toMatchObject({ page: 7, rotation: 270 })
  })
  it("full-stage corners are exactly 0 and 1", () => {
    const full: Corners = [[0, 0], [390, 0], [390, 624], [0, 624]]
    expect(toPageCrop(1, full, 390, 624, 0).corners).toEqual([[0, 0], [1, 0], [1, 1], [0, 1]])
  })
  it("clamps out-of-bounds corners into 0..1 and sends NaN to 0", () => {
    const wild = [[-10, 700], [500, -1], [Number.NaN, 624], [0, Infinity]] as unknown as Corners
    const { corners } = toPageCrop(1, wild, 390, 624, 0)
    expect(corners).toEqual([[0, 1], [1, 0], [0, 1], [0, 1]])
    for (const [x, y] of corners) {
      expect(Object.is(x, -0)).toBe(false)
      expect(Object.is(y, -0)).toBe(false)
    }
  })
  it("a zero-area crop converts without NaN and survives the round trip", () => {
    const flat: Corners = [[100, 100], [100, 100], [100, 100], [100, 100]]
    const crop = toPageCrop(2, flat, 390, 624, 0)
    expect(crop.corners.flat().every(Number.isFinite)).toBe(true)
    expect(fromPageCrop(crop, 390, 624).flat().every(Number.isFinite)).toBe(true)
  })
  it("refuses a stage that has no size, so NaN never reaches the server", () => {
    expect(() => toPageCrop(1, c, 0, 624, 0)).toThrow(RangeError)
    expect(() => toPageCrop(1, c, 390, 0, 0)).toThrow(RangeError)
    expect(() => toPageCrop(1, c, -1, 624, 0)).toThrow(RangeError)
    expect(() => toPageCrop(1, c, Number.NaN, 624, 0)).toThrow(RangeError)
    expect(() => toPageCrop(1, c, 390, Infinity, 0)).toThrow(RangeError)
  })
  it("fromPageCrop on other stage sizes scales proportionally", () => {
    const crop = toPageCrop(1, c, 390, 624, 0)
    expect(fromPageCrop(crop, 195, 312)).toEqual(defaultCorners(195, 312))
  })
  it("fromPageCrop clamps fractions that fall outside 0..1", () => {
    const crop = { page: 1, corners: [[-0.5, 2], [1.5, -1], [1, 1], [0, 0]] as [number, number][], rotation: 0 as const }
    expect(fromPageCrop(crop, 100, 200)).toEqual([[0, 200], [100, 0], [100, 200], [0, 0]])
  })
  it("fromPageCrop with a malformed corner list falls back to the default corners", () => {
    const three = { page: 1, corners: [[0, 0], [1, 0], [1, 1]] as [number, number][], rotation: 0 as const }
    expect(fromPageCrop(three, 390, 624)).toEqual(c)
    const empty = { page: 1, corners: [] as [number, number][], rotation: 0 as const }
    expect(fromPageCrop(empty, 390, 624)).toEqual(c)
    const nan = { page: 1, corners: [[Number.NaN, 0], [1, 0], [1, 1], [0, 1]] as [number, number][], rotation: 0 as const }
    expect(fromPageCrop(nan, 390, 624)).toEqual(c)
  })
  it("fromPageCrop on a zero-size stage returns finite corners", () => {
    const crop = toPageCrop(1, c, 390, 624, 0)
    expect(fromPageCrop(crop, 0, 0).flat().every(Number.isFinite)).toBe(true)
  })
})
