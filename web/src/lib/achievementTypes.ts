/*
 * TS interfaces mirroring `lemely/web/schemas_achievements.py` field for
 * field (camelCase). There is no POST here or anywhere else — an
 * achievement is a fact about a student's real history/leaderboard
 * standing/return-after-a-break, backed by a persisted `mastery_events`
 * row, never something the client can claim.
 *
 * `title`/`detail` are pre-composed, factual copy from the backend
 * (`lemely.web.routers.achievements`, "no superlatives") — render them as
 * given, never re-derive a sentence from `kind`/`evidence` client-side.
 */

/** Exactly three kinds exist — see `lemely/core/achievements.py`. */
export type AchievementKind = "subject_mastery" | "weekly_top3" | "comeback"

export interface Achievement {
  id: string
  kind: AchievementKind
  /** Only `subject_mastery` carries a subject — `null` for the other two kinds. */
  subjectCode: string | null
  subjectName: string | null
  title: string
  detail: string
  earnedAt: string
  /** The raw facts behind `detail` — grades, dates, a rank, a gap in days. */
  evidence: Record<string, string | number | string[] | null>
}

/** `GET /api/student/achievements` — evaluates then lists, lazily. */
export interface AchievementList {
  achievements: Achievement[]
}
