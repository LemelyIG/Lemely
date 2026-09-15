/*
 * TS interfaces mirroring `lemely/web/schemas_quests.py` field for field
 * (camelCase). There is no POST here or anywhere else — a quest's progress
 * is derived from `xp_events` on every backend read, never something the
 * client can claim or increment.
 */

/** Exactly three kinds, one per day, every day — see `lemely/core/quests.py`. */
export type QuestKind = "mark_paper" | "review_cards" | "complete_practice"

export interface Quest {
  id: string
  kind: QuestKind
  title: string
  target: number
  /** Never exceeds `target`. */
  progress: number
  xpReward: number
  /** `null` until progress first reaches `target`; never changes after. */
  completedAt: string | null
}

/** `GET /api/student/quests` (no `?days=`) — today's three quests. */
export interface QuestList {
  quests: Quest[]
}

/** One civil date's quest set, inside a `QuestHistory`. */
export interface QuestDay {
  date: string
  quests: Quest[]
}

/** `GET /api/student/quests?days=N` — the last `N` civil dates, today first. */
export interface QuestHistory {
  days: QuestDay[]
}
