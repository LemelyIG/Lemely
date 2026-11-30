// web/src/portals/teacher/papers/heatmapScale.ts
/*
 * The heatmap ramp from `teacher-r1/t.css` (`cellBg`): lost marks in soft
 * red, full marks in muted primary, a near-neutral middle. Built from existing
 * tokens with color-mix so it follows the theme; no new tokens (master plan).
 */
export type HeatmapKind = "blank" | "zero" | "low" | "mid" | "high" | "full"

export interface HeatmapFill {
  kind: HeatmapKind
  background: string | null
}

const BASE = "var(--color-surface-container-lowest)"
const mix = (token: string, pct: number) => `color-mix(in oklch, var(${token}) ${pct}%, ${BASE})`

const FILLS: Record<Exclude<HeatmapKind, "blank">, string> = {
  zero: mix("--color-error", 55),
  low: mix("--color-error", 22),
  mid: mix("--color-surface-container-high", 100),
  high: mix("--color-primary", 22),
  full: mix("--color-primary", 70),
}

export function heatmapFill(awarded: number | null, maximum: number): HeatmapFill {
  if (awarded === null) return { kind: "blank", background: null }
  const f = maximum > 0 ? awarded / maximum : 1
  const kind: Exclude<HeatmapKind, "blank"> =
    f >= 0.999 ? "full" : f >= 0.66 ? "high" : f >= 0.34 ? "mid" : f > 0 ? "low" : "zero"
  return { kind, background: FILLS[kind] }
}

export const HEATMAP_LEGEND = {
  lost: FILLS.zero,
  full: FILLS.full,
  ramp: `linear-gradient(90deg, ${FILLS.zero}, ${FILLS.low}, ${FILLS.mid}, ${FILLS.high}, ${FILLS.full})`,
}
