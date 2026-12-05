import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Security (plan Task 10): the elevated token lives in memory only, belongs to
 * one environment and one sign-in, is never sent anywhere else, and expires on
 * the monotonic clock.
 */

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

type Env = "staging" | "production"

let host: StubbedHost
let api: typeof import("@/lib/api")
let storage: typeof import("@/lib/auth/storage")
let restricted: typeof import("@/lib/accessRestricted")
let elevation: typeof import("@/lib/elevation")

let serial = 0
function token(expiresIn: number): string {
  const payload = { exp: Math.floor(Date.now() / 1000) + expiresIn, n: serial++ }
  return `header.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.signature`
}
const sessionOf = (userId: string, accessToken: string) => ({
  accessToken,
  refreshToken: `${userId}-refresh-${serial++}`,
  userId,
  role: "platform_admin",
})
const signIn = (userId: string, env: Env = "production") => storage.setSession(sessionOf(userId, token(3600)), env)

interface Call {
  url: string
  headers: Record<string, string>
  body: string
}
let calls: Call[]
type Handler = (call: Call) => [number, unknown]
let handler: Handler

const ELEVATED = "elevated-secret-token"

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date", "performance", "setTimeout", "clearTimeout", "setInterval", "clearInterval"] })
  host = stubHost("admin.lemelyig.com")
  calls = []
  handler = ({ url }) => (url.endsWith("/auth/reauth") ? [200, { elevatedToken: ELEVATED, expiresInSeconds: 600 }] : [200, { ok: true }])
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const call = { url, headers: { ...(init.headers as Record<string, string>) }, body: String(init.body) }
    calls.push(call)
    const [status, body] = handler(call)
    return new Response(status === 204 ? null : JSON.stringify(body), { status })
  })
  api = await import("@/lib/api")
  storage = await import("@/lib/auth/storage")
  restricted = await import("@/lib/accessRestricted")
  elevation = await import("@/lib/elevation")
})

afterEach(() => {
  restricted.setAccessRestrictedHandler(null)
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const urls = () => calls.map((c) => c.url)

describe("reauth", () => {
  it("refreshes a stale bearer once and replays the reauth", async () => {
    signIn("ada")
    let reauths = 0
    handler = ({ url }) => {
      // The backend echoes the same refresh token: the sign-in is unchanged.
      if (url.endsWith("/auth/refresh")) return [200, { ...storage.getSession("production"), accessToken: token(3600) }]
      if (url.endsWith("/auth/reauth")) return ++reauths === 1 ? [401, { detail: "expired" }] : [200, { elevatedToken: ELEVATED, expiresInSeconds: 600 }]
      return [200, {}]
    }
    await elevation.reauth("production", "pw")
    expect(urls()).toEqual(["/api/production/auth/reauth", "/api/production/auth/refresh", "/api/production/auth/reauth"])
    expect(calls[2].body).toBe(JSON.stringify({ password: "pw" }))
    expect(elevation.elevationLeft("production")).toBe(600)
  })

  it("keeps the session and reports no refusal on a wrong password", async () => {
    signIn("ada")
    const refused = vi.fn()
    restricted.setAccessRestrictedHandler(refused)
    handler = () => [403, { detail: { code: "wrong_password" } }]
    await expect(elevation.reauth("production", "nope")).rejects.toMatchObject({ status: 403 })
    expect(storage.getSession("production")?.userId).toBe("ada")
    expect(refused).not.toHaveBeenCalled()
    expect(elevation.elevationLeft("production")).toBe(0)
  })

  it("writes nothing to storage", async () => {
    signIn("ada")
    signIn("ada", "staging")
    const before = [new Map(host.local), new Map(host.session)]
    await elevation.reauth("production", "pw")
    await elevation.elevatedRequest("production", "/admin/x", { method: "POST", body: "{}" })
    expect([host.local, host.session]).toEqual(before)
    const stored = [...host.local.values(), ...host.session.values()].join("\n")
    expect(stored).not.toContain(ELEVATED)
    expect(stored).not.toContain("pw")
  })

  it("does not keep an elevation won by a sign-in that was replaced meanwhile", async () => {
    signIn("ada")
    handler = ({ url }) => {
      if (url.endsWith("/auth/reauth")) {
        signIn("bob")
        return [200, { elevatedToken: ELEVATED, expiresInSeconds: 600 }]
      }
      return [200, {}]
    }
    await expect(elevation.reauth("production", "pw")).rejects.toThrow()
    expect(elevation.elevationLeft("production")).toBe(0)
  })
})

describe("elevatedRequest", () => {
  it("sends staging's elevation to staging only, and never on an ordinary request", async () => {
    signIn("ada")
    signIn("ada", "staging")
    await elevation.reauth("staging", "pw")
    calls = []
    await expect(elevation.elevatedRequest("production", "/admin/x", { method: "POST" })).rejects.toMatchObject({
      status: 403,
    })
    expect(calls).toEqual([])
    await api.request("/admin/y", { env: "staging" })
    await api.request("/admin/y", { env: "production" })
    expect(calls.every((c) => !("X-Lemely-Elevated" in c.headers))).toBe(true)
    await elevation.elevatedRequest("staging", "/admin/z", { method: "POST", headers: { "X-Other": "1" } })
    const last = calls.at(-1)!
    expect(last.url).toBe("/api/staging/admin/z")
    expect(last.headers["X-Lemely-Elevated"]).toBe(ELEVATED)
    expect(last.headers["X-Other"]).toBe("1")
    expect(last.headers.Authorization).toMatch(/^Bearer /)
  })

  it("drops the elevation on a new sign-in, a sign-out, or elevation_required", async () => {
    signIn("ada")
    await elevation.reauth("production", "pw")
    signIn("bob")
    expect(elevation.elevationLeft("production")).toBe(0)

    await elevation.reauth("production", "pw")
    storage.clearSession("production")
    expect(elevation.elevationLeft("production")).toBe(0)

    signIn("ada")
    await elevation.reauth("production", "pw")
    handler = () => [403, { detail: { code: "elevation_required" } }]
    await expect(elevation.elevatedRequest("production", "/admin/x", { method: "POST" })).rejects.toMatchObject({ status: 403 })
    expect(elevation.elevationLeft("production")).toBe(0)
  })

  it("takes the lesser of both clocks: a wall-clock change never extends it, a sleep shortens it", async () => {
    signIn("ada")
    await elevation.reauth("production", "pw")
    vi.setSystemTime(Date.now() - 3_600_000)
    expect(elevation.elevationLeft("production")).toBe(600)
    vi.advanceTimersByTime(60_000)
    expect(elevation.elevationLeft("production")).toBe(540)
    // The machine slept 240 s: performance.now() stood still, the wall clock did not.
    vi.setSystemTime(Date.now() + 3_600_000 + 240_000)
    expect(elevation.elevationLeft("production")).toBe(300)
    vi.setSystemTime(Date.now() + 86_400_000)
    expect(elevation.elevationLeft("production")).toBe(0)
    calls = []
    await expect(elevation.elevatedRequest("production", "/admin/x", {})).rejects.toMatchObject({ status: 403 })
    expect(calls).toEqual([])
  })

  it("times the elevation from before the request", async () => {
    signIn("ada")
    handler = () => {
      vi.advanceTimersByTime(5000)
      return [200, { elevatedToken: ELEVATED, expiresInSeconds: 600 }]
    }
    await elevation.reauth("production", "pw")
    expect(elevation.elevationLeft("production")).toBe(595)
  })

  it("times the monotonic clock from before the request", async () => {
    signIn("ada")
    handler = () => {
      vi.advanceTimersByTime(5000)
      // The wall clock is set back meanwhile, so only the monotonic clock binds.
      vi.setSystemTime(Date.now() - 60_000)
      return [200, { elevatedToken: ELEVATED, expiresInSeconds: 600 }]
    }
    await elevation.reauth("production", "pw")
    expect(elevation.elevationLeft("production")).toBe(595)
  })

  it("times the wall clock from before the request", async () => {
    signIn("ada")
    handler = () => {
      // Only the wall clock moves (the machine slept), so only it binds.
      vi.setSystemTime(Date.now() + 5000)
      return [200, { elevatedToken: ELEVATED, expiresInSeconds: 600 }]
    }
    await elevation.reauth("production", "pw")
    expect(elevation.elevationLeft("production")).toBe(595)
  })

  it("drops the old elevation as soon as a new sign-in is asked for, even if it is refused", async () => {
    signIn("ada")
    await elevation.reauth("production", "pw")
    expect(elevation.elevationLeft("production")).toBe(600)
    handler = () => [403, { detail: { code: "wrong_password" } }]
    await expect(elevation.reauth("production", "nope")).rejects.toMatchObject({ status: 403 })
    expect(elevation.elevationLeft("production")).toBe(0)
    calls = []
    await expect(elevation.elevatedRequest("production", "/admin/x", {})).rejects.toMatchObject({ status: 403 })
    expect(calls).toEqual([])
  })

  describe("password attempts (ReauthDialog)", () => {
    /** Reauth answers held until the test releases them, as a slow network would. */
    function holdAnswers() {
      const held: { signal: AbortSignal; answer(token: string): void }[] = []
      vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
        calls.push({ url, headers: { ...(init.headers as Record<string, string>) }, body: String(init.body) })
        if (!url.endsWith("/auth/reauth")) return Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }))
        // Like a server that already answered: the response comes whether or not the page aborted.
        return new Promise<Response>((resolve) => {
          held.push({
            signal: init.signal as AbortSignal,
            answer: (elevatedToken) => resolve(new Response(JSON.stringify({ elevatedToken, expiresInSeconds: 600 }), { status: 200 })),
          })
        })
      })
      return held
    }
    /** Lets `request` reach fetch. */
    const sent = async (held: unknown[], n: number) => {
      for (let i = 0; i < 100 && held.length < n; i++) await Promise.resolve()
      expect(held).toHaveLength(n)
    }
    const sentToken = async () => {
      calls = []
      await elevation.elevatedRequest("production", "/admin/x", {})
      return calls[0].headers["X-Lemely-Elevated"]
    }

    it("closing the dialog aborts the request, and an answer after that stores no token", async () => {
      signIn("ada")
      const held = holdAnswers()
      const attempts = elevation.reauthAttempts()
      const run = attempts.run("production", "pw")
      expect(attempts.busy).toBe(true)
      await sent(held, 1)
      attempts.abort()
      expect(held[0].signal.aborted).toBe(true)
      expect(attempts.busy).toBe(false)
      held[0].answer("late-token")
      await expect(run).resolves.toBe(false)
      expect(elevation.elevationLeft("production")).toBe(0)
    })

    it("a superseded attempt is aborted and its late answer never replaces the current one", async () => {
      signIn("ada")
      const held = holdAnswers()
      const attempts = elevation.reauthAttempts()
      const first = attempts.run("production", "old")
      await sent(held, 1)
      const second = attempts.run("production", "new")
      await sent(held, 2)
      expect(held[0].signal.aborted).toBe(true)
      expect(held[1].signal.aborted).toBe(false)
      held[1].answer("current-token")
      await expect(second).resolves.toBe(true)
      held[0].answer("superseded-token")
      await expect(first).resolves.toBe(false)
      expect(await sentToken()).toBe("current-token")
      expect(attempts.busy).toBe(false)
    })

    it("a refusal of the current attempt is still reported", async () => {
      signIn("ada")
      handler = () => [403, { detail: { code: "wrong_password" } }]
      await expect(elevation.reauthAttempts().run("production", "nope")).rejects.toMatchObject({ status: 403 })
    })
  })

  it("dropElevation forgets one environment or all", async () => {
    signIn("ada")
    signIn("ada", "staging")
    await elevation.reauth("production", "pw")
    await elevation.reauth("staging", "pw")
    elevation.dropElevation("staging")
    expect([elevation.elevationLeft("staging"), elevation.elevationLeft("production")]).toEqual([0, 600])
    elevation.dropElevation()
    expect(elevation.elevationLeft("production")).toBe(0)
  })
})
