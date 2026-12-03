import type { QueuedUpload } from "@/lib/offline/uploadQueue"

/*
 * Task 10 (B6b) — pure decision logic for the offline upload queue. Kept
 * apart from `uploadQueue.ts`'s IDB plumbing so both can be driven by
 * vitest with no store, no DOM, and no network at all.
 *
 * Deliberately does NOT `import { ApiError } from "@/lib/api"`, even though
 * `shouldQueueUpload` below exists to recognise one: `sw.ts`'s `Queue`
 * imports `drainUploadQueue` from `uploadQueue.ts`, which imports
 * `nextQueueAction` from this file, and `tsconfig.sw.json`'s own header
 * comment names the exact failure a `lib/api` import causes there —
 * `api.ts` reaches `auth/storage.ts`, which reads `localStorage`, which does
 * not exist under the worker's `WebWorker` lib. TypeScript checks a whole
 * imported file, not just the export a caller happens to use, so keeping
 * `ApiError` out of this module's own imports is what keeps that page-only
 * dependency from leaking into the worker's compile graph. `shouldQueueUpload`
 * duck-types the one field it needs instead.
 */

/**
 * Whether a failed upload attempt should be queued for a later retry.
 *
 * `lib/api.ts` already normalises every transport failure — a dropped
 * connection included — into `ApiError(0, ...)` before it ever reaches a
 * caller (see that module's own header comment, and `isOfflineFailure` in
 * `lib/offlineFailure.ts`, which this mirrors: status `0` and nothing else).
 * A real 4xx/5xx from the server is a decision the server made and must
 * never be retried silently — a 422 malformed request or a 409 conflict
 * queued for later would just fail identically on replay, having told the
 * reader nothing.
 */
export function shouldQueueUpload(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "status" in error &&
    (error as { status: unknown }).status === 0
  )
}

/**
 * Whether a failed drain attempt says something about the paper itself.
 *
 * Only a real answer from the server does. No response at all (status `0`, or
 * a bare `fetch` rejection with no status) is the connection, and a 401 is the
 * sender not being signed in: the service worker's own drain has no token and
 * gets one every time (`sw.ts`). Neither may use up one of the paper's
 * attempts. Duck-typed for the same reason as `shouldQueueUpload` above.
 */
export function countsAsAttempt(error: unknown): boolean {
  if (typeof error !== "object" || error === null || !("status" in error)) return false
  const status = (error as { status: unknown }).status
  return typeof status === "number" && status > 0 && ![401, 408, 429, 503, 511].includes(status)
}

/** After 24h or 5 counted attempts an entry stops being retried on its own:
 * a scan from three days ago is not one the student still wants silently
 * uploaded and marked without them there to see it. That alone never deletes
 * it. It stays, shown as failed, until the student sends it again or removes
 * it, or until it reaches `UNSENT_RETENTION_MS`. */
const MAX_QUEUE_AGE_MS = 24 * 60 * 60 * 1000
const MAX_ATTEMPTS = 5

/** How long a paper that was never sent is kept on the device: 7 days, counted from
 * when it was queued or the student last sent it again, whichever is later. After
 * that it is deleted on its own, whoever owns it. */
export const UNSENT_RETENTION_MS = 7 * 24 * 60 * 60 * 1000

/** True once an entry has stopped retrying on its own. The 24h runs from the
 * student's last "Try again" when there was one, so a retried old paper gets
 * its attempt instead of failing again on age. */
export function isFailedUpload(entry: QueuedUpload, now: number): boolean {
  return entry.attempts >= MAX_ATTEMPTS || now - (entry.retriedAt ?? entry.createdAt) > MAX_QUEUE_AGE_MS
}

/** True for a paper that is due to be deleted for age. An owned paper is kept for
 * `UNSENT_RETENTION_MS` from the later of queueing and the student's last "Try again",
 * so one inside that window is never deleted, failed or not. A paper with no recorded
 * owner belongs to nobody who can be shown it, so it goes after 24h. */
export function isExpiredUpload(entry: QueuedUpload, now: number): boolean {
  if (entry.ownerId === undefined) return now - entry.createdAt > MAX_QUEUE_AGE_MS
  return now - Math.max(entry.createdAt, entry.retriedAt ?? 0) > UNSENT_RETENTION_MS
}

export type QueueAction = "upload" | "correct" | "failed"

/**
 * What should happen next to a queued entry. There is no action that deletes
 * one: only a finished drain or the student's own Remove does that.
 *
 * Failure is checked before status: an entry that has already uploaded but is
 * too old or has failed `correct` too many times must still stop, not be
 * corrected forever.
 */
export function nextQueueAction(entry: QueuedUpload, now: number): QueueAction {
  if (isFailedUpload(entry, now)) return "failed"
  if (entry.status === "uploaded" && entry.paperId) return "correct"
  return "upload"
}
