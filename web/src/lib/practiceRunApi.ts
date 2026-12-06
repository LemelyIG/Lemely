import { request } from "@/lib/api"
import type { PracticeFlag, PracticeRun, PracticeSummary } from "@/lib/practiceRunTypes"

/* L3 practice run. No `fallback` is passed to `request()`: a failure surfaces
   as an error the screen renders, never as silent empty data. */

export const practiceRunPaths = {
  run: (id: string) => `/student/practice/${id}/run`,
  flag: (id: string, ref: string) => `/student/practice/${id}/questions/${encodeURIComponent(ref)}/flag`,
  summary: (id: string) => `/student/practice/${id}/summary`,
} as const

export function fetchPracticeRun(id: string, signal?: AbortSignal): Promise<PracticeRun> {
  return request<PracticeRun>(practiceRunPaths.run(id), signal ? { signal } : undefined)
}

export function putPracticeFlag(id: string, ref: string, flagged: boolean): Promise<PracticeFlag> {
  return request<PracticeFlag>(practiceRunPaths.flag(id, ref), {
    method: "PUT",
    body: JSON.stringify({ flagged }),
  })
}

export function fetchPracticeSummary(id: string): Promise<PracticeSummary> {
  return request<PracticeSummary>(practiceRunPaths.summary(id))
}
