import { createElement as h, type ReactElement } from "react"
import { afterAll, afterEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"
import { byTag, byText, click, find, installFakeDom, mount, type Mounted } from "./support/fakeDom"

/*
 * L3 (web re-review): signing out removes the button that held focus, and the
 * browser drops focus to the body. The inline sign-in that replaces the page
 * takes it on its heading, unless something on the page already holds it.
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
vi.mock("@/components/ui/toast", () => ({ useToast: () => ({ toast: () => "", dismiss: () => {} }) }))

vi.setConfig({ testTimeout: 30_000 })

const sessionOf = (userId: string) => ({
  accessToken: `header.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.${userId}`,
  refreshToken: `${userId}-refresh`,
  userId,
  role: "platform_admin",
})

let view: Mounted | null = null

afterEach(async () => {
  await view?.unmount()
  view = null
  vi.unstubAllGlobals()
})

/** The console's sign-out while signed in, the inline sign-in after; plus a control that stays. */
async function show(): Promise<typeof import("@/lib/auth/storage")> {
  stubHost("admin.lemelyig.com")
  vi.stubGlobal("fetch", async () => new Response("{}", { status: 503 }))
  const storage = await import("@/lib/auth/storage")
  storage.setSession(sessionOf("alice"), "staging")
  storage.setSession(sessionOf("alice-p"), "production")
  const auth = await import("@/lib/auth/AuthContext")
  const { AdminRoot } = await import("@/portals/admin/environment/AdminRoot")
  const { AdminSignIn } = await import("@/portals/admin/environment/AdminSignIn")
  const { AdminSignOut } = await import("@/portals/admin/AdminSignOut")
  const { MemoryRouter } = await import("react-router-dom")
  function Gate(): ReactElement {
    const { session } = auth.useAuth()
    return session ? h(AdminSignOut) : h(AdminSignIn)
  }
  // "Stays" sits outside the root, which remounts when a session ends.
  view = await mount(
    dom,
    h(
      "div",
      null,
      h("button", { type: "button" }, "Stays"),
      h(AdminRoot, null, h(auth.AuthProvider, null, h(MemoryRouter, null, h(Gate)))),
    ),
  )
  return storage
}

const heading = () => find(view!.container, byTag("h1"))

describe("the inline sign-in after a sign-out", () => {
  it("takes focus on its heading when the sign-out left it on the body", async () => {
    const storage = await show()
    const signOut = find(view!.container, byText("button", "Sign out"))!
    signOut.focus()
    expect(dom.document.activeElement === signOut).toBe(true)
    await click(signOut)
    await vi.waitFor(() => expect(storage.getSession("staging")).toBeNull())
    await vi.waitFor(() => expect(heading()?.textContent).toBe("Sign in to staging"))
    expect(heading()!.getAttribute("tabindex")).toBe("-1")
    expect(dom.document.activeElement === heading()).toBe(true)
  })

  it("leaves focus where it is when something on the page holds it", async () => {
    const storage = await show()
    const stays = find(view!.container, byText("button", "Stays"))!
    stays.focus()
    const { act } = await import("react")
    await act(async () => storage.endAllSessions())
    await vi.waitFor(() => expect(heading()?.textContent).toBe("Sign in to staging"))
    expect(dom.document.activeElement === stays).toBe(true)
  })
})
