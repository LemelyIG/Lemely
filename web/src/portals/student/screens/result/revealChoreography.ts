import type { GradeTier } from "./resultModel"

/*
 * Every number the S1 reveal moves by, copied from the approved mock
 * (`.impeccable/mocks/student-r1/reveal.js`, `student.js`, `s1.css`). Pure, so the
 * motion is testable in Vitest's node environment; the components only feed it
 * time and geometry. Reduced motion is a first-class input here: it zeroes the
 * waits and silences the shake and the digit scramble, as the mock does.
 */

export const HOLD_MS = 900
export const COUNT_MS = 1100
export const HOP_EASING = "cubic-bezier(.3,.6,.3,1)"
export const BINNY_BOX = { width: 120, height: 132 } as const

export const TIMINGS = {
  firstHopDelay: 900,
  fadeOut: 320,
  overlayOut: 420,
} as const

export interface Timings {
  count: number
  /** True under reduced motion: Binny snaps to rest instead of hopping, as the mock does. */
  skipHops: boolean
  firstHopDelay: number
  fadeOut: number
  overlayOut: number
}

/** Under reduced motion the mock counts in 1ms, skips the hops and fades, and docks at once. */
export function timingsFor(reduced: boolean): Timings {
  if (reduced) return { count: 1, skipHops: true, firstHopDelay: 0, fadeOut: 0, overlayOut: 0 }
  return { count: COUNT_MS, skipHops: false, ...TIMINGS }
}

export interface Point {
  x: number
  y: number
}

export interface Zone {
  top: number
  bottom: number
}

export interface Hop extends Point {
  duration: number
  height: number
  pauseAfter: number
}

export function holdProgress(elapsedMs: number): number {
  return Math.min(Math.max(elapsedMs / HOLD_MS, 0), 1)
}

export function holdHint(p: number): string {
  if (p > 0.85) return "Here it comes"
  if (p > 0.6) return "Almost…"
  if (p > 0.02) return "Keep holding"
  return "Hold to reveal"
}

export function heartbeatSeconds(p: number): string {
  return `${(1.4 - p * 0.95).toFixed(2)}s`
}

export function scrambleIntervalMs(p: number): number {
  return 150 - p * 110
}

/**
 * The two suspense digits while holding: a random whole number in 0..max, split into two characters.
 * Never above the paper's maximum, so the student cannot read a score that is not possible.
 * `rand` is injectable and returns [0, 1).
 */
export function scrambleDigits(max: number, rand: () => number = Math.random): [string, string] {
  const top = Math.max(0, Math.floor(max))
  const n = Math.min(top, Math.max(0, Math.floor(rand() * (top + 1))))
  const text = String(n).padStart(2, "0").slice(-2)
  return [text[0], text[1]]
}

export function shouldShake(p: number, reduced: boolean): boolean {
  return !reduced && p > 0.6
}

export function shouldScramble(p: number, reduced: boolean): boolean {
  return !reduced && p > 0.02
}

export function suspenseOpacity(p: number): { digits: number; grade: number } {
  return { digits: +(0.35 + p * 0.65).toFixed(2), grade: +(0.5 + p * 0.5).toFixed(2) }
}

export function countValue(to: number, t: number): number {
  const clamped = Math.min(Math.max(t, 0), 1)
  return Math.round(to * (1 - Math.pow(1 - clamped, 3)))
}

/** The space below "See my result" that Binny may use. It never overlaps the result stack. */
export function freeZone(input: { stackBottom: number; viewportHeight: number; safeBottom: number }): Zone {
  return { top: input.stackBottom + 44, bottom: input.viewportHeight - BINNY_BOX.height - 8 - input.safeBottom }
}

/**
 * False on a viewport too short to leave any room below the result stack (`top` past `bottom`).
 * Every clamp then lands below `bottom` and above `top` at once, so the component skips the
 * flight and docks at once instead.
 */
export function flightUsable(zone: Zone): boolean {
  return zone.top <= zone.bottom
}

export function restPoint(zone: Zone, trackWidth: number): Point {
  return { x: Math.round(0.5 * trackWidth), y: Math.min(Math.max(zone.top + 30, zone.bottom - 20), zone.bottom) }
}

/** `trackWidth` is the stage width minus Binny's width; fractions come from the 390px mock (track 270). */
const PLANS: Record<GradeTier, { fractions: [number, number][]; duration: number; height: number; pause: number }> = {
  a: {
    fractions: [
      [14 / 270, 0],
      [256 / 270, -30],
      [20 / 270, 0],
      [250 / 270, -60],
      [0.5, 0],
    ],
    duration: 640,
    height: 170,
    pause: 0,
  },
  b: {
    fractions: [
      [70 / 270, 0],
      [200 / 270, 0],
    ],
    duration: 720,
    height: 100,
    pause: 120,
  },
  c: { fractions: [[0.5, 0]], duration: 1000, height: 70, pause: 0 },
  d: { fractions: [[0.5, 0]], duration: 1000, height: 70, pause: 0 },
}

/**
 * The hops for a tier, ending with the return to `rest`. Pass the free `zone` so every landing is
 * clamped inside it, as the mock's `clampY` does: without it, tier a's upward steps can land
 * above a short zone and over the result stack. A zone that is not `flightUsable` yields no hops:
 * the component docks at once.
 */
export function hopPlan(tier: GradeTier, rest: Point, trackWidth: number, zone?: Zone): Hop[] {
  if (zone && !flightUsable(zone)) return []
  const plan = PLANS[tier]
  const clampY = (y: number) => (zone ? Math.min(Math.max(y, zone.top), zone.bottom) : y)
  const hops: Hop[] = plan.fractions.map(([fx, dy]) => ({
    x: Math.round(fx * trackWidth),
    y: clampY(rest.y + dy),
    duration: plan.duration,
    height: plan.height,
    pauseAfter: plan.pause,
  }))
  hops.push({ x: rest.x, y: clampY(rest.y), duration: 600, height: 90, pauseAfter: 0 })
  return hops
}

export function clampHop(height: number, from: Point, to: Point, zoneTop: number): number {
  return Math.max(0, Math.min(height, Math.min(from.y, to.y) - zoneTop))
}

export function hopKeyframes(from: Point, to: Point, height: number): Keyframe[] {
  const mx = (from.x + to.x) / 2
  const my = Math.min(from.y, to.y) - height
  const r = (to.x - from.x) / 18
  return [
    { offset: 0, transform: `translate(${from.x}px, ${from.y}px) scale(1.14, .84)` },
    { offset: 0.12, transform: `translate(${from.x}px, ${from.y}px) scale(.92, 1.12)` },
    { offset: 0.5, transform: `translate(${mx}px, ${my}px) scale(.94, 1.1) rotate(${r}deg)` },
    { offset: 0.9, transform: `translate(${to.x}px, ${to.y}px) scale(1.16, .82)` },
    { offset: 1, transform: `translate(${to.x}px, ${to.y}px) scale(1)` },
  ]
}

/**
 * The reveal plays for a mark this device has not revealed yet. `justMarked` is only the fallback when the
 * device cannot remember (storage blocked): otherwise it would replay on every reload of a live page,
 * since `location.state` survives a reload.
 */
export function shouldReveal(input: { justMarked: boolean; seen: boolean; canRemember: boolean }): boolean {
  return input.canRemember ? !input.seen : input.justMarked
}

export const REVEALED_KEY = "lemely.result.revealed"
const REVEALED_CAP = 50

export interface RevealStore {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
  removeItem?(key: string): void
}

function defaultStore(): RevealStore | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage
  } catch {
    return null
  }
}

function readIds(store: RevealStore): string[] {
  const raw = store.getItem(REVEALED_KEY)
  if (!raw) return []
  try {
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string") : []
  } catch {
    return []
  }
}

/** False when storage is blocked or refuses a write, so a "seen" answer cannot be trusted either way. */
export function canRememberReveal(store: RevealStore | null = defaultStore()): boolean {
  if (!store) return false
  try {
    const probe = `${REVEALED_KEY}.probe`
    store.setItem(probe, "1")
    store.getItem(probe)
    store.removeItem?.(probe)
    return true
  } catch {
    return false
  }
}

/** True when this device already revealed the attempt. True when storage is unusable (see the test). */
export function hasRevealed(attemptId: string, store: RevealStore | null = defaultStore()): boolean {
  if (!store) return true
  try {
    return readIds(store).includes(attemptId)
  } catch {
    return true
  }
}

export function markRevealed(attemptId: string, store: RevealStore | null = defaultStore()): void {
  if (!store) return
  try {
    const ids = readIds(store).filter((id) => id !== attemptId)
    ids.push(attemptId)
    store.setItem(REVEALED_KEY, JSON.stringify(ids.slice(-REVEALED_CAP)))
  } catch {
    // A blocked store costs only a replay; never break the screen over it.
  }
}
