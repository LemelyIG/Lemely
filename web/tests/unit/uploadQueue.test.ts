import { beforeEach, describe, expect, it } from "vitest"
import {
  clearUploadQueue,
  drainUploadQueue,
  enqueueUpload,
  listQueuedUploads,
  markUploaded,
  rearmFailedUploads,
  removeFailedUploads,
  removeQueued,
  type QueuedUpload,
  type UploadQueueAdapter,
} from "@/lib/offline/uploadQueue"

/**
 * Task 10 (B6b). Exercises the store against an injected in-memory
 * `idb-keyval`-shaped adapter — `uploadQueue.ts` takes `{ get, set, del,
 * keys }` with the real `idb-keyval` as its default, so nothing here touches
 * `indexedDB` at all (this suite runs under vitest's node environment, no
 * jsdom — see `vitest.config.ts`).
 */
function memoryStore(): UploadQueueAdapter {
  const backing = new Map<string, unknown>()
  return {
    get: async <T>(key: string) => backing.get(key) as T | undefined,
    set: async <T>(key: string, value: T) => {
      backing.set(key, value)
    },
    del: async (key: string) => {
      backing.delete(key)
    },
    keys: async () => [...backing.keys()],
  }
}

function baseEntry(id: string): Omit<QueuedUpload, "attempts" | "status"> {
  return {
    id,
    idempotencyKey: `key-${id}`,
    scan: new Blob(["scan-bytes"]),
    scanName: "scan.pdf",
    markScheme: null,
    createdAt: Date.now(),
  }
}

const withStatus = (status: number) => Object.assign(new Error(`status ${status}`), { status })
const failWith = (status: number) => async (): Promise<{ paperId: string }> => {
  throw withStatus(status)
}

describe("uploadQueue store", () => {
  let store: UploadQueueAdapter

  beforeEach(() => {
    store = memoryStore()
  })

  it("enqueues an entry with attempts 0 and status queued", async () => {
    const entry = baseEntry("a")
    await enqueueUpload(entry, store)
    const listed = await listQueuedUploads(store)
    expect(listed).toEqual([{ ...entry, attempts: 0, status: "queued" }])
  })

  it("lists multiple entries", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await enqueueUpload(baseEntry("b"), store)
    const listed = await listQueuedUploads(store)
    expect(listed.map((e) => e.id).sort()).toEqual(["a", "b"])
  })

  it("marks an entry uploaded with its paperId", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await markUploaded("a", "paper-1", store)
    const [listed] = await listQueuedUploads(store)
    expect(listed).toMatchObject({ status: "uploaded", paperId: "paper-1" })
  })

  it("marking an absent entry uploaded is a no-op", async () => {
    await markUploaded("ghost", "paper-1", store)
    expect(await listQueuedUploads(store)).toEqual([])
  })

  it("removes a queued entry", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await removeQueued("a", store)
    expect(await listQueuedUploads(store)).toEqual([])
  })

  it("clears every queued entry, leaving unrelated keys alone", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await enqueueUpload(baseEntry("b"), store)
    await store.set("unrelated-key", "keep-me")
    await clearUploadQueue(store)
    expect(await listQueuedUploads(store)).toEqual([])
    expect(await store.get("unrelated-key")).toBe("keep-me")
  })
})

describe("drainUploadQueue", () => {
  let store: UploadQueueAdapter

  beforeEach(() => {
    store = memoryStore()
  })

  it("uploads a queued entry, corrects it, then removes it", async () => {
    await enqueueUpload(baseEntry("a"), store)
    const uploaded: string[] = []
    const corrected: string[] = []
    const result = await drainUploadQueue({
      store,
      upload: async (entry) => {
        uploaded.push(entry.id)
        return { paperId: "paper-a" }
      },
      correct: async (paperId) => {
        corrected.push(paperId)
      },
    })
    expect(uploaded).toEqual(["a"])
    expect(corrected).toEqual(["paper-a"])
    expect(result).toEqual({ drained: ["a"], failed: [] })
    expect(await listQueuedUploads(store)).toEqual([])
  })

  it("resumes an entry that already uploaded by calling correct only", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await markUploaded("a", "paper-a", store)
    const uploadCalls: string[] = []
    const result = await drainUploadQueue({
      store,
      upload: async (entry) => {
        uploadCalls.push(entry.id)
        return { paperId: "should-not-happen" }
      },
      correct: async () => {},
    })
    expect(uploadCalls).toEqual([])
    expect(result.drained).toEqual(["a"])
  })

  it("bumps attempts and keeps the entry queued when the server answers 5xx", async () => {
    await enqueueUpload(baseEntry("a"), store)
    const result = await drainUploadQueue({ store, upload: failWith(500), correct: async () => {} })
    expect(result).toEqual({ drained: [], failed: ["a"] })
    const [listed] = await listQueuedUploads(store)
    expect(listed.attempts).toBe(1)
    expect(listed.status).toBe("queued")
  })

  it("bumps attempts when the server answers 4xx", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await drainUploadQueue({ store, upload: failWith(422), correct: async () => {} })
    expect((await listQueuedUploads(store))[0].attempts).toBe(1)
  })

  it("bumps attempts when the upload lands but correct answers 5xx", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await drainUploadQueue({
      store,
      upload: async () => ({ paperId: "paper-a" }),
      correct: async () => {
        throw withStatus(500)
      },
    })
    expect((await listQueuedUploads(store))[0]).toMatchObject({ attempts: 1, status: "uploaded", paperId: "paper-a" })
  })

  it("does not count a failure with no response (a dropped connection)", async () => {
    await enqueueUpload(baseEntry("a"), store)
    const upload = async () => {
      throw new TypeError("Failed to fetch")
    }
    for (let i = 0; i < 10; i++) {
      expect(await drainUploadQueue({ store, upload, correct: async () => {} })).toEqual({ drained: [], failed: ["a"] })
    }
    expect((await listQueuedUploads(store))[0]).toMatchObject({ attempts: 0, status: "queued" })
  })

  it("does not count a status-0 failure", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await drainUploadQueue({ store, upload: failWith(0), correct: async () => {} })
    expect((await listQueuedUploads(store))[0].attempts).toBe(0)
  })

  it("does not count a 401, the service worker's ordinary answer", async () => {
    await enqueueUpload(baseEntry("a"), store)
    for (let i = 0; i < 10; i++) {
      await drainUploadQueue({ store, upload: failWith(401), correct: async () => {} })
    }
    expect((await listQueuedUploads(store))[0]).toMatchObject({ attempts: 0, status: "queued" })
  })

  it("does not drain at all while offline: ten drains leave the paper untouched", async () => {
    await enqueueUpload(baseEntry("a"), store)
    let calls = 0
    const upload = async () => {
      calls += 1
      throw withStatus(500)
    }
    for (let i = 0; i < 10; i++) {
      expect(await drainUploadQueue({ store, upload, correct: async () => {}, online: () => false })).toEqual({
        drained: [],
        failed: [],
      })
    }
    expect(calls).toBe(0)
    expect((await listQueuedUploads(store))[0]).toMatchObject({ attempts: 0, status: "queued" })
  })

  it("does not count a failure when the connection dropped during the attempt", async () => {
    await enqueueUpload(baseEntry("a"), store)
    let online = true
    await drainUploadQueue({
      store,
      online: () => online,
      upload: async () => {
        online = false
        throw withStatus(502)
      },
      correct: async () => {},
    })
    expect((await listQueuedUploads(store))[0].attempts).toBe(0)
  })

  it("keeps an entry older than 24h, without attempting it", async () => {
    await enqueueUpload({ ...baseEntry("a"), createdAt: 0 }, store)
    let called = false
    const now = 25 * 60 * 60 * 1000
    const originalNow = Date.now
    Date.now = () => now
    try {
      const result = await drainUploadQueue({
        store,
        upload: async () => {
          called = true
          return { paperId: "x" }
        },
        correct: async () => {},
      })
      expect(called).toBe(false)
      expect(result).toEqual({ drained: [], failed: [] })
    } finally {
      Date.now = originalNow
    }
    expect((await listQueuedUploads(store)).map((e) => e.id)).toEqual(["a"])
  })

  it("keeps an entry that reaches 5 attempts and stops retrying it", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await store.set("lemely-upload:a", { ...baseEntry("a"), attempts: 4, status: "queued" })
    await drainUploadQueue({ store, upload: failWith(500), correct: async () => {} })
    expect((await listQueuedUploads(store))[0].attempts).toBe(5)

    let called = false
    const result = await drainUploadQueue({
      store,
      upload: async () => {
        called = true
        return { paperId: "x" }
      },
      correct: async () => {},
    })
    expect(called).toBe(false)
    expect(result).toEqual({ drained: [], failed: [] })
    const [kept] = await listQueuedUploads(store)
    expect(kept).toMatchObject({ id: "a", attempts: 5 })
    expect(kept.scan).toBeInstanceOf(Blob)
  })

  it("drains multiple independent entries", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await enqueueUpload(baseEntry("b"), store)
    const result = await drainUploadQueue({
      store,
      upload: async (entry) => ({ paperId: `paper-${entry.id}` }),
      correct: async () => {},
    })
    expect(result.drained.sort()).toEqual(["a", "b"])
    expect(await listQueuedUploads(store)).toEqual([])
  })
})

describe("failed uploads: the student's own Try again and Remove", () => {
  let store: UploadQueueAdapter
  const DAY_MS = 24 * 60 * 60 * 1000

  beforeEach(async () => {
    store = memoryStore()
    const now = Date.now()
    await store.set("lemely-upload:capped", { ...baseEntry("capped"), attempts: 5, status: "queued" })
    await store.set("lemely-upload:old", { ...baseEntry("old"), createdAt: now - 2 * DAY_MS, attempts: 0, status: "queued" })
    await store.set("lemely-upload:waiting", { ...baseEntry("waiting"), attempts: 2, status: "queued" })
  })

  it("Try again re-arms only the failed entries, and the next drain sends them", async () => {
    const now = Date.now()
    await rearmFailedUploads(now, store)
    const byId = Object.fromEntries((await listQueuedUploads(store)).map((e) => [e.id, e]))
    expect(byId.capped).toMatchObject({ attempts: 0, retriedAt: now })
    expect(byId.old).toMatchObject({ attempts: 0, retriedAt: now })
    expect(byId.waiting).toMatchObject({ attempts: 2 })
    expect(byId.waiting.retriedAt).toBeUndefined()

    const result = await drainUploadQueue({
      store,
      upload: async (entry) => ({ paperId: `paper-${entry.id}` }),
      correct: async () => {},
    })
    expect(result.drained.sort()).toEqual(["capped", "old", "waiting"])
  })

  it("Remove deletes only the failed entries", async () => {
    await removeFailedUploads(Date.now(), store)
    expect((await listQueuedUploads(store)).map((e) => e.id)).toEqual(["waiting"])
  })
})
