import { ApiError, request } from "@/lib/api"
import type {
  PracticeCheck,
  PracticeCheckRequest,
  PracticeCheckResult,
  PracticeFlag,
  PracticeRun,
  PracticeSummary,
} from "@/lib/practiceRunTypes"

/* L3 practice run. No `fallback` is passed to `request()`: a failure surfaces
   as an error the screen renders, never as silent empty data. */

export const practiceRunPaths = {
  run: (id: string) => `/student/practice/${id}/run`,
  check: (id: string, ref: string) => `/student/practice/${id}/questions/${encodeURIComponent(ref)}/check`,
  flag: (id: string, ref: string) => `/student/practice/${id}/questions/${encodeURIComponent(ref)}/flag`,
  summary: (id: string) => `/student/practice/${id}/summary`,
} as const

export function fetchPracticeRun(id: string, signal?: AbortSignal): Promise<PracticeRun> {
  return request<PracticeRun>(practiceRunPaths.run(id), signal ? { signal } : undefined)
}

/** A 429 `check_limit_reached` resolves to `{ limitReached: true }` so the screen can say
 *  "Try this one later". Every other failure still rejects. */
export async function postPracticeCheck(
  id: string,
  ref: string,
  body: PracticeCheckRequest,
  signal?: AbortSignal,
): Promise<PracticeCheckResult> {
  try {
    return await request<PracticeCheck>(practiceRunPaths.check(id, ref), {
      method: "POST",
      ...(signal ? { signal } : {}),
      body: JSON.stringify(body),
    })
  } catch (error) {
    if (error instanceof ApiError && error.status === 429 && error.detail === "check_limit_reached") {
      return { limitReached: true }
    }
    throw error
  }
}

export function fetchPracticeCheck(id: string, ref: string): Promise<PracticeCheck> {
  return request<PracticeCheck>(practiceRunPaths.check(id, ref))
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
