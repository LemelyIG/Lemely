import { createElement as h, type ReactElement } from "react"
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"
import { installFakeDom, mount, type Mounted } from "./support/fakeDom"

/*
 * Queued papers are owner-bound and outlive every session end the student did
 * not choose: expiry, a refused refresh, a stranded session, the access cut-off
 * and a device revoke all go through `endSession`, so they are driven here over
 * the real storage, the real queue (in-memory IndexedDB) and the real
 * `AuthProvider`/`useRevokeDevice`. Only a deliberate sign-out deletes papers,
 * and only the ones the student agreed to lose. Another student's papers on a
 * shared device are never touched by someone else's session end.
 */

const dom = installFakeDom()
Object.assign(dom.document.documentElement, { dataset: {} })
afterAll(() => dom.restore())

const idb = vi.hoisted(() => new Map<string, unknown>())
vi.mock("idb-keyval", () => ({
  get: async (key: string) => idb.get(key),
  set: async (key: string, value: unknown) => {
    idb.set(key, value)
  },
  del: async (key: string) => {
    idb.delete(key)
  },
  keys: async () => [...idb.keys()],
}))
vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))

const { act } = await import("react")

const sessionOf = (userId: string) => ({
  accessToken: `header.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.${userId}`,
  refreshToken: `${userId}-refresh`,
  userId,
  role: "student",
})
const paper = (id: string, ownerId: string) => ({
  id,
  ownerId,
  idempotencyKey: `key-${id}`,
  scan: new Blob(["scan"]),
  scanName: "scan.pdf",
  markScheme: null,
  createdAt: Date.now(),
})
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

let storage: typeof import("@/lib/auth/storage")
let queue: typeof import("@/lib/offline/uploadQueue")
let view: Mounted | null = null
let auth: ReturnType<(typeof import("@/lib/auth/AuthContext"))["useAuth"]>
let revoke: ReturnType<(typeof import("@/lib/hooks/useDeviceApi"))["useRevokeDevice"]>
/** `METHOD url` of every fetch, in order. */
let calls: string[]

const ids = async () => (await queue.listQueuedUploads()).map((entry) => entry.id).sort()

beforeEach(async () => {
  idb.clear()
  calls = []
  stubHost("lemelyig.com")
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    calls.push(`${init.method ?? "GET"} ${url}`)
    if (url.endsWith("/auth/refresh")) return Promise.resolve(json(401, { detail: "Refresh token rejected" }))
    if (init.method === "DELETE") return Promise.resolve(json(200, { removed: true, wasCurrent: true }))
    return Promise.resolve(json(401, { detail: "Invalid access token: Signature has expired" }))
  })
  storage = await import("@/lib/auth/storage")
  queue = await import("@/lib/offline/uploadQueue")
  // Two students' papers on one shared device, each bound to its owner.
  await queue.enqueueUpload(paper("a-paper", "a"))
  await queue.enqueueUpload(paper("b-paper", "b"))
})

afterEach(async () => {
  await view?.unmount()
  view = null
  vi.unstubAllGlobals()
})

async function show(): Promise<void> {
  const authContext = await import("@/lib/auth/AuthContext")
  const { useRevokeDevice } = await import("@/lib/hooks/useDeviceApi")
  const { queryClientFor } = await import("@/lib/queryClient")
  const { QueryClientProvider } = await import("@tanstack/react-query")
  function Probe(): ReactElement | null {
    auth = authContext.useAuth()
    revoke = useRevokeDevice()
    return null
  }
  view = await mount(
    dom,
    h(QueryClientProvider, { client: queryClientFor(null), children: h(authContext.AuthProvider, { children: h(Probe) }) }),
  )
}

describe("a session that ends on its own keeps every student's papers", () => {
  beforeEach(() => storage.setSession(sessionOf("a")))

  it("expiry, a stranded session and the access cut-off (endSession)", async () => {
    await storage.endSession()
    expect(storage.getSession()).toBeNull()
    expect(await ids()).toEqual(["a-paper", "b-paper"])
  })

  it("a refused refresh", async () => {
    const { request } = await import("@/lib/api")
    await expect(request("/me/profile")).rejects.toMatchObject({ status: 401 })
    await vi.waitFor(() => expect(storage.getSession()).toBeNull())
    expect(calls).toContain("POST /api/auth/refresh")
    expect(await ids()).toEqual(["a-paper", "b-paper"])
  })

  it("a device revoke that turns out to be this device, unless the student confirmed", async () => {
    await show()
    await act(async () => {
      await revoke.mutateAsync("this")
    })
    expect(storage.getSession()).toBeNull()
    expect(await ids()).toEqual(["a-paper", "b-paper"])
  })
})

describe("a stale device list", () => {
  it("a row the list showed as another device, which the server says was this one, ends the session and keeps every paper", async () => {
    storage.setSession(sessionOf("a"))
    await show()
    // DeviceSettings sends a non-current row straight to `revoke.mutate`, with no question.
    const { queryClientFor } = await import("@/lib/queryClient")
    queryClientFor(null).setQueryData(["me", "devices"], {
      maxDevices: 3,
      devices: [
        { deviceId: "this", label: null, userAgent: null, lastActiveAt: "2026-11-30T00:00:00Z", isCurrent: false },
        { deviceId: "phone", label: null, userAgent: null, lastActiveAt: "2026-11-29T00:00:00Z", isCurrent: true },
      ],
    })
    await act(async () => {
      await revoke.mutateAsync("this")
    })
    expect(calls.filter((call) => call.startsWith("DELETE"))).toHaveLength(1)
    expect(storage.getSession()).toBeNull()
    expect(auth.signOutPrompt).toBeNull()
    expect(await ids()).toEqual(["a-paper", "b-paper"])
  })
})

describe("a deliberate sign-out", () => {
  const answerPrompt = (signOut: boolean) =>
    act(async () => {
      auth.signOutPrompt?.answer(signOut)
    })

  it("removes only the confirmed papers, and resolves true, though the revoke ended the session first", async () => {
    storage.setSession(sessionOf("a"))
    await show()
    let leaving: Promise<boolean> = Promise.resolve(false)
    await act(async () => {
      leaving = auth.logout(async () => {
        await revoke.mutateAsync("this")
      })
    })
    await vi.waitFor(() => expect(auth.signOutPrompt).toMatchObject({ count: 1, open: true }))
    // Asked before anything was revoked.
    expect(calls.filter((call) => call.startsWith("DELETE"))).toEqual([])
    await answerPrompt(true)
    await act(async () => {
      expect(await leaving).toBe(true)
    })
    expect(calls.filter((call) => call.startsWith("DELETE"))).toHaveLength(1)
    expect(storage.getSession()).toBeNull()
    expect(await ids()).toEqual(["b-paper"])
  })

  it("never deletes the other student's papers when a student with none signs out", async () => {
    storage.setSession(sessionOf("c"))
    await show()
    await act(async () => {
      expect(await auth.logout()).toBe(true)
    })
    expect(storage.getSession()).toBeNull()
    expect(auth.signOutPrompt).toBeNull()
    expect(await ids()).toEqual(["a-paper", "b-paper"])
  })
})
