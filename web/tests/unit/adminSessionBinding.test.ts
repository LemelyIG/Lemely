import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Security: a request, a refresh and a sign-in each belong to the sign-in they
 * started under. Once that account is signed out or replaced (here or in another
 * tab), a late answer must not send, store or end anything of its successor's.
 */

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({
  clearUploadQueue: () => Promise.resolve(),
  clearAllUploads: () => Promise.resolve(),
}))

type Env = "staging" | "production"

let host: StubbedHost
let api: typeof import("@/lib/api")
let storage: typeof import("@/lib/auth/storage")
let restricted: typeof import("@/lib/accessRestricted")

let serial = 0
function token(expiresIn: number): string {
  const payload = { exp: Math.floor(Date.now() / 1000) + expiresIn, n: serial++ }
  return `header.${Buffer.from(JSON.stringify(payload)).toString("base64url")}.signature`
}
const live = () => token(3600)
const dead = () => token(-3600)

const sessionOf = (userId: string, accessToken: string, refreshToken: string | null = `${userId}-refresh`) => ({
  accessToken,
  refreshToken,
  userId,
  role: "platform_admin",
})

function signIn(userId: string, accessToken: string, env: Env = "production", refreshToken?: string): void {
  storage.setSession(sessionOf(userId, accessToken, refreshToken ?? `${userId}-refresh`), env)
}

/** What this tab sees of a sign-out then a sign-in made in another one: only the storage changed. */
function replaceInOtherTab(userId: string, accessToken: string, env: Env = "production"): void {
  host.local.set(`lemely.session.${env}.ended`, `marker-${serial++}`)
  host.local.set(`lemely.session.${env}`, JSON.stringify(sessionOf(userId, accessToken)))
}

const json = (status: number, body: unknown) =>
  new Response(status === 204 ? null : JSON.stringify(body), { status })

interface Sent {
  url: string
  auth: string | null
  body: string
  answer: (status: number, body?: unknown) => void
}
/** Every fetch and XHR, in order; each waits for the test to answer it. */
let sent: Sent[]
async function nth(n: number): Promise<Sent> {
  await vi.waitFor(() => expect(sent.length).toBeGreaterThanOrEqual(n))
  return sent[n - 1]
}
const summary = () => sent.map(({ url, auth }) => [url, auth])

async function onHost(hostname: string): Promise<void> {
  host = stubHost(hostname)
  sent = []
  vi.stubGlobal("fetch", (url: string, init: RequestInit = {}) => {
    const auth = (init.headers as Record<string, string> | undefined)?.Authorization ?? null
    return new Promise<Response>((resolve) =>
      sent.push({ url, auth, body: String(init.body), answer: (status, body = {}) => resolve(json(status, body)) }),
    )
  })
  vi.stubGlobal(
    "XMLHttpRequest",
    class {
      upload = {}
      status = 0
      statusText = ""
      responseText = ""
      onload: (() => void) | null = null
      private url = ""
      private headers: Record<string, string> = {}
      open(_method: string, url: string) {
        this.url = url
      }
      setRequestHeader(key: string, value: string) {
        this.headers[key] = value
      }
      getResponseHeader() {
        return null
      }
      send() {
        sent.push({
          url: this.url,
          auth: this.headers.Authorization ?? null,
          body: "",
          answer: (status, body = {}) => {
            this.status = status
            this.responseText = JSON.stringify(body)
            this.onload?.()
          },
        })
      }
    },
  )
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:x")
  restricted = await import("@/lib/accessRestricted")
  storage = await import("@/lib/auth/storage")
  api = await import("@/lib/api")
}

beforeEach(() => onHost("admin.lemelyig.com"))
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const transports: [string, () => Promise<unknown>][] = [
  ["request", () => api.request("/thing", { method: "POST", body: "{}", env: "production" })],
  ["fetchBlobUrl", () => api.fetchBlobUrl("/thing", { env: "production" })],
  ["streamActivity", () => api.streamActivity("/thing", { env: "production" }).next()],
  ["uploadWithProgress", () => api.uploadWithProgress("/thing", new FormData(), { env: "production" })],
]

/** The ways another account can take over while a request is out. */
const takeovers: [string, (accessToken: string) => void][] = [
  [
    "signed out then in, in this tab",
    (accessToken) => {
      void storage.endSession(undefined, "production")
      signIn("bob", accessToken)
    },
  ],
  ["signed out then in, in another tab", (accessToken) => replaceInOtherTab("bob", accessToken)],
  ["signed in over the top", (accessToken) => signIn("bob", accessToken)],
  [
    "the same admin signed out then in",
    (accessToken) => {
      void storage.endSession(undefined, "production")
      signIn("alice", accessToken)
    },
  ],
]

describe.each(transports)("%s", (_name, send) => {
  it.each(takeovers)("is not replayed as the next account: %s", async (_how, takeOver) => {
    const alice = live()
    const bob = live()
    signIn("alice", alice)
    const settled = Promise.allSettled([send()])
    const first = await nth(1)
    takeOver(bob)
    const after = host.local.get("lemely.session.production")
    first.answer(401)
    expect((await settled)[0]).toMatchObject({ status: "rejected", reason: { status: 401 } })
    expect(summary()).toEqual([["/api/production/thing", `Bearer ${alice}`]])
    expect(host.local.get("lemely.session.production")).toBe(after)
    expect(storage.peekSessionExpired("production")).toBe(false)
  })

  it.each(takeovers)("goes out with no token when the account changes during the refresh: %s", async (_how, takeOver) => {
    signIn("alice", dead())
    const settled = Promise.allSettled([send()])
    const refresh = await nth(1)
    takeOver(live())
    const after = host.local.get("lemely.session.production")
    refresh.answer(200, sessionOf("alice", live()))
    const late = await nth(2)
    late.answer(401)
    expect((await settled)[0]).toMatchObject({ status: "rejected", reason: { status: 401 } })
    expect(summary()).toEqual([
      ["/api/production/auth/refresh", null],
      ["/api/production/thing", null],
    ])
    expect(host.local.get("lemely.session.production")).toBe(after)
  })

  it("does not replay after the account changes during the replay's refresh", async () => {
    signIn("alice", live())
    const settled = Promise.allSettled([send()])
    ;(await nth(1)).answer(401)
    const refresh = await nth(2)
    replaceInOtherTab("bob", live())
    const after = host.local.get("lemely.session.production")
    refresh.answer(200, sessionOf("alice", live()))
    expect((await settled)[0]).toMatchObject({ status: "rejected", reason: { status: 401 } })
    expect(sent).toHaveLength(2)
    expect(host.local.get("lemely.session.production")).toBe(after)
  })

  it("still refreshes and replays for the account it began with", async () => {
    const old = live()
    const renewed = live()
    signIn("alice", old)
    const pending = send()
    ;(await nth(1)).answer(401)
    ;(await nth(2)).answer(200, sessionOf("alice", renewed))
    ;(await nth(3)).answer(200)
    await pending
    expect(summary()).toEqual([
      ["/api/production/thing", `Bearer ${old}`],
      ["/api/production/auth/refresh", null],
      ["/api/production/thing", `Bearer ${renewed}`],
    ])
  })

  const refusal = { detail: { code: "access_restricted", reason: "domain" } }

  it("reports a refusal of the account in force", async () => {
    const handler = vi.fn()
    restricted.setAccessRestrictedHandler(handler)
    ;(await import("@/lib/adminEnv")).setAdminEnv("production")
    signIn("alice", live())
    const settled = Promise.allSettled([send()])
    ;(await nth(1)).answer(403, refusal)
    await settled
    expect(handler).toHaveBeenCalledOnce()
  })

  it("does not report a refusal of an account that has since gone", async () => {
    const handler = vi.fn()
    restricted.setAccessRestrictedHandler(handler)
    ;(await import("@/lib/adminEnv")).setAdminEnv("production")
    signIn("alice", live())
    const settled = Promise.allSettled([send()])
    const first = await nth(1)
    replaceInOtherTab("bob", live())
    first.answer(403, refusal)
    await settled
    expect(handler).not.toHaveBeenCalled()
  })

  it("does not report a refusal from the environment left behind", async () => {
    const handler = vi.fn()
    restricted.setAccessRestrictedHandler(handler)
    const { setAdminEnv } = await import("@/lib/adminEnv")
    setAdminEnv("production")
    signIn("alice", live())
    const settled = Promise.allSettled([send()])
    const first = await nth(1)
    setAdminEnv("staging")
    first.answer(403, refusal)
    await settled
    expect(handler).not.toHaveBeenCalled()
  })
})

describe("a stream", () => {
  it("belongs to the account that opened it, not the one that first reads it", async () => {
    signIn("alice", live())
    const stream = api.streamActivity("/thing", { env: "production" })
    replaceInOtherTab("bob", live())
    const settled = Promise.allSettled([stream.next()])
    ;(await nth(1)).answer(401)
    await settled
    expect(summary()).toEqual([["/api/production/thing", null]])
  })
})

describe("a refresh", () => {
  it("is not shared with the account that came next", async () => {
    signIn("alice", dead())
    const stale = Promise.allSettled([api.request("/a", { env: "production" })])
    const aliceRefresh = await nth(1)
    replaceInOtherTab("bob", dead())
    const bob = live()
    const pending = api.request("/b", { env: "production" })
    const bobRefresh = await nth(2)
    expect([aliceRefresh.body, bobRefresh.body]).toEqual([
      JSON.stringify({ refreshToken: "alice-refresh" }),
      JSON.stringify({ refreshToken: "bob-refresh" }),
    ])
    bobRefresh.answer(200, sessionOf("bob", bob))
    const own = await nth(3)
    expect([own.url, own.auth]).toEqual(["/api/production/b", `Bearer ${bob}`])
    own.answer(200)
    await pending
    aliceRefresh.answer(200, sessionOf("alice", live()))
    ;(await nth(4)).answer(401)
    await stale
    expect(sent[3].auth).toBeNull()
    expect(storage.getSession("production")).toEqual(sessionOf("bob", bob))
  })

  it.each([200, 401, 403])("answered %s late leaves the next sign-in of the same admin alone", async (status) => {
    const handler = vi.fn()
    restricted.setAccessRestrictedHandler(handler)
    signIn("alice", dead(), "production", "same-refresh")
    const settled = Promise.allSettled([api.request("/a", { env: "production" })])
    const refresh = await nth(1)
    void storage.endSession(undefined, "production")
    const fresh = live()
    signIn("alice", fresh, "production", "same-refresh")
    refresh.answer(
      status,
      status === 200
        ? sessionOf("alice", live(), "same-refresh")
        : { detail: { code: "access_restricted", reason: "domain" } },
    )
    ;(await nth(2)).answer(401)
    await settled
    expect(storage.getSession("production")?.accessToken).toBe(fresh)
    expect(storage.peekSessionExpired("production")).toBe(false)
    expect(handler).not.toHaveBeenCalled()
  })

  it("gives its token to no waiting request once that sign-in is over", async () => {
    signIn("alice", dead())
    const { setAdminEnv } = await import("@/lib/adminEnv")
    setAdminEnv("production")
    const settled = Promise.allSettled([api.request("/a", { env: "production" })])
    const refresh = await nth(1)
    const renewed = live()
    const bob = sessionOf("bob", live())
    // Between the new token being stored and the waiting request reading it.
    storage.subscribeToSession((session) => {
      if (session?.accessToken === renewed) replaceInOtherTab("bob", bob.accessToken)
    })
    refresh.answer(200, sessionOf("alice", renewed))
    const own = await nth(2)
    expect(own.auth).toBeNull()
    own.answer(401)
    await settled
    expect(sent).toHaveLength(2)
    expect(storage.getSession("production")).toEqual(bob)
  })

  it("made in another tab meanwhile keeps the request authenticated", async () => {
    signIn("alice", dead())
    const pending = api.request("/a", { env: "production" })
    const refresh = await nth(1)
    host.local.set("lemely.session.production", JSON.stringify(sessionOf("alice", live())))
    const renewed = live()
    refresh.answer(200, sessionOf("alice", renewed))
    const own = await nth(2)
    expect(own.auth).toBe(`Bearer ${renewed}`)
    own.answer(200)
    await pending
  })
})

describe("sessionGeneration", () => {
  it("survives a token refresh and changes with every sign-out, even when nobody was signed in", () => {
    const anonymous = storage.sessionGeneration("production")
    storage.clearSession("production")
    expect(storage.sessionGeneration("production")).not.toBe(anonymous)
    signIn("alice", live())
    const alice = storage.sessionGeneration("production")
    signIn("alice", live())
    expect(storage.sessionGeneration("production")).toBe(alice)
    signIn("bob", live())
    expect(storage.sessionGeneration("production")).not.toBe(alice)
  })

  it("is separate in each environment", () => {
    const staging = storage.sessionGeneration("staging")
    signIn("alice", live())
    storage.clearSession("production")
    expect(storage.sessionGeneration("staging")).toBe(staging)
  })

  it("is inert off the admin host, where signing out stores nothing new", async () => {
    await onHost("lemelyig.com")
    const before = storage.sessionGeneration()
    storage.setSession(sessionOf("alice", live()))
    await storage.endAllSessions()
    expect(storage.sessionGeneration()).toBe(before)
    expect([...host.local.keys()]).toEqual([])
  })
})

describe("query clients", () => {
  it("a signed-out account's late writes land in a client nothing reads", async () => {
    const { queryClientFor } = await import("@/lib/queryClient")
    const old = queryClientFor("production")
    const staging = queryClientFor("staging")
    signIn("alice", live())
    void storage.endSession(undefined, "production")
    old.setQueryData(["users"], "alice's")
    expect(queryClientFor("production")).not.toBe(old)
    expect(queryClientFor("production").getQueryData(["users"])).toBeUndefined()
    expect(queryClientFor("staging")).toBe(staging)
  })

  it.each(["here", "in another tab"])("a save paused offline is never sent after a sign-out %s", async (where) => {
    const listeners: ((event: unknown) => void)[] = []
    vi.resetModules()
    vi.stubGlobal("window", { addEventListener: (_type: string, fn: (event: unknown) => void) => listeners.push(fn) })
    storage = await import("@/lib/auth/storage")
    api = await import("@/lib/api")
    const { onlineManager } = await import("@tanstack/react-query")
    const { queryClientFor } = await import("@/lib/queryClient")
    signIn("alice", live())
    const oldValue = host.local.get("lemely.session.production")
    const old = queryClientFor("production")
    onlineManager.setOnline(false)
    void old
      .getMutationCache()
      .build(old, { mutationFn: () => api.request("/write", { method: "POST", env: "production" }) })
      .execute(undefined)
      .catch(() => {})
    await vi.waitFor(() => expect(old.isMutating()).toBe(1))
    if (where === "here") {
      void storage.endSession(undefined, "production")
      signIn("bob", live())
    } else {
      replaceInOtherTab("bob", live())
      const newValue = host.local.get("lemely.session.production")
      for (const fn of listeners) fn({ key: "lemely.session.production", oldValue, newValue })
    }
    onlineManager.setOnline(true)
    await old.resumePausedMutations()
    await queryClientFor("production").resumePausedMutations()
    expect(sent).toEqual([])
  })

  it("keeps its one client off the admin host", async () => {
    await onHost("lemelyig.com")
    const { queryClient, queryClientFor } = await import("@/lib/queryClient")
    queryClient.setQueryData(["x"], 1)
    await storage.endAllSessions()
    expect(queryClientFor(null)).toBe(queryClient)
    expect(queryClient.getQueryData(["x"])).toBeUndefined()
  })
})

/*
 * M3 (final web review): off the admin host there is no generation, so the
 * refresh token alone (`stillOurs` in `performRefresh`) keeps a late refresh
 * answer away from the sign-in that came after it.
 */
describe("a refresh on the public host", () => {
  const PUBLIC_REFUSAL = { detail: { code: "access_restricted", reason: "domain" } }
  const answerFor = (status: number) => (status === 200 ? sessionOf("alice", live()) : PUBLIC_REFUSAL)

  async function lateRefresh(status: number, meanwhile: () => void) {
    await onHost("lemelyig.com")
    const handler = vi.fn()
    restricted.setAccessRestrictedHandler(handler)
    storage.setSession(sessionOf("alice", dead()))
    const settled = Promise.allSettled([api.request("/a")])
    const refresh = await nth(1)
    expect([refresh.url, refresh.body]).toEqual(["/api/auth/refresh", JSON.stringify({ refreshToken: "alice-refresh" })])
    meanwhile()
    refresh.answer(status, answerFor(status))
    ;(await nth(2)).answer(200)
    await settled
    return handler
  }

  it.each([200, 401, 403])("answered %s after a sign-out stores, ends and reports nothing", async (status) => {
    const handler = await lateRefresh(status, () => void storage.endSession())
    expect(storage.getSession()).toBeNull()
    expect(storage.peekSessionExpired()).toBe(false)
    expect(handler).not.toHaveBeenCalled()
  })

  it.each([200, 401, 403])("answered %s after another sign-in leaves that one alone", async (status) => {
    const bob = sessionOf("bob", live())
    const handler = await lateRefresh(status, () => storage.setSession(bob))
    expect(storage.getSession()).toEqual(bob)
    expect(storage.peekSessionExpired()).toBe(false)
    expect(handler).not.toHaveBeenCalled()
  })
})
