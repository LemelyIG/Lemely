import { createElement as h, useEffect, useLayoutEffect, type ReactElement } from "react"
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"
import { installFakeDom, mount, type Mounted } from "./support/fakeDom"

/*
 * Real React over the in-memory DOM: what a tab shows, and keeps, when the
 * session is ended or replaced elsewhere, and what a late sign-in may store.
 */

const dom = installFakeDom()
Object.assign(dom.document.documentElement, { dataset: {} })
afterAll(() => dom.restore())

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

const { act } = await import("react")

type Env = "staging" | "production"
const key = (env: Env) => `lemely.session.${env}`
const sessionOf = (userId: string, accessToken = `${userId}-access`) => ({
  accessToken,
  refreshToken: `${userId}-refresh`,
  userId,
  role: "platform_admin",
})

let host: StubbedHost
let storage: typeof import("@/lib/auth/storage")
let queryClientFor: (typeof import("@/lib/queryClient"))["queryClientFor"]
let adminEnv: typeof import("@/lib/adminEnv")
let auth: typeof import("@/lib/auth/AuthContext")
let AdminRoot: (typeof import("@/portals/admin/environment/AdminRoot"))["AdminRoot"]
let storageListeners: ((event: Partial<StorageEvent>) => void)[]
let view: Mounted | null = null

async function onHost(hostname: string): Promise<void> {
  host = stubHost(hostname)
  storageListeners = []
  Object.assign(window, {
    addEventListener: (type: string, fn: (event: Partial<StorageEvent>) => void) => {
      if (type === "storage") storageListeners.push(fn)
    },
  })
  adminEnv = await import("@/lib/adminEnv")
  storage = await import("@/lib/auth/storage")
  queryClientFor = (await import("@/lib/queryClient")).queryClientFor
  auth = await import("@/lib/auth/AuthContext")
  AdminRoot = (await import("@/portals/admin/environment/AdminRoot")).AdminRoot
}

beforeEach(() => onHost("admin.lemelyig.com"))
afterEach(async () => {
  await view?.unmount()
  view = null
  vi.unstubAllGlobals()
})

/** A write to localStorage made by another tab, with the event this one receives. */
async function otherTab(storageKey: string, newValue: string | null): Promise<void> {
  const oldValue = host.local.get(storageKey) ?? null
  if (newValue === null) host.local.delete(storageKey)
  else host.local.set(storageKey, newValue)
  await act(async () => {
    for (const fn of storageListeners) fn({ key: storageKey, oldValue, newValue })
  })
}
const otherTabSignsOut = async (env: Env) => {
  await otherTab(`${key(env)}.ended`, `marker-${Math.random()}`)
  await otherTab(key(env), null)
}
const otherTabStores = (env: Env, session: unknown) => otherTab(key(env), JSON.stringify(session))

let mounts: number
let user: string | null
let login: ReturnType<(typeof import("@/lib/auth/AuthContext"))["useAuth"]>["login"]
let cachedOnScreen: unknown

async function show(): Promise<void> {
  mounts = 0
  const { useQueryClient } = await import("@tanstack/react-query")
  function Probe(): ReactElement | null {
    const value = auth.useAuth()
    user = value.session?.userId ?? null
    login = value.login
    cachedOnScreen = useQueryClient().getQueryData(["users"])
    useEffect(() => {
      mounts++
    }, [])
    return null
  }
  const tree = h(auth.AuthProvider, { children: h(Probe) })
  view = await mount(dom, h(AdminRoot, null, tree))
}

describe("another tab", () => {
  beforeEach(async () => {
    storage.setSession(sessionOf("alice"), "staging")
    storage.setSession(sessionOf("alice-p"), "production")
    queryClientFor("staging").setQueryData(["users"], "staging data")
    queryClientFor("production").setQueryData(["users"], "production data")
    await show()
  })

  it("signing out signs this tab out, with none of its data left", async () => {
    expect([user, cachedOnScreen, mounts]).toEqual(["alice", "staging data", 1])
    await otherTabSignsOut("staging")
    expect([user, cachedOnScreen, mounts]).toEqual([null, undefined, 2])
    expect(queryClientFor("production").getQueryData(["users"])).toBe("production data")
  })

  it("signing out of the environment not on screen drops only that one's data", async () => {
    await otherTabSignsOut("production")
    expect([user, cachedOnScreen, mounts]).toEqual(["alice", "staging data", 1])
    expect(queryClientFor("production").getQueryData(["users"])).toBeUndefined()
    await act(async () => adminEnv.setAdminEnv("production"))
    expect([user, cachedOnScreen]).toEqual([null, undefined])
  })

  it("signing in as someone else replaces the account and its data", async () => {
    await otherTabStores("staging", sessionOf("bob"))
    expect([user, cachedOnScreen, mounts]).toEqual(["bob", undefined, 2])
    expect(queryClientFor("production").getQueryData(["users"])).toBe("production data")
  })

  it("signing out then in as someone else leaves nothing of the first", async () => {
    await otherTabSignsOut("staging")
    await otherTabStores("staging", sessionOf("bob"))
    expect([user, cachedOnScreen]).toEqual(["bob", undefined])
  })

  it("refreshing the token keeps the account, its data and the page", async () => {
    await otherTabStores("staging", sessionOf("alice", "renewed"))
    expect([user, cachedOnScreen, mounts]).toEqual(["alice", "staging data", 1])
  })

  it("clearing all site data signs out of both", async () => {
    host.local.clear()
    await act(async () => {
      for (const fn of storageListeners) fn({ key: null, oldValue: null, newValue: null })
    })
    expect([user, cachedOnScreen]).toEqual([null, undefined])
    expect(queryClientFor("production").getQueryData(["users"])).toBeUndefined()
  })

  it("writing anything else changes nothing", async () => {
    await otherTab("lemely.theme", "dark")
    expect([user, cachedOnScreen, mounts]).toEqual(["alice", "staging data", 1])
  })
})

describe("an expired session", () => {
  // L2 (final web review): "Your session expired" must not greet an admin whom
  // another tab has already signed back in.
  it("stops saying so once another tab signs in to that environment, and only there", async () => {
    storage.markSessionExpired("platform_admin", "staging")
    storage.markSessionExpired("platform_admin", "production")
    await otherTabStores("production", sessionOf("bob"))
    expect(storage.peekSessionExpired("production")).toBe(false)
    expect(storage.peekSessionExpired("staging")).toBe(true)
  })
})

describe("a session that ends while the page is mounting", () => {
  it("is not left on screen", async () => {
    storage.setSession(sessionOf("alice"), "staging")
    let shown: string | null = null
    function EndsDuringMount(): null {
      shown = auth.useAuth().session?.userId ?? null
      // Layout effects run before the provider's own effect has subscribed.
      useLayoutEffect(() => {
        host.local.delete(key("staging"))
        for (const fn of storageListeners) {
          fn({ key: key("staging"), oldValue: JSON.stringify(sessionOf("alice")), newValue: null })
        }
      }, [])
      return null
    }
    const { QueryClientProvider } = await import("@tanstack/react-query")
    // No AdminRoot: its remount would hide a stale provider.
    const tree = h(auth.AuthProvider, { children: h(EndsDuringMount) })
    view = await mount(dom, h(QueryClientProvider, { client: queryClientFor("staging"), children: tree }))
    expect(shown).toBeNull()
  })
})

describe("a token refresh in this tab", () => {
  it("does not remount the page", async () => {
    storage.setSession(sessionOf("alice"), "staging")
    await show()
    await act(async () => storage.setSession(sessionOf("alice", "renewed"), "staging"))
    expect([user, mounts]).toEqual(["alice", 1])
  })
})

describe("signing in", () => {
  let answer: (status: number, body: unknown) => void

  beforeEach(async () => {
    vi.stubGlobal(
      "fetch",
      () =>
        new Promise<Response>(
          (resolve) => (answer = (status, body) => resolve(new Response(JSON.stringify(body), { status }))),
        ),
    )
    adminEnv.setAdminEnv("production")
    await show()
  })

  let settled: Promise<PromiseSettledResult<unknown>[]>

  async function startLogin(): Promise<void> {
    await act(async () => {
      settled = Promise.allSettled([login.mutateAsync({ email: "a@b.c", password: "p" })])
    })
  }

  async function finishLogin(): Promise<string> {
    let status = ""
    await act(async () => {
      answer(200, sessionOf("alice"))
      status = (await settled)[0].status
    })
    return status
  }

  it("stores the session and shows it, without a remount", async () => {
    await startLogin()
    queryClientFor("staging").setQueryData(["users"], "staging data")
    expect(await finishLogin()).toBe("fulfilled")
    expect(storage.getSession("production")).toEqual(sessionOf("alice"))
    expect([user, mounts]).toEqual(["alice", 1])
    expect(queryClientFor("staging").getQueryData(["users"])).toBe("staging data")
  })

  it("is refused after a sign-out in this tab", async () => {
    await startLogin()
    await act(async () => void storage.endAllSessions())
    expect(await finishLogin()).toBe("rejected")
    expect(storage.hasAnySession()).toBe(false)
    expect(user).toBeNull()
  })

  it("is refused after a sign-out in another tab, where nobody was signed in", async () => {
    await startLogin()
    await otherTab(`${key("production")}.ended`, "marker")
    expect(await finishLogin()).toBe("rejected")
    expect(storage.hasAnySession()).toBe(false)
  })

  it("does not replace an account signed in meanwhile in another tab", async () => {
    await startLogin()
    await otherTabStores("production", sessionOf("bob"))
    expect(await finishLogin()).toBe("rejected")
    expect(storage.getSession("production")).toEqual(sessionOf("bob"))
    expect(user).toBe("bob")
  })

  it("is not affected by the other environment's sign-out", async () => {
    await startLogin()
    await act(async () => void storage.endSession(undefined, "staging"))
    expect(await finishLogin()).toBe("fulfilled")
    expect(user).toBe("alice")
  })
})

describe("off the admin host", () => {
  it("registers only the ordinary session listener", async () => {
    await onHost("lemelyig.com")
    expect(storageListeners).toHaveLength(1)
    const subscriber = vi.fn()
    const unsubscribe = storage.subscribeToSession(subscriber)
    await otherTab(key("staging"), JSON.stringify({ userId: "another-admin" }))
    expect(subscriber).not.toHaveBeenCalled()
    unsubscribe()
  })
})
