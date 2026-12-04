import { describe, expect, it } from "vitest"
import {
  clampHop,
  countValue,
  flightUsable,
  freeZone,
  hasRevealed,
  heartbeatSeconds,
  holdHint,
  holdProgress,
  hopKeyframes,
  hopPlan,
  markRevealed,
  restPoint,
  scrambleDigits,
  scrambleIntervalMs,
  canRememberReveal,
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

  it("switches hints only strictly past each threshold", () => {
    expect(holdHint(0.02)).toBe("Hold to reveal")
    expect(holdHint(0.6)).toBe("Keep holding")
    expect(holdHint(0.85)).toBe("Almost…")
    expect(holdHint(0.851)).toBe("Here it comes")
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

describe("score frames never leave 0..max", () => {
  it("hold-phase scramble digits are an integer within 0..max for every random draw", () => {
    for (const max of [1, 9, 40, 100]) {
      for (let i = 0; i <= 1000; i++) {
        const [a, b] = scrambleDigits(max, () => Math.min(i / 1000, 0.999999))
        const n = Number(a + b)
        expect(Number.isInteger(n) && n >= 0 && n <= max).toBe(true)
      }
    }
  })

  it("count-up frames are integers in 0..max and land on the score", () => {
    for (const [score, max] of [[31, 40], [0, 40], [40, 40]]) {
      let last = 0
      for (let ms = -50; ms <= 1200; ms += 8) {
        const v = countValue(score, ms / 1100)
        expect(Number.isInteger(v) && v >= 0 && v <= max).toBe(true)
        expect(v).toBeGreaterThanOrEqual(last)
        last = v
      }
      expect(last).toBe(score)
    }
  })
})

describe("timings", () => {
  it("keeps the mock's durations when motion is allowed", () => {
    expect(TIMINGS).toEqual({ firstHopDelay: 900, fadeOut: 320, overlayOut: 420 })
    expect(timingsFor(false)).toEqual({ count: 1100, skipHops: false, firstHopDelay: 900, fadeOut: 320, overlayOut: 420 })
  })

  it("collapses every wait to nothing under reduced motion", () => {
    expect(timingsFor(true)).toEqual({ count: 1, skipHops: true, firstHopDelay: 0, fadeOut: 0, overlayOut: 0 })
  })

  it("snaps Binny to rest instead of hopping only under reduced motion", () => {
    expect(timingsFor(true).skipHops).toBe(true)
    expect(timingsFor(false).skipHops).toBe(false)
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

  it("never lets a hop land below the zone bottom", () => {
    // Rest and every lift sit past the bottom (a zone shorter than the rest point): all clamp to it.
    const low = { top: 444, bottom: 704 }
    const rest = { x: 135, y: 800 }
    const unclamped = hopPlan("a", rest, 270)
    expect(Math.max(...unclamped.map((h) => h.y))).toBe(800)
    const clamped = hopPlan("a", rest, 270, low)
    expect(clamped.map((h) => h.y)).toEqual([704, 704, 704, 704, 704, 704])
    // The closing return hop is clamped on its own, on every tier.
    for (const tier of ["a", "b", "c", "d"] as const) {
      expect(hopPlan(tier, rest, 270, low).at(-1)?.y).toBe(704)
    }
  })

  it("clamps the rest point to the zone bottom when the top margin overshoots it", () => {
    // top + 30 = 474 is past a bottom of 460, so the rest point must settle on 460.
    expect(restPoint({ top: 444, bottom: 460 }, 270).y).toBe(460)
    expect(restPoint({ top: 444, bottom: 470 }, 270).y).toBe(470)
  })

  it("skips the flight when the zone has no room", () => {
    const squeezed = { top: 500, bottom: 480 }
    expect(flightUsable(squeezed)).toBe(false)
    expect(flightUsable({ top: 480, bottom: 480 })).toBe(true)
    expect(flightUsable({ top: 444, bottom: 704 })).toBe(true)
    for (const tier of ["a", "b", "c", "d"] as const) {
      expect(hopPlan(tier, { x: 135, y: 480 }, 270, squeezed)).toEqual([])
    }
    expect(hopPlan("a", { x: 135, y: 480 }, 270, { top: 480, bottom: 480 }).length).toBeGreaterThan(0)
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
  it("plays for a mark this device has not revealed, however the page was reached", () => {
    expect(shouldReveal({ justMarked: false, seen: false, canRemember: true })).toBe(true)
    expect(shouldReveal({ justMarked: true, seen: false, canRemember: true })).toBe(true)
    expect(shouldReveal({ justMarked: false, seen: true, canRemember: true })).toBe(false)
    // A reload of a live page keeps its state: seen wins, so it does not replay.
    expect(shouldReveal({ justMarked: true, seen: true, canRemember: true })).toBe(false)
  })

  it("falls back to justMarked only when the device cannot remember", () => {
    expect(shouldReveal({ justMarked: true, seen: true, canRemember: false })).toBe(true)
    expect(shouldReveal({ justMarked: false, seen: true, canRemember: false })).toBe(false)
    expect(canRememberReveal(null)).toBe(false)
    expect(canRememberReveal({ getItem: () => { throw new Error("blocked") }, setItem() {} })).toBe(false)
    expect(canRememberReveal(memoryStore())).toBe(true)
    // A store that reads fine but refuses writes (quota, Safari private) cannot remember either.
    expect(canRememberReveal({ getItem: () => null, setItem: () => { throw new Error("quota") }, removeItem() {} })).toBe(false)
  })

  it("remembers revealed attempts, capped and fault tolerant", () => {
    const store = memoryStore()
    expect(hasRevealed("a1", store)).toBe(false)
    markRevealed("a1", store)
    expect(hasRevealed("a1", store)).toBe(true)
    for (let i = 0; i < 60; i += 1) markRevealed(`x${i}`, store)
    const kept: string[] = JSON.parse(store.data.get(REVEALED_KEY) ?? "[]")
    expect(kept).toHaveLength(50)
    // The cap drops the oldest and keeps the newest, in order.
    expect(kept[0]).toBe("x10")
    expect(kept.at(-1)).toBe("x59")
    expect(hasRevealed("x59", store)).toBe(true)
    expect(hasRevealed("x10", store)).toBe(true)
    expect(hasRevealed("x9", store)).toBe(false)
    expect(hasRevealed("a1", store)).toBe(false)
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

  it("keeps one entry per attempt, newest last", () => {
    const store = memoryStore()
    markRevealed("p", store)
    markRevealed("q", store)
    markRevealed("p", store)
    expect(JSON.parse(store.data.get(REVEALED_KEY) ?? "[]")).toEqual(["q", "p"])
    markRevealed("p", store)
    expect(JSON.parse(store.data.get(REVEALED_KEY) ?? "[]")).toEqual(["q", "p"])
  })

  it("ignores stored JSON that is not a list of ids", () => {
    const store = memoryStore()
    store.data.set(REVEALED_KEY, "{}")
    expect(hasRevealed("a1", store)).toBe(false)
    markRevealed("a1", store)
    expect(JSON.parse(store.data.get(REVEALED_KEY) ?? "[]")).toEqual(["a1"])

    store.data.set(REVEALED_KEY, JSON.stringify([1, "a1", null]))
    expect(hasRevealed("a1", store)).toBe(true)
    expect(hasRevealed("1", store)).toBe(false)
    markRevealed("b", store)
    expect(JSON.parse(store.data.get(REVEALED_KEY) ?? "[]")).toEqual(["a1", "b"])
  })

  it("treats a missing store as already revealed, so it never loops", () => {
    expect(hasRevealed("a1", null)).toBe(true)
    expect(() => markRevealed("a1", null)).not.toThrow()
  })

  it("keeps the key in the app's lemely. namespace", () => {
    expect(REVEALED_KEY).toMatch(/^lemely\./)
  })
})
