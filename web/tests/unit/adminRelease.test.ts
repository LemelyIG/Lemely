import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ReleaseChangeset, ReleasePreview, ReleaseSummary, RollbackPreview, Transfer } from "@/lib/adminRelease"
import { stubHost } from "./support/adminHost"

/*
 * The release routes' final shapes (client-contract-releases.md, Task 9 routes):
 * numbers are numbers, the R-0004 label is its own field, kept is a list, and
 * each call names its environment. Fixtures are the server's DTOs as written in
 * lemely/web/schemas_admin_release.py and schemas_admin_reference.py.
 */

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

type Env = "staging" | "production"

const transfer = {
  id: "t-1",
  status: "committed",
  missingChunks: [{ dataset: "mark_schemes", seq: 2, sha256: "c2" }],
  files: [
    { sha256: "f1", bytes: null, status: "needed", error: null },
    { sha256: "f2", bytes: 20, status: "promoted", error: null },
  ],
  changesetId: "cs-4",
  releaseNo: 4,
  expiresAt: "2026-12-05T10:00:00Z",
} satisfies Transfer

const preview = {
  previewSha256: "p-1",
  nextReleaseNo: 4,
  label: "R-0004",
  counts: { grade_boundaries: { added: 3, changed: 1, removed: 0, drift: 2, kept: 1 } },
  samples: [
    {
      dataset: "grade_boundaries",
      key: { subject: "0580", paper: "42" },
      keyId: "k-1",
      category: "changed",
      live: { row: { a: 70 }, owner: null },
      target: { a: 72 },
      note: null,
    },
  ],
  checks: [{ code: "sources", level: "ok", message: "Every row cites a source", count: 0 }],
  issues: [{ dataset: "grade_boundaries", key: { subject: "0580" }, field: "a", message: "Above the paper's maximum." }],
  impact: { students: 1240, subjects: 3 },
  driftSha256: "d-1",
  removalsSha256: null,
  committable: true,
} satisfies ReleasePreview

const blocker = { dataset: "mark_schemes", key: { paper: "0580/42" }, keyId: "k-9", reason: "in_use", byRelease: 5, message: "Marked papers use it." } as const

const changeset = {
  id: "cs-4",
  position: 9,
  kind: "release",
  datasets: ["grade_boundaries"],
  summary: { grade_boundaries: { added: 3, changed: 1, removed: 0 } },
  reason: "",
  requestId: "t-1",
  revertsId: null,
  rolledBackBy: null,
  createdBy: "ada",
  createdAt: "2026-12-04T10:00:00+00:00",
  releaseNo: 4,
  kept: [blocker],
  status: "live",
  revertTargetId: "cs-4",
} satisfies ReleaseChangeset

const rollbackPreview = {
  previewSha256: "rp-1",
  counts: { undoable: 7, blocked: 1 },
  blocked: [blocker],
} satisfies RollbackPreview

const summary = {
  environment: "production",
  writable: false,
  schemaRevision: "0066",
  referenceVersion: 12,
  datasets: [],
  schemaVersions: { grade_boundaries: 1, mark_schemes: 2 },
  liveRelease: { no: 4, label: "R-0004", at: "2026-12-04T10:00:00+00:00", by: "ada" },
} satisfies ReleaseSummary

interface Call {
  env: Env
  method: string
  path: string
  headers: Record<string, string>
  body: string
}
let calls: Call[]
let answer: (call: Call) => Response
let release: typeof import("@/lib/adminRelease")
const json = (status: number, body: unknown, headers: Record<string, string> = {}) => new Response(JSON.stringify(body), { status, headers })

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date", "performance", "setTimeout", "clearTimeout"] })
  stubHost("admin.lemelyig.com")
  calls = []
  answer = () => json(200, {})
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const [, env, path] = url.match(/^\/api\/(staging|production)(.*)$/) ?? []
    const call = { env: env as Env, method: init.method ?? "GET", path, headers: { ...(init.headers as Record<string, string>) }, body: typeof init.body === "string" ? init.body : "" }
    calls.push(call)
    return call.path === "/auth/reauth" ? json(200, { elevatedToken: "elev-1", expiresInSeconds: 600 }) : answer(call)
  })
  const storage = await import("@/lib/auth/storage")
  const token = `h.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.s`
  for (const env of ["staging", "production"] as const) storage.setSession({ accessToken: token, refreshToken: `r-${env}`, userId: "ada", role: "platform_admin" }, env)
  release = await import("@/lib/adminRelease")
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe("release shapes", () => {
  it("names a release from its number, and counts kept rows from the list", () => {
    expect(release.releaseLabel(4)).toBe("R-0004")
    expect(release.releaseLabel(12345)).toBe("R-12345")
    expect(release.keptCount(changeset)).toBe(1)
    expect(release.keptCount({ ...changeset, kept: null })).toBe(0)
  })

  it("reads the transfer, the preview and its rows from production as the server writes them", async () => {
    const path = "/admin/reference/release/transfers/t-1"
    answer = (call) => {
      if (call.method === "GET" && call.path === path) return json(200, transfer)
      if (call.method === "POST" && call.path === `${path}/preview`) return json(200, preview)
      if (call.method === "GET" && call.path === `${path}/rows?dataset=grade_boundaries&category=drift&page=2&pageSize=50&listSha256=d-1`) {
        return json(200, { rows: preview.samples, total: 51, page: 2 })
      }
      throw new Error(`Unexpected request: ${call.method} ${call.path}`)
    }
    expect(await release.getTransfer("t-1")).toEqual(transfer)
    expect(await release.previewTransfer("t-1", { driftSha256: "d-1", removalsSha256: null })).toEqual(preview)
    const page = await release.listTransferRows("t-1", { dataset: "grade_boundaries", category: "drift", page: 2, pageSize: 50, listSha256: "d-1" })
    expect(page.rows[0].keyId).toBe("k-1")
    expect(calls.map((c) => c.env)).toEqual(["production", "production", "production"])
    // Both accept keys are always sent, null included.
    expect(JSON.parse(calls[1].body)).toEqual({ accept: { driftSha256: "d-1", removalsSha256: null } })
  })

  it("reads the summary and the history from the environment it is asked for", async () => {
    answer = (call) => (call.path.startsWith("/admin/reference/changesets") ? json(200, { rows: [changeset], total: 1, page: 2 }) : json(200, summary))
    expect(await release.getReleaseSummary("staging")).toEqual(summary)
    expect((await release.listReleaseChangesets(2, "production")).rows).toEqual([changeset])
    expect(calls.map((c) => [c.env, c.path])).toEqual([
      ["staging", "/admin/reference/summary"],
      ["production", "/admin/reference/changesets?page=2"],
    ])
  })
})

describe("rollback", () => {
  it("previews with an empty body in the environment named", async () => {
    answer = () => json(200, rollbackPreview)
    expect(await release.previewRollback("cs-4", "staging")).toEqual(rollbackPreview)
    expect(calls[0]).toMatchObject({ env: "staging", method: "POST", path: "/admin/reference/changesets/cs-4/rollback/preview", body: "{}" })
  })

  it("rolls back in production with the preview hash, the elevated header, and keepBlocked false unless chosen", async () => {
    const elevation = await import("@/lib/elevation")
    await elevation.reauth("production", "pw")
    answer = () => json(201, { ...changeset, kind: "rollback", status: null })
    await release.rollbackInProduction("cs-4", { requestId: "r-1", previewSha256: "rp-1" })
    await release.rollbackInProduction("cs-4", { requestId: "r-2", previewSha256: "rp-1", keepBlocked: true })
    const sent = calls.filter((c) => c.path === "/admin/reference/changesets/cs-4/rollback")
    expect(sent.map((c) => [c.env, c.headers["X-Lemely-Elevated"]])).toEqual([
      ["production", "elev-1"],
      ["production", "elev-1"],
    ])
    expect(JSON.parse(sent[0].body)).toEqual({ requestId: "r-1", previewSha256: "rp-1", keepBlocked: false })
    expect(JSON.parse(sent[1].body)).toEqual({ requestId: "r-2", previewSha256: "rp-1", keepBlocked: true })
  })

  it("reads the wait from a 429, from the body or the header", async () => {
    answer = () => json(429, { detail: { code: "too_many_requests", retryAfterSeconds: 4 } })
    const fromBody = await release.previewRollback("cs-4", "production").catch((err: unknown) => err)
    expect(release.previewWait(fromBody)).toBe(4)
    answer = () => json(429, { detail: { code: "too_many_requests" } }, { "Retry-After": "3" })
    const fromHeader = await release.previewRollback("cs-4", "production").catch((err: unknown) => err)
    expect(release.previewWait(fromHeader)).toBe(3)
    answer = () => json(409, { detail: { code: "preview_stale" } })
    expect(release.previewWait(await release.previewRollback("cs-4", "production").catch((err: unknown) => err))).toBeNull()
  })
})

describe("busy", () => {
  it("knows busy_retry by its code, 503 in production and 409 in staging", async () => {
    const { ApiError } = await import("@/lib/api")
    expect(release.isBusy(new ApiError(503, "x", { code: "busy_retry" }))).toBe(true)
    expect(release.isBusy(new ApiError(409, "x", { code: "busy_retry" }))).toBe(true)
    expect(release.isBusy(new ApiError(409, "x", { code: "preview_stale" }))).toBe(false)
    expect(release.isBusy(new ApiError(503, "x", { code: "copy_failed" }))).toBe(false)
  })
})
