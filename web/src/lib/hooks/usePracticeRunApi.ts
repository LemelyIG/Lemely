import { useMutation, useQuery, type UseMutationResult, type UseQueryResult } from "@tanstack/react-query"
import {
  fetchPracticeCheck,
  fetchPracticeRun,
  fetchPracticeSummary,
  postPracticeCheck,
  putPracticeFlag,
} from "@/lib/practiceRunApi"
import type {
  PracticeCheck,
  PracticeCheckRequest,
  PracticeCheckResult,
  PracticeCheckStatus,
  PracticeFlag,
  PracticeRun,
  PracticeSummary,
} from "@/lib/practiceRunTypes"

export const CHECK_POLL_MS = 1500
export const SUMMARY_POLL_MS = 4000

/* L3 query keys. They live under "practice" so a practice-wide invalidation
   still reaches them, and they never collide with L4's keys. */
export const practiceRunKeys = {
  run: (id: string) => ["practice", "run", id] as const,
  check: (id: string, ref: string) => ["practice", "run", id, "check", ref] as const,
  summary: (id: string) => ["practice", "summary", id] as const,
}

export function checkRefetchInterval(status: PracticeCheckStatus | undefined, errored = false): number | false {
  if (errored) return false
  return status === undefined || status === "checking" ? CHECK_POLL_MS : false
}

export function summaryRefetchInterval(marked: boolean | undefined): number | false {
  return marked === false ? SUMMARY_POLL_MS : false
}

export function usePracticeRun(id: string): UseQueryResult<PracticeRun, Error> {
  return useQuery({
    queryKey: practiceRunKeys.run(id),
    queryFn: () => fetchPracticeRun(id),
    enabled: !!id,
    // The run is local state once loaded. A refetch mid-run would fight the reducer.
    refetchOnWindowFocus: false,
    staleTime: Infinity,
  })
}

/** Polls one running check. `ref === null` turns polling off. */
export function usePracticeCheck(id: string, ref: string | null): UseQueryResult<PracticeCheck, Error> {
  return useQuery({
    queryKey: practiceRunKeys.check(id, ref ?? ""),
    queryFn: () => fetchPracticeCheck(id, ref ?? ""),
    enabled: !!id && ref !== null,
    refetchInterval: (query) => checkRefetchInterval(query.state.data?.status, query.state.status === "error"),
    gcTime: 0,
  })
}

export function useCheckQuestion(
  id: string,
): UseMutationResult<PracticeCheckResult, Error, { questionRef: string; body: PracticeCheckRequest }> {
  return useMutation({
    mutationFn: ({ questionRef, body }) => postPracticeCheck(id, questionRef, body),
  })
}

export function useFlagQuestion(
  id: string,
): UseMutationResult<PracticeFlag, Error, { questionRef: string; flagged: boolean }> {
  return useMutation({
    mutationFn: ({ questionRef, flagged }) => putPracticeFlag(id, questionRef, flagged),
  })
}

export function usePracticeSummary(id: string, enabled: boolean): UseQueryResult<PracticeSummary, Error> {
  return useQuery({
    queryKey: practiceRunKeys.summary(id),
    queryFn: () => fetchPracticeSummary(id),
    enabled: !!id && enabled,
    refetchInterval: (query) => summaryRefetchInterval(query.state.data?.marked),
  })
}
