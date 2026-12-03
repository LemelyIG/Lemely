import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"

/*
 * Security: a request keeps the environment it started in. Whatever the reader
 * switches to while it is in flight, its URL, its token, its refresh and its
 * replay all belong to the environment it began with.
 */

// Ending a session reaches `indexedDB`, which this Node suite does not have.
vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({
  clearUploadQueue: () => Promise.resolve(),
  clearAllUploads: () => Promise.resolve(),
}))

type Env = "staging" | "production"

let api: typeof import("@/lib/api")
let storage: typeof import("@/lib/auth/storage")
let adminEnv: typeof import("@/lib/adminEnv")

let serial = 0
function token(expiresIn: number): string {
  const payload = { exp: Math.floor(Date.now() / 1000) + expiresIn, n: serial++ }
  return `header.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.signature`
}
const live = () => token(3600)
const dead = () => token(-3600)

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })
}

interface Refreshed {
  accessToken: string
  refreshToken: string | null
  userId: string
  role: string
}
const refreshed = (accessToken: string, refreshToken = "r"): Refreshed => ({
  accessToken,
  refreshToken,
  userId: "u",
  role: "platform_admin",
})

/** `[url, Authorization or null]` for every fetch, in order. */
let calls: [string, string | null][]
let inits: RequestInit[]
let refreshBodies: string[]
/** Answers every fetch; a test replaces it. */
let respond: (url: string, auth: string | null) => Response | Promise<Response>

function signIn(env: Env, accessToken: string, refreshToken: string | null = null): void {
  storage.setSession({ accessToken, refreshToken, userId: env, role: "platform_admin" }, env)
}

function urls(): string[] {
  return calls.map((c) => c[0])
}

/** A refresh that stays in flight until the test releases it. */
function holdRefresh(): (body: Refreshed) => void {
  let release: (res: Response) => void = () => {}
  const held = new Promise<Response>((resolve) => (release = resolve))
  respond = (url) => (url.endsWith("/auth/refresh") ? held : json(200, {}))
  return (body) => release(json(200, body))
}

async function onHost(hostname: string): Promise<void> {
  stubHost(hostname)
  calls = []
  inits = []
  refreshBodies = []
  respond = () => json(200, {})
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    const auth = (init.headers as Record<string, string> | undefined)?.Authorization ?? null
    calls.push([url, auth])
    inits.push(init)
    if (url.endsWith("/auth/refresh")) refreshBodies.push(String(init.body))
    return Promise.resolve(respond(url, auth))
  })
  adminEnv = await import("@/lib/adminEnv")
  storage = await import("@/lib/auth/storage")
  api = await import("@/lib/api")
}

beforeEach(() => onHost("admin.lemelyig.com"))
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("request", () => {
  it("uses the active environment's base and token", async () => {
    const st = live()
    signIn("staging", st)
    signIn("production", live())
    await api.request("/me")
    expect(calls).toEqual([["/api/staging/me", `Bearer ${st}`]])
  })

  it("an override uses that environment's base and token", async () => {
    const pr = live()
    signIn("staging", live())
    signIn("production", pr)
    await api.request("/me", { env: "production" })
    expect(calls).toEqual([["/api/production/me", `Bearer ${pr}`]])
  })

  it("an override with no session sends no token at all", async () => {
    signIn("staging", live())
    await api.request("/me", { env: "production" })
    expect(calls).toEqual([["/api/production/me", null]])
  })

  it("an auth call sends only its own environment's token", async () => {
    signIn("staging", live())
    await api.request("/auth/login", { method: "POST", body: "{}", env: "production" })
    expect(calls).toEqual([["/api/production/auth/login", null]])
  })

  it("a switch during a refresh changes nothing about the request in flight", async () => {
    const prToken = live()
    const stNew = live()
    const releaseRefresh = holdRefresh()
    signIn("staging", dead(), "st-refresh")
    signIn("production", prToken)
    const pending = api.request("/me") // pre-emptive refresh is now waiting
    adminEnv.setAdminEnv("production")
    releaseRefresh(refreshed(stNew, "st-refresh"))
    await pending
    expect(urls()).toEqual(["/api/staging/auth/refresh", "/api/staging/me"])
    expect(calls[1][1]).toBe(`Bearer ${stNew}`)
    expect(refreshBodies).toEqual([JSON.stringify({ refreshToken: "st-refresh" })])
    expect(storage.getSession("production")?.accessToken).toBe(prToken)
    expect(storage.getSession("staging")?.accessToken).toBe(stNew)
  })

  it("a refresh resolving after sign-out does not restore or use the old session", async () => {
    const releaseRefresh = holdRefresh()
    signIn("production", dead(), "pr-refresh")
    const pending = api.request("/me", { env: "production" })
    await storage.endAllSessions()
    releaseRefresh(refreshed(live(), "pr-refresh"))
    await pending
    expect(storage.getSession("production")).toBeNull()
    expect(calls[1]).toEqual(["/api/production/me", null])
  })

  it("a refused refresh cannot sign out a replacement session", async () => {
    let release: (res: Response) => void = () => {}
    const held = new Promise<Response>((resolve) => (release = resolve))
    respond = (url) => (url.endsWith("/auth/refresh") ? held : json(200, {}))
    signIn("production", dead(), "old-refresh")
    const pending = api.request("/me", { env: "production" })
    const accessToken = live()
    signIn("production", accessToken, "new-refresh")
    release(json(401, { detail: "Refresh token rejected" }))
    await pending
    expect(storage.getSession("production")?.accessToken).toBe(accessToken)
    expect(storage.peekSessionExpired("production")).toBe(false)
  })

  it("a switch between a 401 and its replay replays to the original environment", async () => {
    const st = live()
    const stNew = live()
    const pr = live()
    signIn("staging", st, "st-refresh")
    signIn("production", pr, "pr-refresh")
    respond = (url, auth) => {
      if (url.endsWith("/auth/refresh")) return json(200, refreshed(stNew, "st-refresh"))
      if (auth === `Bearer ${st}`) {
        adminEnv.setAdminEnv("production")
        return json(401, { detail: "expired" })
      }
      return json(200, {})
    }
    await api.request("/me")
    expect(calls).toEqual([
      ["/api/staging/me", `Bearer ${st}`],
      ["/api/staging/auth/refresh", null],
      ["/api/staging/me", `Bearer ${stNew}`],
    ])
    expect(refreshBodies).toEqual([JSON.stringify({ refreshToken: "st-refresh" })])
    expect(storage.getSession("production")).toMatchObject({ accessToken: pr, refreshToken: "pr-refresh" })
  })

  it("refreshes the two environments independently, once each", async () => {
    const renewed: Record<Env, string> = { staging: live(), production: live() }
    signIn("staging", dead(), "st-refresh")
    signIn("production", dead(), "pr-refresh")
    respond = (url) => {
      if (url === "/api/staging/auth/refresh") return json(200, refreshed(renewed.staging, "st-refresh"))
      if (url === "/api/production/auth/refresh") return json(200, refreshed(renewed.production, "pr-refresh"))
      return json(200, {})
    }
    await Promise.all([
      api.request("/a"),
      api.request("/b"),
      api.request("/a", { env: "production" }),
      api.request("/b", { env: "production" }),
    ])
    const refreshUrls = urls().filter((url) => url.endsWith("/auth/refresh"))
    expect(refreshUrls.sort()).toEqual(["/api/production/auth/refresh", "/api/staging/auth/refresh"])
    for (const [url, auth] of calls) {
      if (url.endsWith("/auth/refresh")) continue
      const env: Env = url.startsWith("/api/production/") ? "production" : "staging"
      expect(auth).toBe(`Bearer ${renewed[env]}`)
    }
  })

  it("a refused refresh ends only that environment", async () => {
    const st = live()
    signIn("staging", st, "st-refresh")
    signIn("production", dead(), "pr-refresh")
    respond = () => json(401, { detail: "Refresh token rejected" })
    await expect(api.request("/me", { env: "production" })).rejects.toMatchObject({ status: 401 })
    expect(storage.getSession("production")).toBeNull()
    expect(storage.getSession("staging")?.accessToken).toBe(st)
    expect(storage.peekSessionExpired("production")).toBe(true)
    expect(storage.peekExpiredRole("production")).toBe("platform_admin")
    expect(storage.peekSessionExpired("staging")).toBe(false)
  })

  it("a refusal that lands after a switch still ends the environment it was for", async () => {
    signIn("staging", dead(), "st-refresh")
    signIn("production", live(), "pr-refresh")
    let release: (res: Response) => void = () => {}
    const held = new Promise<Response>((resolve) => (release = resolve))
    respond = (url) => (url.endsWith("/auth/refresh") ? held : json(401, { detail: "no token" }))
    const pending = api.request("/me")
    adminEnv.setAdminEnv("production")
    release(json(401, { detail: "Refresh token rejected" }))
    await expect(pending).rejects.toMatchObject({ status: 401 })
    expect(storage.getSession("staging")).toBeNull()
    expect(storage.getSession("production")).not.toBeNull()
    expect(storage.peekSessionExpired("production")).toBe(false)
  })

  it("never forwards the env option to fetch", async () => {
    signIn("production", live())
    await api.request("/me", { env: "production", method: "PUT", body: "{}" })
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:x")
    await api.fetchBlobUrl("/scan", { env: "production" })
    await api.streamActivity("/stream", { env: "production" }).next()
    expect(inits).toHaveLength(3)
    for (const init of inits) expect(init).not.toHaveProperty("env")
    expect(inits[0].method).toBe("PUT")
  })

  it("is unchanged off the admin host", async () => {
    await onHost("lemelyig.com")
    const plain = live()
    storage.setSession({ accessToken: plain, refreshToken: null, userId: "u", role: "student" })
    await api.request("/me")
    await api.request("/me", { env: "production" })
    expect(calls).toEqual([
      ["/api/me", `Bearer ${plain}`],
      ["/api/me", `Bearer ${plain}`],
    ])
    for (const init of inits) expect(init).not.toHaveProperty("env")
  })
})

describe("the other transports keep their environment too", () => {
  class FakeXHR {
    static instances: FakeXHR[] = []
    url = ""
    headers: Record<string, string> = {}
    upload: { onprogress: unknown; onload: unknown } = { onprogress: null, onload: null }
    onload: (() => void) | null = null
    status = 0
    statusText = ""
    responseText = ""
    constructor() {
      FakeXHR.instances.push(this)
    }
    open(_method: string, url: string): void {
      this.url = url
    }
    setRequestHeader(key: string, value: string): void {
      this.headers[key] = value
    }
    getResponseHeader(): string | null {
      return null
    }
    send(): void {}
    respond(status: number, body: string): void {
      this.status = status
      this.responseText = body
      this.onload?.()
    }
  }

  async function xhr(n: number): Promise<FakeXHR> {
    await vi.waitFor(() => expect(FakeXHR.instances.length).toBeGreaterThanOrEqual(n))
    return FakeXHR.instances[n - 1]
  }

  let pr: string
  let stNew: string
  let releaseRefresh: (body: Refreshed) => void

  beforeEach(() => {
    FakeXHR.instances = []
    vi.stubGlobal("XMLHttpRequest", FakeXHR)
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:x")
    pr = live()
    stNew = live()
    releaseRefresh = holdRefresh()
    signIn("staging", dead(), "st-refresh")
    signIn("production", pr, "pr-refresh")
  })

  function expectOnlyStagingTouched(): void {
    expect(refreshBodies).toEqual([JSON.stringify({ refreshToken: "st-refresh" })])
    expect(storage.getSession("staging")?.accessToken).toBe(stNew)
    expect(storage.getSession("production")).toMatchObject({ accessToken: pr, refreshToken: "pr-refresh" })
  }

  it("fetchBlobUrl", async () => {
    const pending = api.fetchBlobUrl("/scan")
    adminEnv.setAdminEnv("production")
    releaseRefresh(refreshed(stNew, "st-refresh"))
    await pending
    expect(calls).toEqual([
      ["/api/staging/auth/refresh", null],
      ["/api/staging/scan", `Bearer ${stNew}`],
    ])
    expectOnlyStagingTouched()
  })

  it("streamActivity, fixed when called rather than when first read", async () => {
    const stream = api.streamActivity("/stream")
    adminEnv.setAdminEnv("production") // before the first next()
    const first = stream.next()
    releaseRefresh(refreshed(stNew, "st-refresh"))
    await first
    expect(calls).toEqual([
      ["/api/staging/auth/refresh", null],
      ["/api/staging/stream", `Bearer ${stNew}`],
    ])
    expectOnlyStagingTouched()
  })

  it("uploadWithProgress", async () => {
    const pending = api.uploadWithProgress("/up", new FormData())
    adminEnv.setAdminEnv("production")
    releaseRefresh(refreshed(stNew, "st-refresh"))
    const sent = await xhr(1)
    expect([sent.url, sent.headers.Authorization]).toEqual(["/api/staging/up", `Bearer ${stNew}`])
    sent.respond(200, "{}")
    await pending
    expectOnlyStagingTouched()
  })

  it("uploadWithProgress replays a 401 to the original environment", async () => {
    const st = live()
    signIn("staging", st, "st-refresh")
    const pending = api.uploadWithProgress("/up", new FormData())
    const first = await xhr(1)
    adminEnv.setAdminEnv("production")
    first.respond(401, "{}")
    releaseRefresh(refreshed(stNew, "st-refresh"))
    const second = await xhr(2)
    expect([first.url, first.headers.Authorization]).toEqual(["/api/staging/up", `Bearer ${st}`])
    expect([second.url, second.headers.Authorization]).toEqual(["/api/staging/up", `Bearer ${stNew}`])
    second.respond(200, "{}")
    await pending
    expectOnlyStagingTouched()
  })

  it("uploadWithProgress honours an override", async () => {
    const pending = api.uploadWithProgress("/up", new FormData(), { env: "production" })
    const sent = await xhr(1)
    expect([sent.url, sent.headers.Authorization]).toEqual(["/api/production/up", `Bearer ${pr}`])
    sent.respond(200, "{}")
    await pending
  })
})

describe("calls outside the api client", () => {
  it("use the active environment's base", async () => {
    vi.stubGlobal("window", { location: { pathname: "/platform", search: "" } })
    const { getAccessConfig } = await import("@/lib/access-api")
    const { reportClientError } = await import("@/lib/clientErrors")
    await getAccessConfig()
    adminEnv.setAdminEnv("production")
    reportClientError({ error: new Error("boom"), kind: "unhandled" })
    expect(urls()).toEqual(["/api/staging/access/config", "/api/production/client-errors"])
  })
})
