import { useQuery, type UseQueryResult } from "@tanstack/react-query"
import { request } from "@/lib/api"
import type { QuestHistory, QuestList } from "@/lib/questTypes"

/*
 * React-query hooks over `GET /api/student/quests` (D1c).
 *
 * The route derives progress and completes/awards on every call — these
 * hooks do not distinguish "checking" from "reading"; there is only one
 * read. No `fallback` passed to `request()`, matching `useAchievementApi.ts`'s
 * convention: a swallowed failure would render as "nothing today", which is
 * a claim about a student's real activity rather than an absence of data.
 */

/** Today's three quests — the Overview quests card. */
export function useQuests(): UseQueryResult<QuestList, Error> {
  return useQuery({
    queryKey: ["student", "quests", "today"] as const,
    queryFn: () => request<QuestList>("/student/quests"),
  })
}

/** The last `days` civil dates' quest sets, today first — Profile's history panel. */
export function useQuestHistory(days: number): UseQueryResult<QuestHistory, Error> {
  return useQuery({
    queryKey: ["student", "quests", "history", days] as const,
    queryFn: () => request<QuestHistory>(`/student/quests?days=${days}`),
  })
}
