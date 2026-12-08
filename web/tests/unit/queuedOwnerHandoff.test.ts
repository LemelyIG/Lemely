import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

/*
 * I1 (task 14 re-review 2): the owner of a queued paper travels from the queue
 * entry to the request that sends it, and the request refuses to leave on any
 * other student's token.
 *
 * Nothing between the queue and the network is replaced here. `drainOnce`, the
 * real `drainUploadQueue`, the real `uploadScan` / `runCorrection` and the real
 * `lib/api.ts` all run; only the boundaries are faked: IndexedDB
 * (`idb-keyval`, as an in-memory map), `localStorage`, `fetch` and
 * `XMLHttpRequest`. That is what lets a test see a hand-off that is dropped at
 * any of the five hops (hook upload, hook marking, `uploadScan`,
 * `uploadWithProgress`, `runCorrection`), which `drainOnce.test.ts` cannot: it
 * replaces `uploadScan` and `runCorrection` with mocks.
 *
 * The account change is made where a real one can land that the drain's own
 * owner checks do not see. The drain checks the owner, then calls out; if the
 * token has expired the call first refreshes it over the network. Another tab
 * signing a different student in just as that refresh lands is the gap, and
 * `localStorage`'s `setItem` is the one place a test can reach into it
 * deterministically (`switchWhenRefreshLands`).
 */

const idb = vi.hoisted(() => ({ rows: new Map<string, unknown>() }))
vi.mock("idb-keyval", () => ({
  get: async (key: string) => idb.rows.get(key),
  set: async (key: string, value: unknown) => {
    idb.rows.set(key, structuredClone(value))
  },
  del: async (key: string) => {
    idb.rows.delete(key)
  },
  keys: async () => [...idb.rows.keys()],
}))
vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))

import { setSession } from "@/lib/auth/storage"
import { enqueueUpload, listQueuedUploads, markUploaded, type QueuedUpload } from "@/lib/offline/uploadQueue"
import { drainOnce } from "@/lib/offline/useUploadQueue"

function encode(payload: Record<string, unknown>): string {
  return `header.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.signature`
}

const tokenFor = (label: string, secondsFromNow = 3600): string =>
  encode({ exp: Math.floor(Date.now() / 1000) + secondsFromNow, sub: label })

const signIn = (userId: string, accessToken: string): void =>
  setSession({ accessToken, refreshToken: `refresh-${userId}`, userId, role: "student" })

interface SentUpload {
  url: string
  headers: Record<string, string>
  body: FormData
}

/** A scripted `XMLHttpRequest` that answers every upload at once, so a request
 * that should not have left shows up as a count, not as a hung test. */
class FakeXHR {
  static sent: SentUpload[] = []
  readonly upload = { onprogress: null, onload: null }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null
  status = 0
  statusText = ""
  responseText = ""
  private url = ""
  private readonly headers: Record<string, string> = {}
  open(_method: string, url: string): void {
    this.url = url
  }
  setRequestHeader(key: string, value: string): void {
    this.headers[key] = value
  }
  getResponseHeader(): string | null {
    return null
  }
  abort(): void {
    this.onabort?.()
  }
  send(body: FormData): void {
    FakeXHR.sent.push({ url: this.url, headers: { ...this.headers }, body })
    queueMicrotask(() => {
      this.status = 200
      this.responseText = JSON.stringify({ paperId: "paper-1" })
      this.onload?.()
    })
  }
}

let fetchMock: ReturnType<typeof vi.fn>
let refreshAnswer: () => Response
let afterWrite: ((raw: string) => void) | null = null

const json = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })

const paths = (): string[] => fetchMock.mock.calls.map((call) => String(call[0]))
const authorizationOf = (callIndex: number): unknown =>
  (fetchMock.mock.calls[callIndex]?.[1] as { headers?: Record<string, string> } | undefined)?.headers?.Authorization

/** The student `to` signs in, in another tab, the instant the refresh writes the renewed session. */
function switchWhenRefreshLands(renewedToken: string, to: { userId: string; accessToken: string }): void {
  afterWrite = (raw) => {
    if (!raw.includes(renewedToken)) return
    afterWrite = null
    signIn(to.userId, to.accessToken)
  }
}

function queuedEntry(overrides: Partial<QueuedUpload> = {}): Omit<QueuedUpload, "attempts" | "status"> & { ownerId: string } {
  return {
    ownerId: "a",
    id: "entry-1",
    idempotencyKey: "key-1",
    scan: new Blob(["scan-bytes"], { type: "image/jpeg" }),
    scanName: "scan.jpg",
    markScheme: null,
    createdAt: Date.now(),
    ...overrides,
  } as Omit<QueuedUpload, "attempts" | "status"> & { ownerId: string }
}

beforeEach(() => {
  idb.rows.clear()
  FakeXHR.sent = []
  afterWrite = null
  const store = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => {
      store.set(key, value)
      afterWrite?.(value)
    },
    removeItem: (key: string) => {
      store.delete(key)
    },
  })
  vi.stubGlobal("XMLHttpRequest", FakeXHR as unknown as typeof XMLHttpRequest)
  refreshAnswer = () => json(401, {})
  fetchMock = vi.fn((url: string) => {
    if (String(url).endsWith("/auth/refresh")) return Promise.resolve(refreshAnswer())
    if (String(url).endsWith("/student/correct")) {
      return Promise.resolve(new Response('data: {"type":"log","message":"started"}\n\n', { status: 200 }))
    }
    return Promise.resolve(json(500, {}))
  })
  vi.stubGlobal("fetch", fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function onlyEntry(): Promise<QueuedUpload> {
  const all = await listQueuedUploads()
  expect(all).toHaveLength(1)
  return all[0] as QueuedUpload
}

describe("a queued paper reaches the network as its owner", () => {
  it("uploads and then marks on the owner's own token, and leaves the queue", async () => {
    const token = tokenFor("a-1")
    signIn("a", token)
    await enqueueUpload(queuedEntry())

    await drainOnce()

    expect(FakeXHR.sent).toHaveLength(1)
    expect(FakeXHR.sent[0]?.url).toBe("/api/student/uploads")
    expect(FakeXHR.sent[0]?.headers.Authorization).toBe(`Bearer ${token}`)
    expect(FakeXHR.sent[0]?.headers["Idempotency-Key"]).toBe("key-1")
    expect(paths()).toEqual(["/api/student/correct"])
    expect(authorizationOf(0)).toBe(`Bearer ${token}`)
    expect(await listQueuedUploads()).toEqual([])
  })
})

describe("an account change while a queued upload is being prepared", () => {
  it("sends nothing and keeps the paper, uncounted, for its owner", async () => {
    const renewed = tokenFor("a-2")
    signIn("a", tokenFor("a-1", -3600)) // expired, so sending begins with a refresh
    refreshAnswer = () => json(200, { accessToken: renewed, refreshToken: "refresh-a", userId: "a", role: "student" })
    switchWhenRefreshLands(renewed, { userId: "b", accessToken: tokenFor("b-1") })
    await enqueueUpload(queuedEntry())

    await drainOnce()

    expect(FakeXHR.sent).toEqual([])
    expect(paths()).toEqual(["/api/auth/refresh"])
    expect(await onlyEntry()).toMatchObject({ ownerId: "a", status: "queued", attempts: 0 })
  })
})

describe("an account change while a queued paper's marking is being prepared", () => {
  it("sends nothing and keeps the uploaded paper, uncounted, for its owner", async () => {
    const renewed = tokenFor("a-2")
    signIn("a", tokenFor("a-1", -3600))
    refreshAnswer = () => json(200, { accessToken: renewed, refreshToken: "refresh-a", userId: "a", role: "student" })
    switchWhenRefreshLands(renewed, { userId: "b", accessToken: tokenFor("b-1") })
    await enqueueUpload(queuedEntry())
    await markUploaded("entry-1", "paper-1")

    await drainOnce()

    expect(FakeXHR.sent).toEqual([])
    expect(paths()).toEqual(["/api/auth/refresh"])
    expect(await onlyEntry()).toMatchObject({ ownerId: "a", status: "uploaded", paperId: "paper-1", attempts: 0 })
  })

  it("marks on the owner's renewed token when nobody else signed in", async () => {
    const renewed = tokenFor("a-2")
    signIn("a", tokenFor("a-1", -3600))
    refreshAnswer = () => json(200, { accessToken: renewed, refreshToken: "refresh-a", userId: "a", role: "student" })
    await enqueueUpload(queuedEntry())
    await markUploaded("entry-1", "paper-1")

    await drainOnce()

    expect(paths()).toEqual(["/api/auth/refresh", "/api/student/correct"])
    expect(authorizationOf(1)).toBe(`Bearer ${renewed}`)
    expect(await listQueuedUploads()).toEqual([])
  })
})
