/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { cn, relativeTime } from "@/lib/utils"
import type { AchievementKind } from "@/lib/achievementTypes"

/*
 * One earned achievement (D1), rendered as a small physical sticker.
 *
 * Pastel fill is keyed by `kind` (§3.7's ladder, `--pastel-*`/`--pastel-*-ink`
 * pairs) — three real triggers, three real colours, never a generic "badge
 * gold". `radius-sm` throughout (DESIGN.md's tags/badges register); this is
 * one of §12's sanctioned pill exceptions but a sticker is not a tag, so it
 * keeps the sharper corner rather than borrowing the pill shape.
 *
 * Rotation is a *fixed* lookup table, never `Math.random()` (the same
 * discipline `celebration.tsx`'s confetti table documents) — a stable hash of
 * `title` picks one of four small angles, so the same achievement always
 * tilts the same way across renders. It only applies when `decorative` is
 * true (the Profile shelf, §3's "newest first" grid); the parent activity
 * row renders the same component flat, `decorative` omitted.
 */

const KIND_STYLES: Record<AchievementKind, string> = {
  subject_mastery: "bg-pastel-sage text-pastel-sage-ink",
  weekly_top3: "bg-pastel-amber text-pastel-amber-ink",
  comeback: "bg-pastel-sky text-pastel-sky-ink",
}

const ROTATIONS = ["-rotate-2", "-rotate-1", "rotate-1", "rotate-2"] as const

function stickerRotation(seed: string): string {
  let hash = 0
  for (let i = 0; i < seed.length; i += 1) {
    hash = (hash + seed.charCodeAt(i)) % ROTATIONS.length
  }
  return ROTATIONS[hash]
}

export interface StickerBadgeProps {
  kind: AchievementKind
  title: string
  detail?: string
  earnedAt?: string
  /** True only on the Profile shelf — a slight, stable tilt. Flat everywhere else. */
  decorative?: boolean
  className?: string
}

export function StickerBadge({
  kind,
  title,
  detail,
  earnedAt,
  decorative = false,
  className,
}: StickerBadgeProps) {
  return (
    <div
      className={cn(
        "inline-flex max-w-full flex-col gap-1 rounded-sm border border-rule px-3 py-2",
        KIND_STYLES[kind],
        decorative && stickerRotation(title),
        className,
      )}
    >
      <span className="text-label leading-snug">{title}</span>
      {detail ? <span className="text-body-sm opacity-80">{detail}</span> : null}
      {earnedAt ? (
        <span className="text-data-sm opacity-70">{relativeTime(earnedAt)}</span>
      ) : null}
    </div>
  )
}
