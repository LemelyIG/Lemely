import { ApiError, request } from "@/lib/api"
import {
  CHALLENGE_BLOCKS,
  type ChallengeInput,
  type ChallengeRefusal,
  type PaperResult,
} from "@/lib/paperResultTypes"

/* Lane L7 (S1 result). One function per route in `lemely/web/routers/paper_result.py`. */

const enc = encodeURIComponent

export const paperResultPath = (attemptId: string): string => `/attempts/${enc(attemptId)}/result`

export const answerCropPath = (attemptId: string, questionResultId: string): string =>
  `/attempts/${enc(attemptId)}/questions/${enc(questionResultId)}/crop`

export const answerPagePath = (attemptId: string, questionResultId: string): string =>
  `/attempts/${enc(attemptId)}/questions/${enc(questionResultId)}/page`

export function getPaperResult(attemptId: string): Promise<PaperResult> {
  return request<PaperResult>(paperResultPath(attemptId))
}

export function sendChallenge(input: ChallengeInput): Promise<PaperResult> {
  return request<PaperResult>(
    `/attempts/${enc(input.attemptId)}/questions/${enc(input.questionResultId)}/challenge`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: input.reason, comparedWithScheme: input.comparedWithScheme }),
    },
  )
}

function isRefusal(value: unknown): value is ChallengeRefusal {
  if (!value || typeof value !== "object") return false
  const v = value as Record<string, unknown>
  return (
    typeof v.message === "string" &&
    typeof v.code === "string" &&
    (CHALLENGE_BLOCKS as readonly string[]).includes(v.code)
  )
}

/** The server's 409 refusal, or `null` for any other failure. */
export function challengeRefusal(err: unknown): ChallengeRefusal | null {
  return err instanceof ApiError && err.status === 409 && isRefusal(err.detail) ? err.detail : null
}
