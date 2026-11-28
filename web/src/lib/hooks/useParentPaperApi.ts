import { useQuery, type UseQueryResult } from "@tanstack/react-query"
import { request } from "@/lib/api"
import type { QuestionResult, Result } from "@/lib/studentTypes"

/*
 * L11 · the parent's read-only view of one of their child's papers
 * (`GET /parent/children/{childId}/papers/{paperId}` and
 * `GET /parent/children/{childId}/attempts/{attemptId}/questions`). Reads only,
 * like `useParentApi.ts`: the parent portal has no write route, so nothing here
 * invalidates or mutates.
 */

export const parentPaperKey = (childId: string, paperId: string) =>
  ["parent", "children", childId, "papers", paperId] as const

const paperPath = (childId: string, paperId: string) =>
  `/parent/children/${encodeURIComponent(childId)}/papers/${encodeURIComponent(paperId)}`

/**
 * `questionResultId` is the student's own self-review address; the self-review
 * routes refuse a parent. The shared result body renders that panel only when a
 * row carries the id, so the parent's rows never do (review M3).
 */
export function withoutSelfReviewIds(rows: QuestionResult[]): QuestionResult[] {
  return rows.map((row) => ({ ...row, questionResultId: null }))
}

export function useParentPaperResult(childId: string, paperId: string): UseQueryResult<Result, Error> {
  return useQuery({
    queryKey: parentPaperKey(childId, paperId),
    queryFn: () => request<Result>(paperPath(childId, paperId)),
    enabled: !!childId && !!paperId,
  })
}

/** The paper already in cache, or `undefined`; never a request. The shell reads its subject for the title and trail. */
export function useCachedParentPaper(childId: string, paperId: string): Result | undefined {
  return useQuery({
    queryKey: parentPaperKey(childId, paperId),
    queryFn: () => request<Result>(paperPath(childId, paperId)),
    enabled: false,
  }).data
}

export function useParentAttemptQuestions(
  childId: string,
  attemptId: string | null,
): UseQueryResult<QuestionResult[], Error> {
  return useQuery({
    queryKey: ["parent", "children", childId, "attempts", attemptId ?? "", "questions"],
    queryFn: () =>
      request<QuestionResult[]>(
        `/parent/children/${encodeURIComponent(childId)}/attempts/${encodeURIComponent(attemptId ?? "")}/questions`,
      ),
    select: withoutSelfReviewIds,
    enabled: !!childId && !!attemptId,
  })
}
