import { useQuery, type UseQueryResult } from "@tanstack/react-query"
import { request } from "@/lib/api"
import type { AchievementList } from "@/lib/achievementTypes"

/*
 * React-query hook over `GET /api/student/achievements` (D1).
 *
 * The route evaluates then lists on every call (lazy evaluation, server-side)
 * — this hook does not distinguish "checking" from "reading"; there is only
 * one read.
 *
 * No `fallback` passed to `request()`, matching `useXpApi.ts`'s convention:
 * a swallowed failure would render as "nothing earned yet", which is a claim
 * about a student's history rather than an absence of data.
 */

export function useAchievements(): UseQueryResult<AchievementList, Error> {
  return useQuery({
    queryKey: ["student", "achievements"] as const,
    queryFn: () => request<AchievementList>("/student/achievements"),
  })
}
