import { existsSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { createElement as h, type ReactElement } from "react"
import { afterAll, afterEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"
import { byText, click, find, installFakeDom, mount, type Mounted } from "./support/fakeDom"

/*
 * M2 (final web review): the admin console had no way to sign out. Its footer
 * now has one. It ends every environment's session in this browser, works with
 * the API down (signing out is local), and on the public host lands on /login.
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

vi.setConfig({ testTimeout: 30_000 })

const sessionOf = (userId: string) => ({
  accessToken: `header.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.${userId}`,
  refreshToken: `${userId}-refresh`,
  userId,
  role: "platform_admin",
})

let view: Mounted | null = null
let path = ""
let fetched: string[]

afterEach(async () => {
  await view?.unmount()
  view = null
  vi.unstubAllGlobals()
})

async function show(hostname: string) {
  stubHost(hostname)
  fetched = []
  // The API is down: nothing about signing out may depend on it.
  vi.stubGlobal("fetch", async (url: string) => {
    fetched.push(String(url))
    return new Response("{}", { status: 503 })
  })
  const storage = await import("@/lib/auth/storage")
  const auth = await import("@/lib/auth/AuthContext")
  const { QueryClientProvider } = await import("@tanstack/react-query")
  const { queryClientFor } = await import("@/lib/queryClient")
  const { MemoryRouter, useLocation } = await import("react-router-dom")
  const { AdminSignOut } = await import("@/portals/admin/AdminSignOut")
  function Where(): ReactElement | null {
    path = useLocation().pathname
    return null
  }
  return { storage, auth, QueryClientProvider, queryClientFor, MemoryRouter, Where, AdminSignOut }
}

describe("the admin console's sign-out", () => {
  it("signs out of both environments on the admin host, with the API down, and stays put", async () => {
    const { storage, auth, QueryClientProvider, queryClientFor, MemoryRouter, Where, AdminSignOut } =
      await show("admin.lemelyig.com")
    storage.setSession(sessionOf("alice"), "staging")
    storage.setSession(sessionOf("alice-p"), "production")
    view = await mount(
      dom,
      h(
        QueryClientProvider,
        { client: queryClientFor("staging") },
        h(
          auth.AuthProvider,
          null,
          h(MemoryRouter, { initialEntries: ["/platform/waitlist"] }, h(AdminSignOut), h(Where)),
        ),
      ),
    )
    const button = find(view.container, byText("button", "Sign out"))
    expect(button).not.toBeNull()
    await click(button!)
    await vi.waitFor(() =>
      expect([storage.getSession("staging"), storage.getSession("production")]).toEqual([null, null]),
    )
    expect(storage.peekSessionExpired("staging")).toBe(false)
    expect(storage.peekSessionExpired("production")).toBe(false)
    // The guard signs in inline here; there is no /login on this host.
    expect(path).toBe("/platform/waitlist")
    expect(fetched).toEqual([])
  })

  it("lands on /login on the public host, as a sign-out and not an expiry", async () => {
    const { storage, auth, QueryClientProvider, queryClientFor, MemoryRouter, Where, AdminSignOut } =
      await show("lemelyig.com")
    storage.setSession(sessionOf("alice"))
    view = await mount(
      dom,
      h(
        QueryClientProvider,
        { client: queryClientFor(null) },
        h(auth.AuthProvider, null, h(MemoryRouter, { initialEntries: ["/school"] }, h(AdminSignOut), h(Where))),
      ),
    )
    await click(find(view.container, byText("button", "Sign out"))!)
    await vi.waitFor(() => expect(path).toBe("/login"))
    expect(storage.getSession()).toBeNull()
    expect(storage.peekSessionExpired()).toBe(false)
  })
})

describe("its place in the footer", () => {
  const source = (() => {
    const file = join(import.meta.dirname, "../../src/portals/admin/index.tsx")
    return existsSync(file) ? readFileSync(file, "utf8") : ""
  })()
  const own = (() => {
    const file = join(import.meta.dirname, "../../src/portals/admin/AdminSignOut.tsx")
    return existsSync(file) ? readFileSync(file, "utf8") : ""
  })()

  it("sits in the footer both the sidebar and the drawer render", () => {
    const footer = source.slice(source.indexOf("function SidebarFooter"), source.indexOf("function hasEnvChrome"))
    expect(footer).toContain("<AdminSignOut />")
    expect(source).toContain("<SidebarFooter lane={lane} />")
    expect(source).toContain("footer={<SidebarFooter lane={lane} />}")
  })

  it("uses the shared button, the Phosphor icon, and names no environment", () => {
    expect(own).toMatch(/from "@\/components\/ui\/button"/)
    expect(own).toMatch(/SignOut/)
    expect(own).not.toMatch(/staging|production/i)
  })
})
