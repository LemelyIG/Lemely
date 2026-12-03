import { createElement as h, type ReactElement } from "react"
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"
import { installFakeDom, mount, type Mounted } from "./support/fakeDom"

/*
 * Security (H1, final web review): signing out the device in use. The hook owns
 * the sign-out, so a remount, an unmount or a refetch answering 401 cannot drop
 * it; on the admin host it ends both environments, and it never ends an account
 * signed in after it began. A deliberate sign-out is not an expiry, so it lands
 * on the sign-in, not on "your session ended".
 */

const dom = installFakeDom()
Object.assign(dom.document.documentElement, { dataset: {} })
afterAll(() => dom.restore())

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({
  clearUploadQueue: () => Promise.resolve(),
  clearAllUploads: () => Promise.resolve(),
}))

const { act } = await import("react")

const sessionOf = (userId: string) => ({
  accessToken: `header.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.${userId}`,
  refreshToken: `${userId}-refresh`,
  userId,
  role: "platform_admin",
})
const DEVICES = {
  maxDevices: 3,
  devices: [
    { deviceId: "this", label: null, userAgent: null, lastActiveAt: "2026-11-30T00:00:00Z", isCurrent: true },
    { deviceId: "phone", label: null, userAgent: null, lastActiveAt: "2026-11-29T00:00:00Z", isCurrent: false },
  ],
}
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

let host: StubbedHost
let storage: typeof import("@/lib/auth/storage")
let storageListeners: ((event: Partial<StorageEvent>) => void)[]
let view: Mounted | null = null
/** `METHOD url`, plus ` signed` when it carried a token, of every fetch in order. */
let calls: string[]
/** Once true, the server has revoked this device: its token and refresh token are refused. */
let revoked: boolean
let answerDelete: (answer: Response | Error) => void
let revoke: ReturnType<(typeof import("@/lib/hooks/useDeviceApi"))["useRevokeDevice"]>
let devicesLoaded: boolean

async function onHost(hostname: string): Promise<void> {
  host = stubHost(hostname)
  storageListeners = []
  calls = []
  revoked = false
  devicesLoaded = false
  Object.assign(window, {
    addEventListener: (type: string, fn: (event: Partial<StorageEvent>) => void) => {
      if (type === "storage") storageListeners.push(fn)
    },
  })
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET"
    const signed = (init.headers as Record<string, string> | undefined)?.Authorization !== undefined
    calls.push(`${method} ${url}${signed ? " signed" : ""}`)
    if (url.endsWith("/auth/refresh")) return Promise.resolve(json(401, { detail: "Device signed out" }))
    if (method === "DELETE") {
      return new Promise<Response>((resolve, reject) => {
        answerDelete = (answer) => (answer instanceof Error ? reject(answer) : resolve(answer))
      })
    }
    return Promise.resolve(revoked ? json(401, { detail: "Device signed out" }) : json(200, DEVICES))
  })
  storage = await import("@/lib/auth/storage")
}

async function show(): Promise<void> {
  const auth = await import("@/lib/auth/AuthContext")
  const { useDevices, useRevokeDevice } = await import("@/lib/hooks/useDeviceApi")
  const { queryClientFor } = await import("@/lib/queryClient")
  const { AdminRoot } = await import("@/portals/admin/environment/AdminRoot")
  const { QueryClientProvider } = await import("@tanstack/react-query")
  const { isAdminHost } = await import("@/lib/adminEnv")
  function Probe(): ReactElement | null {
    auth.useAuth()
    revoke = useRevokeDevice()
    devicesLoaded = useDevices().data !== undefined
    return null
  }
  const tree = h(auth.AuthProvider, { children: h(Probe) })
  view = await mount(
    dom,
    isAdminHost() ? h(AdminRoot, null, tree) : h(QueryClientProvider, { client: queryClientFor(null), children: tree }),
  )
  await vi.waitFor(() => expect(devicesLoaded).toBe(true))
}

afterEach(async () => {
  await view?.unmount()
  view = null
  vi.unstubAllGlobals()
})

let settled: Promise<unknown>

async function startSignOut(deviceId: string): Promise<void> {
  await act(async () => {
    settled = revoke.mutateAsync(deviceId).catch(() => undefined)
  })
}

/** The server answers the DELETE; when it signed this device out, its tokens now fail. */
async function answer(reply: Response | Error, revokes: boolean): Promise<void> {
  await act(async () => {
    revoked = revokes
    answerDelete(reply)
    await settled
  })
}

const signedOutCurrent = () => json(200, { removed: true, wasCurrent: true })
const callsAfterDelete = () => calls.slice(calls.findIndex((call) => call.startsWith("DELETE")) + 1)
/** What a refetch with the dead token would look like. A request with no token is not one. */
const signedAfterDelete = () => callsAfterDelete().filter((call) => call.endsWith(" signed") || call.includes("/auth/"))

describe("on the admin host", () => {
  const sessions = () => [storage.getSession("staging")?.userId ?? null, storage.getSession("production")?.userId ?? null]

  beforeEach(async () => {
    await onHost("admin.lemelyig.com")
    storage.setSession(sessionOf("alice"), "staging")
    storage.setSession(sessionOf("alice-p"), "production")
    await show()
  })

  it("signing out this device ends both environments, with no refetch to answer 401", async () => {
    await startSignOut("this")
    await answer(signedOutCurrent(), true)
    expect(sessions()).toEqual([null, null])
    expect(signedAfterDelete()).toEqual([])
    expect(storage.peekSessionExpired("staging")).toBe(false)
  })

  it("still ends both when a refetch already answered 401 and ended this one", async () => {
    await startSignOut("this")
    revoked = true
    const { queryClientFor } = await import("@/lib/queryClient")
    await act(async () => {
      await queryClientFor("staging").refetchQueries({ queryKey: ["me", "devices"] })
    })
    expect(storage.getSession("staging")).toBeNull()
    await answer(signedOutCurrent(), true)
    expect(sessions()).toEqual([null, null])
    expect(storage.peekSessionExpired("staging")).toBe(false)
  })

  it("still ends both when the screen is gone before the answer", async () => {
    await startSignOut("this")
    await view?.unmount()
    view = null
    revoked = true
    answerDelete(signedOutCurrent())
    await vi.waitFor(() => expect(sessions()).toEqual([null, null]))
  })

  it("never ends an account signed in meanwhile", async () => {
    await startSignOut("this")
    const bob = JSON.stringify(sessionOf("bob"))
    const oldValue = host.local.get("lemely.session.staging") ?? null
    host.local.set("lemely.session.staging", bob)
    await act(async () => {
      for (const fn of storageListeners) fn({ key: "lemely.session.staging", oldValue, newValue: bob })
    })
    revoked = true
    answerDelete(signedOutCurrent())
    await vi.waitFor(() => expect(sessions()).toEqual(["bob", null]))
  })

  it("leaves alone a sign-in another tab starts, meanwhile, where nobody was signed in", async () => {
    await act(async () => storage.endSession(undefined, "production"))
    await startSignOut("this")
    // Tab B begins signing in to production: its sign-in holds only if this
    // generation is unchanged when its answer comes (AuthContext's check).
    const tabBStarted = storage.sessionGeneration("production")
    revoked = true
    await answer(signedOutCurrent(), true)
    expect(storage.sessionGeneration("production")).toBe(tabBStarted)
    const bob = JSON.stringify(sessionOf("bob"))
    host.local.set("lemely.session.production", bob)
    await act(async () => {
      for (const fn of storageListeners) fn({ key: "lemely.session.production", oldValue: null, newValue: bob })
    })
    expect(sessions()).toEqual([null, "bob"])
  })

  it("ends both when the answer is lost, since the sign-out may have happened", async () => {
    await startSignOut("this")
    await answer(new TypeError("Failed to fetch"), true)
    expect(sessions()).toEqual([null, null])
  })

  it("ends both when the sign-out itself answers 401 and the refresh is refused", async () => {
    await startSignOut("this")
    await answer(json(401, { detail: "Device signed out" }), true)
    expect(sessions()).toEqual([null, null])
    expect(storage.peekSessionExpired("staging")).toBe(false)
  })

  it("keeps both when the server answered that it did not sign this device out", async () => {
    await startSignOut("this")
    await answer(json(500, { detail: "boom" }), false)
    expect(sessions()).toEqual(["alice", "alice-p"])
  })

  it("keeps both when the answer for another device is lost", async () => {
    await startSignOut("phone")
    await answer(new TypeError("Failed to fetch"), false)
    expect(sessions()).toEqual(["alice", "alice-p"])
  })

  it("signing out another device keeps both and reloads the list", async () => {
    await startSignOut("phone")
    await answer(json(200, { removed: true, wasCurrent: false }), false)
    expect(sessions()).toEqual(["alice", "alice-p"])
    expect(callsAfterDelete()).toEqual(["GET /api/staging/me/devices signed"])
  })
})

describe("on the public host", () => {
  beforeEach(async () => {
    await onHost("lemelyig.com")
    storage.setSession(sessionOf("alice"))
    await show()
  })

  it("signing out this device signs out, as a sign-out and not an expiry, with no refetch", async () => {
    await startSignOut("this")
    await answer(signedOutCurrent(), true)
    expect(storage.getSession()).toBeNull()
    expect(storage.peekSessionExpired()).toBe(false)
    expect(signedAfterDelete()).toEqual([])
  })

  it("never ends an account signed in meanwhile", async () => {
    await startSignOut("this")
    storage.setSession(sessionOf("bob"))
    await answer(signedOutCurrent(), true)
    expect(storage.getSession()?.userId).toBe("bob")
  })
})
