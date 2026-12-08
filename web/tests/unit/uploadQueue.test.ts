import { readFileSync } from "node:fs"
import { resolve } from "node:path"
import type { UseStore } from "idb-keyval"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  drainUploadQueue,
  enqueueUpload,
  expireStaleUploads,
  listQueuedUploads,
  markUploaded,
  rearmFailedUploads,
  removeFailedUploads,
  removeQueued,
  removeUnsentUploads,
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

function baseEntry(id: string): Omit<QueuedUpload, "attempts" | "status"> & { ownerId: string } {
  return {
    id,
    ownerId: "a",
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

/**
 * A fake IndexedDB object store over `store`, so `expireStaleUploads` and `rearmFailedUploads` can be driven without
 * `indexedDB`. Requests run in the order they were made and the transaction completes only after
 * all of them have, as a real one does.
 */
function fakeObjectStore(store: UploadQueueAdapter) {
  const get = vi.fn((key: string) => request(store.get(key)))
  const transaction: { oncomplete?: () => void } = {}
  const pending: Array<Promise<unknown>> = []
  function request<T>(work: Promise<T>) {
    const result: { result?: T; onsuccess?: () => void } = {}
    pending.push(work.then((value) => {
      result.result = value
      result.onsuccess?.()
    }))
    return result
  }
  const useStore = vi.fn(async (mode: IDBTransactionMode, run: (objectStore: IDBObjectStore) => unknown) => {
    expect(mode).toBe("readwrite")
    const done = run({
      transaction,
      getAllKeys: () => request(store.keys()),
      get,
      delete: (key: string) => request(store.del(key)),
      put: (value: unknown, key: string) => request(store.set(key, value)),
    } as unknown as IDBObjectStore)
    for (const work of pending) await work
    transaction.oncomplete?.()
    return await done
  })
  return { useStore: useStore as unknown as UseStore, calls: useStore, get }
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

  it("sign-out removes only the confirmed owner's counted entries", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await enqueueUpload({ ...baseEntry("b"), ownerId: "b" }, store)
    await removeUnsentUploads("a", ["a", "b"], store)
    expect((await listQueuedUploads(store)).map(({ id }) => id)).toEqual(["b"])
  })

  it("sign-out leaves an owned paper that was not counted, such as one queued after the question opened", async () => {
    await enqueueUpload(baseEntry("counted"), store)
    await enqueueUpload(baseEntry("late"), store)
    await removeUnsentUploads("a", ["counted"], store)
    expect((await listQueuedUploads(store)).map(({ id }) => id)).toEqual(["late"])
  })

  it("removes the counted entries, leaving unrelated keys alone", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await enqueueUpload(baseEntry("b"), store)
    await store.set("unrelated-key", "keep-me")
    await removeUnsentUploads("a", ["a", "b", "ghost"], store)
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
      currentOwner: () => "a",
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
      currentOwner: () => "a",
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
    const result = await drainUploadQueue({ store, currentOwner: () => "a", upload: failWith(500), correct: async () => {} })
    expect(result).toEqual({ drained: [], failed: ["a"] })
    const [listed] = await listQueuedUploads(store)
    expect(listed.attempts).toBe(1)
    expect(listed.status).toBe("queued")
  })

  it("bumps attempts when the server answers 4xx", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await drainUploadQueue({ store, currentOwner: () => "a", upload: failWith(422), correct: async () => {} })
    expect((await listQueuedUploads(store))[0].attempts).toBe(1)
  })

  it("bumps attempts when the upload lands but correct answers 5xx", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await drainUploadQueue({
      currentOwner: () => "a",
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
      expect(await drainUploadQueue({ store, currentOwner: () => "a", upload, correct: async () => {} })).toEqual({ drained: [], failed: ["a"] })
    }
    expect((await listQueuedUploads(store))[0]).toMatchObject({ attempts: 0, status: "queued" })
  })

  it("does not count a status-0 failure", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await drainUploadQueue({ store, currentOwner: () => "a", upload: failWith(0), correct: async () => {} })
    expect((await listQueuedUploads(store))[0].attempts).toBe(0)
  })

  it("does not count a 401, the service worker's ordinary answer", async () => {
    await enqueueUpload(baseEntry("a"), store)
    for (let i = 0; i < 10; i++) {
      await drainUploadQueue({ store, currentOwner: () => "a", upload: failWith(401), correct: async () => {} })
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
      expect(await drainUploadQueue({ store, currentOwner: () => "a", upload, correct: async () => {}, online: () => false })).toEqual({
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
      currentOwner: () => "a",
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
      currentOwner: () => "a",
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
    await drainUploadQueue({ store, currentOwner: () => "a", upload: failWith(500), correct: async () => {} })
    expect((await listQueuedUploads(store))[0].attempts).toBe(5)

    let called = false
    const result = await drainUploadQueue({
      currentOwner: () => "a",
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

  it("drains only the current owner's entries and quarantines unowned legacy papers", async () => {
    await enqueueUpload({ ...baseEntry("mine"), ownerId: "a" }, store)
    await enqueueUpload({ ...baseEntry("other"), ownerId: "b" }, store)
    await store.set("lemely-upload:legacy", { ...baseEntry("legacy"), ownerId: undefined, attempts: 0, status: "queued" })
    const sent: string[] = []
    await drainUploadQueue({ store, currentOwner: () => "a", upload: async ({ id }) => { sent.push(id); return { paperId: id } }, correct: async () => {} })
    expect(sent).toEqual(["mine"])
    expect((await listQueuedUploads(store)).map(({ id }) => id).sort()).toEqual(["legacy", "other"])
  })

  it("does not start marking if accounts switch during upload", async () => {
    await enqueueUpload({ ...baseEntry("mine"), ownerId: "a" }, store)
    let owner = "a"
    const correct = vi.fn()
    await drainUploadQueue({ store, currentOwner: () => owner, upload: async () => { owner = "b"; return { paperId: "p" } }, correct })
    expect(correct).not.toHaveBeenCalled()
    expect(await listQueuedUploads(store)).toMatchObject([{ status: "uploaded", paperId: "p" }])
  })

  it("drains multiple independent entries", async () => {
    await enqueueUpload(baseEntry("a"), store)
    await enqueueUpload(baseEntry("b"), store)
    const result = await drainUploadQueue({
      currentOwner: () => "a",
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
    await rearmFailedUploads("a", now, fakeObjectStore(store).useStore)
    const byId = Object.fromEntries((await listQueuedUploads(store)).map((e) => [e.id, e]))
    expect(byId.capped).toMatchObject({ attempts: 0, retriedAt: now })
    expect(byId.old).toMatchObject({ attempts: 0, retriedAt: now })
    expect(byId.waiting).toMatchObject({ attempts: 2 })
    expect(byId.waiting.retriedAt).toBeUndefined()

    const result = await drainUploadQueue({
      currentOwner: () => "a",
      store,
      upload: async (entry) => ({ paperId: `paper-${entry.id}` }),
      correct: async () => {},
    })
    expect(result.drained.sort()).toEqual(["capped", "old", "waiting"])
  })

  it("Try again checks each paper and rewrites it in one read-write transaction, so a Remove cannot be undone", async () => {
    const now = Date.now()
    const fake = fakeObjectStore(store)
    await rearmFailedUploads("a", now, fake.useStore)
    expect(fake.calls).toHaveBeenCalledTimes(1)
    // Every write is of an entry read inside that transaction, and only of a failed one.
    expect(fake.get).toHaveBeenCalledWith("lemely-upload:capped")
    expect(fake.get).toHaveBeenCalledWith("lemely-upload:old")
    expect(await store.get("lemely-upload:waiting")).toMatchObject({ attempts: 2 })
  })

  it("Remove deletes only the papers the screen showed as failed: one that crossed 24h since is kept", async () => {
    const shown = ["capped", "old"]
    const confirmTime = Date.now() + DAY_MS + 1
    const waiting = (await listQueuedUploads(store)).find((entry) => entry.id === "waiting")!
    expect(confirmTime - waiting.createdAt).toBeGreaterThan(DAY_MS)
    await removeFailedUploads("a", shown, confirmTime, store)
    expect((await listQueuedUploads(store)).map((e) => e.id)).toEqual(["waiting"])
  })

  it("Remove keeps a shown paper that is no longer failed, such as one sent again from another tab", async () => {
    const now = Date.now()
    await rearmFailedUploads("a", now, fakeObjectStore(store).useStore)
    await removeFailedUploads("a", ["capped", "old"], now, store)
    expect((await listQueuedUploads(store)).map((e) => e.id).sort()).toEqual(["capped", "old", "waiting"])
  })

  it("Try again and Remove never touch another student's failed paper", async () => {
    await store.set("lemely-upload:theirs", { ...baseEntry("theirs"), ownerId: "b", attempts: 5, status: "queued" })
    const now = Date.now()
    await rearmFailedUploads("a", now, fakeObjectStore(store).useStore)
    await removeFailedUploads("a", ["theirs"], now, store)
    const [theirs] = (await listQueuedUploads(store)).filter((e) => e.id === "theirs")
    expect(theirs).toMatchObject({ ownerId: "b", attempts: 5 })
    expect(theirs.retriedAt).toBeUndefined()
  })
})

describe("papers saved before owners were recorded", () => {
  let store: UploadQueueAdapter
  const legacy = (id: string, createdAt = Date.now()) =>
    store.set(`lemely-upload:${id}`, { ...baseEntry(id), ownerId: undefined, createdAt, attempts: 0, status: "queued" })

  beforeEach(async () => {
    store = memoryStore()
    await legacy("legacy")
  })

  const drainAs = (owner: string) => {
    const sent: string[] = []
    return drainUploadQueue({
      store,
      currentOwner: () => owner,
      upload: async ({ id }) => {
        sent.push(id)
        return { paperId: id }
      },
      correct: async () => {},
    }).then(() => sent)
  }

  it("is never sent on its own, whoever is signed in", async () => {
    expect(await drainAs("a")).toEqual([])
    expect(await drainAs("b")).toEqual([])
    expect((await listQueuedUploads(store)).map((e) => e.id)).toEqual(["legacy"])
  })

  it("deletes only expired ownerless scans in a single read-write transaction", async () => {
    const day = 24 * 60 * 60 * 1000
    const now = Date.now()
    await legacy("expired", now - day - 1)
    await legacy("at-limit", now - day)
    await enqueueUpload({ ...baseEntry("owned-in-window"), ownerId: "b", createdAt: now - 6 * day }, store)
    await store.set("other-cache", { createdAt: now - 10 * day })
    const fake = fakeObjectStore(store)
    const before = (await listQueuedUploads(store)).filter(({ id }) => id !== "expired")

    await expireStaleUploads(now, fake.useStore)

    expect(fake.calls).toHaveBeenCalledTimes(1)
    expect(fake.get).not.toHaveBeenCalledWith("other-cache")
    expect(await store.get("other-cache")).toEqual({ createdAt: now - 10 * day })
    expect(await listQueuedUploads(store)).toEqual(before)
    expect(await drainAs("a")).toEqual([])
    expect(await drainAs("b")).toEqual([])
  })

  it("Try again and Remove cannot reach it", async () => {
    const now = Date.now()
    await rearmFailedUploads("a", now, fakeObjectStore(store).useStore)
    await removeFailedUploads("a", ["legacy"], now, store)
    const [entry] = await listQueuedUploads(store)
    expect(entry).toMatchObject({ id: "legacy", attempts: 0 })
    expect(entry.ownerId).toBeUndefined()
    expect(entry.retriedAt).toBeUndefined()
  })

  it("is left alone by a sign-out", async () => {
    await removeUnsentUploads("a", ["legacy"], store)
    expect((await listQueuedUploads(store)).map((e) => e.id)).toEqual(["legacy"])
  })

  it("renders directly, without reading session ownership or waiting on legacy storage", () => {
    const main = readFileSync(resolve(__dirname, "../../src/main.tsx"), "utf8")
    expect(main).toMatch(/^createRoot\(.*\)\.render\(/m)
    expect(main).not.toContain("getSession")
    expect(main).toMatch(/^void expireStaleUploads\(Date\.now\(\)\)\.catch\(/m)
  })
})

describe("an owned paper that was never sent", () => {
  const day = 24 * 60 * 60 * 1000
  let store: UploadQueueAdapter
  const now = Date.now()
  const owned = (id: string, ownerId: string, extra: Partial<QueuedUpload> = {}) =>
    store.set(`lemely-upload:${id}`, { ...baseEntry(id), ownerId, attempts: 0, status: "queued", ...extra })
  const remaining = async () => (await listQueuedUploads(store)).map(({ id }) => id).sort()

  beforeEach(() => {
    store = memoryStore()
  })

  it("is deleted 7 days after it was queued, for any owner, in the same single transaction", async () => {
    await owned("a-old", "a", { createdAt: now - 7 * day - 1 })
    await owned("b-old", "b", { createdAt: now - 30 * day, attempts: 5 })
    await owned("a-uploaded", "a", { createdAt: now - 8 * day, status: "uploaded", paperId: "p1" })
    await owned("a-at-limit", "a", { createdAt: now - 7 * day })
    await owned("b-in-window", "b", { createdAt: now - 6 * day })
    await owned("a-new", "a", { createdAt: now })
    await store.set("other-cache", { createdAt: now - 30 * day })
    const fake = fakeObjectStore(store)

    await expireStaleUploads(now, fake.useStore)

    expect(fake.calls).toHaveBeenCalledTimes(1)
    expect(await remaining()).toEqual(["a-at-limit", "a-new", "b-in-window"])
    expect(await store.get("other-cache")).toEqual({ createdAt: now - 30 * day })
  })

  it("is counted from the student's last Try again", async () => {
    await owned("a-retried-recently", "a", { createdAt: now - 20 * day, retriedAt: now - 2 * day })
    await owned("a-retried-long-ago", "a", { createdAt: now - 20 * day, retriedAt: now - 8 * day })
    await expireStaleUploads(now, fakeObjectStore(store).useStore)
    expect(await remaining()).toEqual(["a-retried-recently"])
  })

  it("is never deleted inside the window just for having failed", async () => {
    await owned("a-capped", "a", { createdAt: now - 3 * day, attempts: 5 })
    await owned("a-late", "a", { createdAt: now - 3 * day })
    await expireStaleUploads(now, fakeObjectStore(store).useStore)
    expect(await remaining()).toEqual(["a-capped", "a-late"])
  })
})
