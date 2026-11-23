import { describe, expect, it } from "vitest"
import {
  clampHop,
  countValue,
  freeZone,
  hasRevealed,
  heartbeatSeconds,
  holdHint,
  holdProgress,
  hopKeyframes,
  hopPlan,
  markRevealed,
  restPoint,
  scrambleIntervalMs,
  shouldReveal,
  shouldScramble,
  shouldShake,
  suspenseOpacity,
  timingsFor,
  REVEALED_KEY,
  TIMINGS,
  type RevealStore,
} from "@/portals/student/screens/result/revealChoreography"

function memoryStore(): RevealStore & { data: Map<string, string> } {
  const data = new Map<string, string>()
  return {
    data,
    getItem: (k) => data.get(k) ?? null,
    setItem: (k, v) => void data.set(k, v),
  }
}

describe("hold", () => {
  it("fills over 900ms and clamps", () => {
    expect(holdProgress(0)).toBe(0)
    expect(holdProgress(450)).toBeCloseTo(0.5)
    expect(holdProgress(2000)).toBe(1)
  })

  it("matches the mock's hint thresholds", () => {
    expect([0, 0.03, 0.61, 0.86].map(holdHint)).toEqual(["Hold to reveal", "Keep holding", "Almost…", "Here it comes"])
  })

  it("speeds the heartbeat and the scramble as tension rises", () => {
    expect(heartbeatSeconds(0)).toBe("1.40s")
    expect(heartbeatSeconds(1)).toBe("0.45s")
    expect(scrambleIntervalMs(0)).toBe(150)
    expect(scrambleIntervalMs(1)).toBe(40)
    expect(suspenseOpacity(0)).toEqual({ digits: 0.35, grade: 0.5 })
    expect(suspenseOpacity(1)).toEqual({ digits: 1, grade: 1 })
  })

  it("shakes past 60% unless motion is reduced", () => {
    expect(shouldShake(0.6, false)).toBe(false)
    expect(shouldShake(0.61, false)).toBe(true)
    expect(shouldShake(0.9, true)).toBe(false)
  })

  it("scrambles the digits only once held, and never under reduced motion", () => {
    expect(shouldScramble(0.02, false)).toBe(false)
    expect(shouldScramble(0.03, false)).toBe(true)
    expect(shouldScramble(0.9, true)).toBe(false)
  })

  it("counts up with an ease-out cubic", () => {
    expect(countValue(61, 0)).toBe(0)
    expect(countValue(61, 0.5)).toBe(53)
    expect(countValue(61, 1)).toBe(61)
  })
})

describe("timings", () => {
  it("keeps the mock's durations when motion is allowed", () => {
    expect(TIMINGS).toEqual({ firstHopDelay: 900, fadeOut: 320, overlayOut: 420 })
    expect(timingsFor(false)).toEqual({ count: 1100, firstHopDelay: 900, fadeOut: 320, overlayOut: 420 })
  })

  it("collapses every wait to nothing under reduced motion", () => {
    expect(timingsFor(true)).toEqual({ count: 1, firstHopDelay: 0, fadeOut: 0, overlayOut: 0 })
  })
})

describe("flight", () => {
  const zone = freeZone({ stackBottom: 400, viewportHeight: 844, safeBottom: 0 })

  it("keeps Binny below the result stack and above the bottom edge", () => {
    expect(zone).toEqual({ top: 444, bottom: 704 })
    expect(restPoint(zone, 270)).toEqual({ x: 135, y: 684 })
  })

  it("plans the mock's hops per tier", () => {
    const rest = restPoint(zone, 270)
    expect(hopPlan("a", rest, 270).map((h) => [h.x, h.y, h.duration, h.height])).toEqual([
      [14, 684, 640, 170],
      [256, 654, 640, 170],
      [20, 684, 640, 170],
      [250, 624, 640, 170],
      [135, 684, 640, 170],
      [135, 684, 600, 90],
    ])
    expect(hopPlan("b", rest, 270).map((h) => [h.x, h.duration, h.height, h.pauseAfter])).toEqual([
      [70, 720, 100, 120],
      [200, 720, 100, 120],
      [135, 600, 90, 0],
    ])
    expect(hopPlan("d", rest, 270).map((h) => [h.x, h.duration, h.height])).toEqual([
      [135, 1000, 70],
      [135, 600, 90],
    ])
  })

  it("scales the hop columns to the stage width", () => {
    const rest = { x: 160, y: 684 }
    expect(hopPlan("b", rest, 320).map((h) => h.x)).toEqual([83, 237, 160])
  })

  it("never lets a hop land above the zone top", () => {
    // A short viewport: the rest point sits 30px under the top, and tier a lifts 60px above it.
    const tight = { top: 444, bottom: 480 }
    const rest = restPoint(tight, 270)
    expect(rest.y).toBe(474)
    const unclamped = hopPlan("a", { x: 135, y: 460 }, 270)
    expect(Math.min(...unclamped.map((h) => h.y))).toBe(400)
    const clamped = hopPlan("a", { x: 135, y: 460 }, 270, tight)
    expect(Math.min(...clamped.map((h) => h.y))).toBe(444)
    expect(Math.max(...clamped.map((h) => h.y))).toBeLessThanOrEqual(480)
  })

  it("never peaks above the zone top", () => {
    expect(clampHop(170, { x: 0, y: 500 }, { x: 0, y: 480 }, 444)).toBe(36)
    expect(clampHop(170, { x: 0, y: 900 }, { x: 0, y: 700 }, 444)).toBe(170)
    expect(clampHop(170, { x: 0, y: 400 }, { x: 0, y: 450 }, 444)).toBe(0)
  })

  it("squashes and stretches with the mock's offsets", () => {
    const frames = hopKeyframes({ x: 0, y: 700 }, { x: 180, y: 700 }, 100)
    expect(frames.map((f) => f.offset)).toEqual([0, 0.12, 0.5, 0.9, 1])
    expect(frames[2].transform).toBe("translate(90px, 600px) scale(.94, 1.1) rotate(10deg)")
    expect(frames[4].transform).toBe("translate(180px, 700px) scale(1)")
  })
})

describe("when the reveal plays", () => {
  it("plays straight off marking or on the first open", () => {
    expect(shouldReveal({ justMarked: true, seen: true })).toBe(true)
    expect(shouldReveal({ justMarked: false, seen: false })).toBe(true)
    expect(shouldReveal({ justMarked: false, seen: true })).toBe(false)
  })

  it("remembers revealed attempts, capped and fault tolerant", () => {
    const store = memoryStore()
    expect(hasRevealed("a1", store)).toBe(false)
    markRevealed("a1", store)
    expect(hasRevealed("a1", store)).toBe(true)
    for (let i = 0; i < 60; i += 1) markRevealed(`x${i}`, store)
    expect(JSON.parse(store.data.get(REVEALED_KEY) ?? "[]")).toHaveLength(50)
    store.data.set(REVEALED_KEY, "{not json")
    expect(hasRevealed("a1", store)).toBe(false)
    const throwing: RevealStore = {
      getItem: () => {
        throw new Error("blocked")
      },
      setItem: () => {
        throw new Error("blocked")
      },
    }
    expect(hasRevealed("a1", throwing)).toBe(true)
    expect(() => markRevealed("a1", throwing)).not.toThrow()
  })

  it("treats a missing store as already revealed, so it never loops", () => {
    expect(hasRevealed("a1", null)).toBe(true)
    expect(() => markRevealed("a1", null)).not.toThrow()
  })

  it("keeps the key in the app's lemely. namespace", () => {
    expect(REVEALED_KEY).toMatch(/^lemely\./)
  })
})
