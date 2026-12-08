import { afterEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"

/*
 * The one value every admin request, session key and query client is picked
 * from. Off the admin host it must be inert.
 */

const load = () => import("@/lib/adminEnv")

afterEach(() => {
  vi.unstubAllGlobals()
})

describe("adminEnv", () => {
  it("leaves every other host on /api", async () => {
    for (const host of ["lemelyig.com", "staging.lemelyig.com", "localhost", "admin.lemelyig.com.evil.com"]) {
      stubHost(host)
      const m = await load()
      expect([m.isAdminHost(), m.activeEnv(), m.apiBase(), m.apiBase("production")]).toEqual([
        false,
        null,
        "/api",
        "/api",
      ])
    }
  })

  it("starts a new tab in staging", async () => {
    stubHost("admin.lemelyig.com")
    const m = await load()
    expect([m.getAdminEnv(), m.apiBase(), m.apiBase("production")]).toEqual([
      "staging",
      "/api/staging",
      "/api/production",
    ])
  })

  it("restores the environment this tab stored before a reload", async () => {
    const { session } = stubHost("admin.lemelyig.com")
    session.set("lemely.admin.env", "production")
    expect((await load()).apiBase()).toBe("/api/production")
  })

  it("treats a stored value it did not write as staging", async () => {
    const { session } = stubHost("admin.lemelyig.com")
    session.set("lemely.admin.env", "../internal")
    expect((await load()).apiBase()).toBe("/api/staging")
  })

  it("keeps the choice per tab, never in localStorage", async () => {
    const { session, local } = stubHost("admin.lemelyig.com")
    const m = await load()
    const seen = vi.fn()
    m.subscribeAdminEnv(seen)
    m.setAdminEnv("production")
    expect(session.get("lemely.admin.env")).toBe("production")
    expect(local.size).toBe(0)
    expect(seen).toHaveBeenCalledOnce()
    session.set("lemely.admin.env", "staging") // devtools edit: memory stays the truth
    expect(m.apiBase()).toBe("/api/production")
  })

  it("marks the document root so CSS can read it", async () => {
    stubHost("admin.lemelyig.com")
    const dataset: Record<string, string> = {}
    vi.stubGlobal("document", { documentElement: { dataset } })
    const m = await load()
    m.setAdminEnv("production")
    expect(dataset.adminEnv).toBe("production")
  })

  it("stops telling a listener that unsubscribed", async () => {
    stubHost("admin.lemelyig.com")
    const m = await load()
    const seen = vi.fn()
    m.subscribeAdminEnv(seen)()
    m.setAdminEnv("production")
    expect(seen).not.toHaveBeenCalled()
  })

  it("works when storage throws", async () => {
    stubHost("admin.lemelyig.com", { throws: true })
    const m = await load()
    m.setAdminEnv("production")
    expect(m.getAdminEnv()).toBe("production")
  })

  it("ignores a switch off the admin host", async () => {
    const { session } = stubHost("lemelyig.com")
    const m = await load()
    m.setAdminEnv("production")
    expect([m.activeEnv(), m.apiBase(), session.size]).toEqual([null, "/api", 0])
  })
})
