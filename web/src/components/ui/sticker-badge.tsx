/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { toneFill } from "@/components/ui/badge"
import { subjectToneForCode } from "@/components/ui/subject-tag"
import { cn, shortDate } from "@/lib/utils"
import type { AchievementKind } from "@/lib/achievementTypes"

/*
 * One earned achievement (D1), rendered as a small physical sticker.
 *
 * Fill is keyed by `kind`, but the two colour families are deliberately
 * different (§3.5's pastel wash pairs, `radius-sm` throughout — DESIGN.md's
 * tags/badges register; this is one of §12's sanctioned pill exceptions but
 * a sticker is not a tag, so it keeps the sharper corner rather than
 * borrowing the pill shape):
 *
 * `subject_mastery` carries a subject, so it uses `subjectToneForCode` (the
 * same lookup `SubjectTag` uses, `subject-tag.tsx`) rather than a fixed
 * pastel — §3.8 reserves sky/lilac/sage/clay/amber/rose one-for-one to
 * Mathematics/Physics/Chemistry/Biology/English/other, so a Physics badge
 * that always rendered sage would be showing the wrong subject's colour.
 * `weekly_top3` and `comeback` carry no subject, and §3.8's table spends
 * every pastel — there is no free one left to hardcode without colliding
 * with some subject's identity. Both render a §3.6 semantic wash instead
 * (a different token family `toneFill` also serves): `weekly_top3` a
 * positive `ok` wash, `comeback` a neutral `info` wash, the same
 * `bg-*-wash text-*` pairing `Badge`/`Chip` already use for their semantic
 * tones.
 *
 * Rotation is a *fixed* lookup table, never `Math.random()` (the same
 * discipline `celebration.tsx`'s confetti table documents) — a stable hash of
 * `title` picks one of four small angles, so the same achievement always
 * tilts the same way across renders. It only applies when `decorative` is
 * true (the Profile shelf, §3's "newest first" grid); the parent activity
 * row renders the same component flat, `decorative` omitted.
 */

function stickerFill(kind: AchievementKind, subjectCode?: string | null): string {
  if (kind === "subject_mastery") {
    return toneFill(subjectCode ? subjectToneForCode(subjectCode) : "rose")
  }
  if (kind === "weekly_top3") return toneFill("ok")
  return toneFill("info")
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
  /** Only meaningful for `kind="subject_mastery"` — picks the subject's own
   * pastel via `subjectToneForCode`. Ignored for the other two kinds. */
  subjectCode?: string | null
  /** True only on the Profile shelf — a slight, stable tilt. Flat everywhere else. */
  decorative?: boolean
  className?: string
}

export function StickerBadge({
  kind,
  title,
  detail,
  earnedAt,
  subjectCode,
  decorative = false,
  className,
}: StickerBadgeProps) {
  return (
    <div
      className={cn(
        "inline-flex max-w-full flex-col gap-1 rounded-sm border border-rule px-3 py-2",
        stickerFill(kind, subjectCode),
        decorative && stickerRotation(title),
        className,
      )}
    >
      <span className="text-label leading-snug">{title}</span>
      {detail ? <span className="text-body-sm opacity-80">{detail}</span> : null}
      {earnedAt ? <span className="text-data-sm opacity-70">{shortDate(earnedAt)}</span> : null}
    </div>
  )
}
