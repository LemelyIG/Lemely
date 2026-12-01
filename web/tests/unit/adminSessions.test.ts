import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Two environments, two sessions, two query clients. Ending or writing one
 * must never be visible through the other.
 */

const s = (t: string) => ({ accessToken: t, refreshToken: null, userId: t, role: "platform_admin" })

type Storage = typeof import("@/lib/auth/storage")
type AdminEnvModule = typeof import("@/lib/adminEnv")

let host: StubbedHost
let storage: Storage
let adminEnv: AdminEnvModule

async function onHost(hostname: string): Promise<void> {
  host = stubHost(hostname)
  adminEnv = await import("@/lib/adminEnv")
  storage = await import("@/lib/auth/storage")
}

function fakeCaches() {
  return {
    clearQueries: vi.fn<(env: "staging" | "production" | null) => void>(),
    removePersistedQueries: vi.fn().mockResolvedValue(undefined),
    clearUploadQueue: vi.fn().mockResolvedValue(undefined),
  }
}

beforeEach(() => onHost("admin.lemelyig.com"))
afterEach(() => {
  vi.unstubAllGlobals()
})

describe("off the admin host", () => {
  beforeEach(() => onHost("lemelyig.com"))

  it("uses the plain key", () => {
    storage.setSession(s("plain"))
    expect([...host.local.keys()]).toEqual(["lemely.session"])
    expect(storage.getSession()?.accessToken).toBe("plain")
    expect(storage.hasAnySession()).toBe(true)
  })

  it("ignores an environment argument", () => {
    storage.setSession(s("plain"), "production")
    expect([...host.local.keys()]).toEqual(["lemely.session"])
    expect(storage.getSession("staging")?.accessToken).toBe("plain")
  })

  it("signing out clears the one query cache", async () => {
    const caches = fakeCaches()
    storage.setSession(s("plain"))
    await storage.endAllSessions(caches)
    expect(storage.getSession()).toBeNull()
    expect(caches.clearQueries.mock.calls).toEqual([[null]])
  })
})

describe("on the admin host", () => {
  it("keeps the two sessions under separate keys", () => {
    storage.setSession(s("st"), "staging")
    storage.setSession(s("pr"), "production")
    expect([...host.local.keys()].sort()).toEqual(["lemely.session.production", "lemely.session.staging"])
    expect(storage.getSession("staging")?.accessToken).toBe("st")
    expect(storage.getSession("production")?.accessToken).toBe("pr")
  })

  it("reads and writes the active environment by default", () => {
    storage.setSession(s("st"))
    adminEnv.setAdminEnv("production")
    expect(storage.getSession()).toBeNull()
    storage.setSession(s("pr"))
    expect([storage.getSession("staging")?.accessToken, storage.getSession("production")?.accessToken]).toEqual([
      "st",
      "pr",
    ])
  })

  it("never falls back to the other session or to the plain key", () => {
    host.local.set("lemely.session", JSON.stringify(s("legacy")))
    storage.setSession(s("st"), "staging")
    expect(storage.getSession("production")).toBeNull()
  })

  it("ending one environment leaves the other signed in and its cache intact", async () => {
    const caches = fakeCaches()
    storage.setSession(s("st"), "staging")
    storage.setSession(s("pr"), "production")
    await storage.endSession(caches, "production")
    expect(storage.getSession("production")).toBeNull()
    expect(storage.getSession("staging")).not.toBeNull()
    expect(caches.clearQueries).toHaveBeenCalledExactlyOnceWith("production")
  })

  it("the default caches clear only the ended environment's query client", async () => {
    const { queryClientFor } = await import("@/lib/queryClient")
    queryClientFor("staging").setQueryData(["x"], "st")
    queryClientFor("production").setQueryData(["x"], "pr")
    await storage.endSession(undefined, "production")
    expect(queryClientFor("production").getQueryData(["x"])).toBeUndefined()
    expect(queryClientFor("staging").getQueryData(["x"])).toBe("st")
  })

  it("signing out ends both", async () => {
    const caches = fakeCaches()
    storage.setSession(s("st"), "staging")
    storage.setSession(s("pr"), "production")
    await storage.endAllSessions(caches)
    expect(storage.hasAnySession()).toBe(false)
    expect(caches.clearQueries.mock.calls.map((c) => c[0]).sort()).toEqual(["production", "staging"])
  })

  it.each(["staging", "production"] as const)("signing out from %s tells listeners once nothing is left", async (env) => {
    adminEnv.setAdminEnv(env)
    storage.setSession(s("st"), "staging")
    storage.setSession(s("pr"), "production")
    const seen: boolean[] = []
    storage.subscribeToSession(() => seen.push(storage.hasAnySession()))
    await storage.endAllSessions(fakeCaches())
    expect(seen).toEqual([false])
  })

  it("counts either session as signed in", () => {
    expect(storage.hasAnySession()).toBe(false)
    storage.setSession(s("pr"), "production")
    expect(storage.hasAnySession()).toBe(true)
  })

  it("notifies listeners only about the active environment", () => {
    const seen = vi.fn()
    storage.subscribeToSession(seen)
    storage.setSession(s("pr"), "production")
    expect(seen).not.toHaveBeenCalled()
    storage.setSession(s("st"), "staging")
    expect(seen).toHaveBeenCalledOnce()
  })

  it("does not report the inactive environment ending", () => {
    storage.setSession(s("st"), "staging")
    storage.setSession(s("pr"), "production")
    const seen = vi.fn()
    storage.subscribeToSession(seen)
    storage.clearSession("production")
    expect(seen).not.toHaveBeenCalled()
  })

  it("tells listeners the new environment's session on a switch", () => {
    storage.setSession(s("pr"), "production")
    const seen = vi.fn()
    storage.subscribeToSession(seen)
    adminEnv.setAdminEnv("production")
    expect(seen).toHaveBeenLastCalledWith(s("pr"))
  })

  it("splits the expired flag", () => {
    storage.markSessionExpired("platform_admin", "production")
    expect(storage.peekSessionExpired("staging")).toBe(false)
    expect(storage.peekExpiredRole("staging")).toBeUndefined()
    expect(storage.peekExpiredRole("production")).toBe("platform_admin")
    expect(storage.takeSessionExpired("production")).toBe(true)
    expect(storage.takeSessionExpired("production")).toBe(false)
  })

  it("a sign-out in one environment keeps the other's expired flag", () => {
    storage.markSessionExpired("platform_admin", "production")
    storage.clearSession("staging")
    expect(storage.peekSessionExpired("production")).toBe(true)
  })

  it("shares one device id", () => {
    const a = storage.getDeviceId()
    adminEnv.setAdminEnv("production")
    expect(storage.getDeviceId()).toBe(a)
  })

  it("gives each environment its own query client", async () => {
    const { queryClient, queryClientFor } = await import("@/lib/queryClient")
    queryClientFor("staging").setQueryData(["x"], 1)
    expect(queryClientFor("production").getQueryData(["x"])).toBeUndefined()
    expect(queryClientFor("staging")).toBe(queryClientFor("staging"))
    expect(queryClientFor(null)).toBe(queryClient)
    expect(queryClientFor("staging")).not.toBe(queryClient)
  })
})
