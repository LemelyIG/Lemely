import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Security (M1, final web review): the waitlist CSV is personal data. A file
 * that finishes loading after its account or environment has changed belongs to
 * nobody on screen, so it is thrown away rather than downloaded.
 */

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({
  clearUploadQueue: () => Promise.resolve(),
  clearAllUploads: () => Promise.resolve(),
}))

const sessionOf = (userId: string) => ({
  accessToken: `${userId}-access`,
  refreshToken: `${userId}-refresh`,
  userId,
  role: "platform_admin",
})

let host: StubbedHost
let revoke: ReturnType<typeof vi.spyOn>
let duringLoad: () => void
let api: typeof import("@/lib/waitlist-api")
let storage: typeof import("@/lib/auth/storage")
let adminEnv: typeof import("@/lib/adminEnv")

beforeEach(async () => {
  host = stubHost("admin.lemelyig.com")
  revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {})
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:csv")
  duringLoad = () => {}
  vi.stubGlobal("fetch", async () => {
    duringLoad()
    return new Response("a,b", { status: 200 })
  })
  adminEnv = await import("@/lib/adminEnv")
  storage = await import("@/lib/auth/storage")
  api = await import("@/lib/waitlist-api")
  adminEnv.setAdminEnv("staging")
  storage.setSession(sessionOf("alice"), "staging")
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("a waitlist export", () => {
  it("is kept when nothing changed while it loaded", async () => {
    expect(await api.exportWaitlistCsv({})).toEqual({ url: "blob:csv", filename: "lemely-waitlist-staging.csv" })
    expect(revoke).not.toHaveBeenCalled()
  })

  it("is dropped when another tab signed in someone else meanwhile", async () => {
    duringLoad = () => {
      host.local.set("lemely.session.staging.ended", "marker")
      host.local.set("lemely.session.staging", JSON.stringify(sessionOf("bob")))
    }
    expect(await api.exportWaitlistCsv({})).toBeNull()
    expect(revoke).toHaveBeenCalledWith("blob:csv")
  })

  it("is dropped when this tab signed out meanwhile", async () => {
    duringLoad = () => void storage.endSession(undefined, "staging")
    expect(await api.exportWaitlistCsv({})).toBeNull()
    expect(revoke).toHaveBeenCalledWith("blob:csv")
  })

  it("is dropped when the console switched away and back meanwhile", async () => {
    duringLoad = () => {
      adminEnv.setAdminEnv("production")
      adminEnv.setAdminEnv("staging")
    }
    expect(await api.exportWaitlistCsv({})).toBeNull()
    expect(revoke).toHaveBeenCalledWith("blob:csv")
  })
})
