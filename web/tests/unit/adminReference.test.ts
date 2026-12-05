import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubHost } from "./support/adminHost"

vi.mock("@/lib/offline/queryPersister", () => ({ persister: { removeClient: () => Promise.resolve() } }))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

let ref: typeof import("@/lib/adminReference")
let api: typeof import("@/lib/api")
let adminEnv: typeof import("@/lib/adminEnv")
let sent: { method: string; url: string; body: unknown }[]
let answer: () => Response | Promise<Response>

beforeEach(async () => {
  stubHost("admin.lemelyig.com")
  sent = []
  answer = () => new Response("{}", { status: 200 })
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    sent.push({ method: init.method ?? "GET", url, body: init.body === undefined ? undefined : JSON.parse(String(init.body)) })
    return await answer()
  })
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:x")
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue(undefined)
  adminEnv = await import("@/lib/adminEnv")
  const storage = await import("@/lib/auth/storage")
  api = await import("@/lib/api")
  ref = await import("@/lib/adminReference")
  for (const env of ["staging", "production"] as const) {
    storage.setSession({ accessToken: `t-${env}`, refreshToken: null, userId: "a", role: "platform_admin" }, env)
  }
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const ROOT = "/api/staging/admin/reference"

describe("the HTTP contract", () => {
  const key = { kind: "component", subjectCode: "0580" }
  const calls: [string, () => Promise<unknown>, string, string, unknown?][] = [
    ["summary", () => ref.getReferenceSummary(), "GET", "/summary"],
    ["rows", () => ref.listReferenceRows("exam_dates", {}), "GET", "/exam_dates/rows"],
    [
      "filtered rows",
      () => ref.listReferenceRows("exam_dates", { subject: "0580", session: "s24", status: "draft", source: "admin", q: "a&b", sort: "zone", dir: "desc", page: 2, pageSize: 50 }),
      "GET",
      "/exam_dates/rows?subject=0580&session=s24&status=draft&source=admin&q=a%26b&sort=zone&dir=desc&page=2&pageSize=50",
    ],
    ["empty filters are left out", () => ref.listReferenceRows("catalogue", { q: "", subject: undefined, page: 1 }), "GET", "/catalogue/rows?page=1"],
    ["coverage", () => ref.getReferenceCoverage("mark_schemes"), "GET", "/mark_schemes/coverage"],
    ["history", () => ref.listChangesets(3), "GET", "/changesets?page=3"],
    ["one changeset", () => ref.getChangeset("c/1", 1), "GET", "/changesets/c%2F1?page=1"],
    ["file link", () => ref.getCorpusFileLink("ab".repeat(32)), "GET", `/corpus_files/${"ab".repeat(32)}/link`],
    ["drafts", () => ref.listDrafts(1), "GET", "/drafts?page=1"],
    ["discard", () => ref.discardDraft("d1", 4), "DELETE", "/drafts/d1?revision=4"],
    [
      "save",
      () => ref.saveDraft("catalogue", { op: "delete", key, baseSha256: null, origin: "admin" }),
      "POST",
      "/catalogue/drafts",
      { op: "delete", key, baseSha256: null, origin: "admin" },
    ],
    ["preview", () => ref.previewImport("catalogue", { format: "csv", content: "x" }), "POST", "/catalogue/import?dryRun=true", { format: "csv", content: "x" }],
    [
      "import",
      () => ref.commitImport("catalogue", { format: "csv", content: "x", previewSha256: "p" }),
      "POST",
      "/catalogue/import",
      { format: "csv", content: "x", previewSha256: "p" },
    ],
    ["publish", () => ref.publishDrafts({ requestId: "r", drafts: [{ id: "d", revision: 1 }] }), "POST", "/publish", { requestId: "r", drafts: [{ id: "d", revision: 1 }] }],
    ["rollback", () => ref.rollbackChangeset("c", { requestId: "r", reason: "why" }), "POST", "/changesets/c/rollback", { requestId: "r", reason: "why" }],
  ]
  it.each(calls)("%s", async (_name, call, method, path, body) => {
    await call()
    expect(sent).toEqual([{ method, url: `${ROOT}${path}`, body }])
  })

  it("sends a call to the environment it names, whatever is in force", async () => {
    await ref.getReferenceSummary({ env: "production" })
    expect(sent[0].url).toBe("/api/production/admin/reference/summary")
  })

  it("never turns a failed read into data", async () => {
    answer = () => Promise.reject(new TypeError("down"))
    await expect(ref.getReferenceSummary()).rejects.toMatchObject({ status: 0 })
  })
})

describe("exportReference", () => {
  it("names the file after the dataset and environment", async () => {
    expect(await ref.exportReference("grade_boundaries", "csv")).toEqual({ url: "blob:x", filename: "lemely-grade-boundaries-staging.csv" })
    expect(sent[0].url).toBe(`${ROOT}/grade_boundaries/export?format=csv`)
  })

  it("drops a file the admin has switched away from, even after switching back", async () => {
    answer = () => {
      adminEnv.setAdminEnv("production")
      adminEnv.setAdminEnv("staging")
      return new Response("{}")
    }
    expect(await ref.exportReference("catalogue", "json")).toBeNull()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x")
  })
})

describe("the routes contract", () => {
  it("sends a row's key as one URL-encoded JSON object", async () => {
    const wanted = { kind: "component", subjectCode: "0580", zone: "3 & 4", paperVariant: 22 }
    await ref.getReferenceRow("exam_dates", wanted)
    const url = new URL(sent[0].url, "https://admin.lemelyig.com")
    expect(url.pathname).toBe(`${ROOT}/exam_dates/row`)
    expect([...url.searchParams.keys()]).toEqual(["key"])
    expect(JSON.parse(url.searchParams.get("key")!)).toEqual(wanted)
    expect(sent[0].url).not.toMatch(/[ &]4|"/)
  })

  it("reads a changeset as flat fields with its paged rows", async () => {
    const detail: import("@/lib/adminReference").ChangesetDetail = {
      id: "c1", position: 1, kind: "publish", datasets: ["exam_dates"], summary: { exam_dates: { added: 1, changed: 0, removed: 0 } },
      reason: "", requestId: "r", revertsId: null, rolledBackBy: null, createdBy: null, createdAt: "2026-12-03T00:00:00Z",
      rows: [{ dataset: "exam_dates", key: { subjectCode: "9001" }, before: null, after: { row: { subjectCode: "9001" }, owner: null } }],
      total: 1, page: 1,
    }
    answer = () => new Response(JSON.stringify(detail))
    expect(await ref.getChangeset("c1", 1)).toEqual(detail)
  })

  it.each([
    [500, { code: "internal" }, "internal"],
    [404, { detail: { code: "dataset_unavailable" } }, "dataset_unavailable"],
    [404, { detail: { code: "not_found" } }, "not_found"],
    [422, { detail: { code: "invalid", field: "session" } }, "invalid"],
    [413, { detail: { code: "too_large" } }, "too_large"],
    [409, { detail: { code: "busy_retry" } }, "busy_retry"],
  ])("reads the code of a %i answer", async (status, body, code) => {
    answer = () => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } })
    const err = await ref.getReferenceCoverage("catalogue").catch((caught: unknown) => caught)
    expect(err).toBeInstanceOf(api.ApiError)
    expect(ref.referenceErrorCode(err)).toBe(code)
  })
})

describe("referenceErrorCode", () => {
  it("reads a flat body, a detail body, and nothing else", () => {
    expect(ref.referenceErrorCode(new api.ApiError(409, "x", undefined, undefined, { code: "busy_retry" }))).toBe("busy_retry")
    expect(ref.referenceErrorCode(new api.ApiError(409, "x", { code: "row_changed" }))).toBe("row_changed")
    expect(ref.referenceErrorCode(new api.ApiError(409, "x", "plain"))).toBeNull()
    expect(ref.referenceErrorCode(new Error("x"))).toBeNull()
  })
})
