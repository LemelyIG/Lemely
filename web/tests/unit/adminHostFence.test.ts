import { createElement, type ReactNode } from "react"
import { prerenderToNodeStream } from "react-dom/static"
import { afterEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"

vi.mock("react-dom", async (original) => ({
  ...(await original<typeof import("react-dom")>()),
  createPortal: (node: ReactNode) => node,
}))

// `RootOutlet` mounts the sign-out question, which reads `AuthProvider`; this test renders the routes without one.
vi.mock("@/components/shell/SignOutConfirm", () => ({ SignOutConfirm: () => null }))

// The first import of the dialog stack is transformed on demand, which is slow on a busy machine.
vi.setConfig({ testTimeout: 30_000 })

const ADMIN = "admin.lemelyig.com"
const PUBLIC = "lemelyig.com"

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function html(node: ReactNode): Promise<string> {
  const { prelude } = await prerenderToNodeStream(node)
  let out = ""
  for await (const chunk of prelude) out += String(chunk)
  return out
}

describe("the admin host serves only admin paths", () => {
  it.each(["/platform", "/platform/", "/platform/waitlist", "/settings/devices", "/settings/profile/", "/settings/notifications", "/settings/install"])(
    "allows %s",
    async (path) => {
      const { isAdminPath } = await import("@/lib/adminPaths")
      expect(isAdminPath(path)).toBe(true)
    },
  )

  it.each(["/", "/landing", "/data", "/waitlist/confirm", "/tutors", "/signup/student", "/verify-email/x", "/join/x", "/reset/x", "/school", "/teacher", "/student", "/platformx", "/settings", "/settings/devices/x", "/nope"])(
    "refuses %s",
    async (path) => {
      const { isAdminPath } = await import("@/lib/adminPaths")
      expect(isAdminPath(path)).toBe(false)
    },
  )

  async function rootAt(host: string, path: string): Promise<{ out: string; at: string }> {
    stubHost(host)
    const { RootOutlet } = await import("@/components/root-outlet")
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom")
    const router = createMemoryRouter(
      [{ element: createElement(RootOutlet), children: [{ path: "*", element: createElement("p", null, "page body") }] }],
      { initialEntries: [path] },
    )
    return { out: await html(createElement(RouterProvider, { router })), at: path }
  }

  it.each(["/landing", "/signup/teacher", "/join/abc", "/nope"])("does not render %s there", async (path) => {
    expect((await rootAt(ADMIN, path)).out).not.toContain("page body")
  })

  it.each(["/platform/schools", "/settings/devices"])("renders %s there", async (path) => {
    expect((await rootAt(ADMIN, path)).out).toContain("page body")
  })

  it.each(["/landing", "/signup/teacher", "/nope"])("leaves %s alone on the public host", async (path) => {
    expect((await rootAt(PUBLIC, path)).out).toContain("page body")
  })
})

describe("dialogs name the environment", () => {
  async function modal(host: string, env: "staging" | "production", props: object = {}): Promise<string> {
    stubHost(host)
    vi.stubGlobal("document", { body: {}, documentElement: { dataset: {} } })
    const { setAdminEnv } = await import("@/lib/adminEnv")
    setAdminEnv(env)
    const { Modal } = await import("@/components/ui/modal")
    const { createMemoryRouter, RouterProvider } = await import("react-router-dom")
    const element = createElement(Modal, { open: true, onClose: () => {}, title: "Edit school", children: "body", ...props })
    return html(createElement(RouterProvider, { router: createMemoryRouter([{ path: "*", element }]) }))
  }

  it.each([["production", "Production"], ["staging", "Staging"]] as const)("shows %s and describes the dialog with it", async (env, label) => {
    const out = await modal(ADMIN, env, { description: "Sure?" })
    const pill = out.match(new RegExp(`<span id="([^"]+)" data-env="${env}"[^>]*>${label}</span>`))
    expect(pill).not.toBeNull()
    const describedBy = out.match(/aria-describedby="([^"]+)"/)![1].split(" ")
    expect(describedBy).toHaveLength(2)
    expect(describedBy).toContain(pill![1])
  })

  it("shows it without a close button or description", async () => {
    const out = await modal(ADMIN, "production", { hideCloseButton: true })
    expect(out).toContain("lm-admin-pill")
    expect(out.match(/aria-describedby="([^"]+)"/)![1].split(" ")).toHaveLength(1)
  })

  it("shows nothing on the public host", async () => {
    const out = await modal(PUBLIC, "production")
    expect(out).toContain("Edit school")
    expect(out).not.toContain("lm-admin-pill")
    expect(out).not.toContain("aria-describedby")
  })
})

describe("waitlist export", () => {
  async function setup(host: string) {
    stubHost(host)
    const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {})
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:csv")
    const fetchMock = vi.fn(async (_url: string) => new Response("a,b", { status: 200 }))
    vi.stubGlobal("fetch", fetchMock)
    return {
      revoke,
      fetchMock,
      env: await import("@/lib/adminEnv"),
      api: await import("@/lib/waitlist-api"),
    }
  }

  it("keeps the public file name", async () => {
    const { api } = await setup(PUBLIC)
    expect(await api.exportWaitlistCsv({})).toEqual({ url: "blob:csv", filename: "lemely-waitlist.csv" })
  })

  it.each(["staging", "production"] as const)("names %s in the file", async (target) => {
    const { api, env, fetchMock } = await setup(ADMIN)
    env.setAdminEnv(target)
    expect(await api.exportWaitlistCsv({})).toEqual({ url: "blob:csv", filename: `lemely-waitlist-${target}.csv` })
    expect(String(fetchMock.mock.calls[0][0])).toContain(`/api/${target}/admin/waitlist/export.csv`)
  })

  it("drops the file when the environment changed while it loaded", async () => {
    const { api, env, revoke, fetchMock } = await setup(ADMIN)
    env.setAdminEnv("staging")
    fetchMock.mockImplementationOnce(async () => {
      env.setAdminEnv("production")
      return new Response("a,b", { status: 200 })
    })
    expect(await api.exportWaitlistCsv({})).toBeNull()
    expect(revoke).toHaveBeenCalledWith("blob:csv")
  })
})
