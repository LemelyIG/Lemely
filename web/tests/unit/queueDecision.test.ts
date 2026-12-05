import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import { countsAsAttempt, isExpiredUpload, isFailedUpload, nextQueueAction, shouldQueueUpload } from "@/lib/offline/queueDecision"
import type { QueuedUpload } from "@/lib/offline/uploadQueue"

/**
 * Task 10 (B6b) — pure offline-queue decision logic. Both functions are
 * intentionally dumb: `shouldQueueUpload` only ever sees the *shape* `lib/
 * api.ts` already normalises every transport failure into (`isOfflineFailure`'s
 * own contract — status 0 means "never reached the server"), and
 * `nextQueueAction` only ever sees a `QueuedUpload` record, never a live
 * network call.
 */
describe("shouldQueueUpload", () => {
  it("queues a genuine offline failure (ApiError status 0)", () => {
    expect(shouldQueueUpload(new ApiError(0, "Failed to fetch"))).toBe(true)
  })

  it("never queues a real 4xx from the server", () => {
    expect(shouldQueueUpload(new ApiError(422, "Malformed Idempotency-Key header"))).toBe(false)
  })

  it("never queues a real 5xx from the server", () => {
    expect(shouldQueueUpload(new ApiError(500, "Internal Server Error"))).toBe(false)
  })

  it("never queues a non-ApiError", () => {
    expect(shouldQueueUpload(new Error("boom"))).toBe(false)
    expect(shouldQueueUpload("boom")).toBe(false)
    expect(shouldQueueUpload(undefined)).toBe(false)
  })
})

function entry(overrides: Partial<QueuedUpload> = {}): QueuedUpload {
  return {
    id: "q1",
    idempotencyKey: "abc123",
    scan: new Blob(["x"]),
    scanName: "scan.pdf",
    markScheme: null,
    createdAt: 0,
    attempts: 0,
    status: "queued",
    ...overrides,
  }
}

it.each([408, 429, 503, 511])("does not charge HTTP %i to the paper's attempts", (status) => {
  expect(countsAsAttempt(new ApiError(status, "retry later"))).toBe(false)
})

const DAY_MS = 24 * 60 * 60 * 1000

describe("nextQueueAction", () => {
  it("uploads a fresh, never-attempted queued entry", () => {
    expect(nextQueueAction(entry(), 1000)).toBe("upload")
  })

  it("corrects an entry that already uploaded and has a paperId", () => {
    expect(nextQueueAction(entry({ status: "uploaded", paperId: "p1" }), 1000)).toBe("correct")
  })

  it("stops retrying an entry older than 24h, and never drops it", () => {
    expect(nextQueueAction(entry({ createdAt: 0 }), DAY_MS + 1)).toBe("failed")
  })

  it("keeps an entry exactly at the 24h boundary", () => {
    expect(nextQueueAction(entry({ createdAt: 0 }), DAY_MS)).toBe("upload")
  })

  it("stops retrying an entry that has hit 5 attempts, and never drops it", () => {
    expect(nextQueueAction(entry({ attempts: 5 }), 1000)).toBe("failed")
  })

  it("keeps an entry at 4 attempts", () => {
    expect(nextQueueAction(entry({ attempts: 4 }), 1000)).toBe("upload")
  })

  it("age takes priority over an uploaded-but-stale entry", () => {
    expect(
      nextQueueAction({ ...entry({ status: "uploaded", paperId: "p1" }), createdAt: 0 }, DAY_MS + 1),
    ).toBe("failed")
  })

  it("has no action that deletes an entry", () => {
    const actions = [entry(), entry({ attempts: 99 }), entry({ status: "uploaded", paperId: "p1" })].flatMap((e) => [
      nextQueueAction(e, 1000),
      nextQueueAction(e, 30 * DAY_MS),
    ])
    expect(new Set(actions)).toEqual(new Set(["upload", "correct", "failed"]))
  })

  it("measures age from the student's own Try again, so a retried old paper is attempted", () => {
    const retried = entry({ createdAt: 0, retriedAt: 3 * DAY_MS })
    expect(nextQueueAction(retried, 3 * DAY_MS + 1000)).toBe("upload")
    expect(nextQueueAction(retried, 4 * DAY_MS + 1)).toBe("failed")
  })
})

describe("isFailedUpload", () => {
  it("is false for a paper still waiting its turn", () => {
    expect(isFailedUpload(entry({ attempts: 4 }), 1000)).toBe(false)
  })

  it("is true at the attempt cap or past the age limit", () => {
    expect(isFailedUpload(entry({ attempts: 5 }), 1000)).toBe(true)
    expect(isFailedUpload(entry({ createdAt: 0 }), DAY_MS + 1)).toBe(true)
  })
})

describe("an unsent paper expires", () => {
  const week = 7 * DAY_MS

  it("7 days after it was queued, whoever owns it, and not a moment before", () => {
    for (const ownerId of ["a", "b"]) {
      const owned = entry({ ownerId, createdAt: 1000 })
      expect(isExpiredUpload(owned, 1000 + week)).toBe(false)
      expect(isExpiredUpload(owned, 1000 + week + 1)).toBe(true)
    }
  })

  it("stays through the window after it has failed, so the student can still send it again", () => {
    const failed = entry({ ownerId: "a", createdAt: 0, attempts: 5 })
    expect(isFailedUpload(failed, 2 * DAY_MS)).toBe(true)
    expect(isExpiredUpload(failed, 6 * DAY_MS)).toBe(false)
  })

  it("counts the 7 days from the student's last Try again", () => {
    const retried = entry({ ownerId: "a", createdAt: 0, retriedAt: 5 * DAY_MS })
    expect(isExpiredUpload(retried, 8 * DAY_MS)).toBe(false)
    expect(isExpiredUpload(retried, 12 * DAY_MS)).toBe(false)
    expect(isExpiredUpload(retried, 12 * DAY_MS + 1)).toBe(true)
  })

  it("counts from whichever is later of queueing and Try again", () => {
    const odd = entry({ ownerId: "a", createdAt: 5 * DAY_MS, retriedAt: 1 * DAY_MS })
    expect(isExpiredUpload(odd, 12 * DAY_MS)).toBe(false)
    expect(isExpiredUpload(odd, 12 * DAY_MS + 1)).toBe(true)
  })

  it("still after 24h when no owner was ever recorded", () => {
    expect(isExpiredUpload(entry({ createdAt: 0 }), DAY_MS)).toBe(false)
    expect(isExpiredUpload(entry({ createdAt: 0 }), DAY_MS + 1)).toBe(true)
  })
})

const withStatus = (status: number) => Object.assign(new Error(`status ${status}`), { status })

describe("countsAsAttempt", () => {
  it("does not count a failure that never got a response", () => {
    expect(countsAsAttempt(new ApiError(0, "Failed to fetch"))).toBe(false)
    expect(countsAsAttempt(new TypeError("Failed to fetch"))).toBe(false)
    expect(countsAsAttempt(new Error("boom"))).toBe(false)
    expect(countsAsAttempt(undefined)).toBe(false)
  })

  it("does not count a 401: the sender was not signed in, the paper is fine", () => {
    expect(countsAsAttempt(new ApiError(401, "Not authenticated"))).toBe(false)
    expect(countsAsAttempt(withStatus(401))).toBe(false)
  })

  it("counts a real 4xx or 5xx answer from the server", () => {
    expect(countsAsAttempt(new ApiError(422, "Unreadable scan"))).toBe(true)
    expect(countsAsAttempt(new ApiError(500, "Internal Server Error"))).toBe(true)
    expect(countsAsAttempt(withStatus(500))).toBe(true)
  })
})
