import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AnomalyAck, AnomalyRule, Finding, ReferenceRow } from "@/lib/adminReference"
import { stubHost } from "./support/adminHost"

/*
 * Phase 4 Task 13 (client-contract-automations.md): the anomaly finder. Every
 * rule reads as plain words; marking a finding expected needs a reason, is
 * bound to staging and can be undone; a Fix saves its draft as `anomaly_fix`.
 */

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

type Env = "staging" | "production"

const PAPER = { board: "cie", subjectCode: "0580", sessionMonth: "may_june", sessionYear: 2025, paperNumber: 4, paperVariant: 2 }
const SHA = "a".repeat(64)

const finding = (rule: AnomalyRule, extra: Partial<Finding> = {}): Finding => ({
  rule,
  severity: "high",
  dataset: "grade_boundaries",
  key: { kind: "component", ...PAPER },
  keyId: "k1",
  detail: {},
  findingSha256: SHA,
  sourceUrl: null,
  ...extra,
})

const ack = (extra: Partial<AnomalyAck> = {}): AnomalyAck => ({
  id: "ack-1",
  rule: "row_unverified",
  dataset: "grade_boundaries",
  key: PAPER,
  keyId: "k1",
  findingSha256: SHA,
  reason: "Cambridge confirmed it",
  ackedBy: "ada",
  ackedByName: "Ada",
  createdAt: "2026-12-05T09:00:00Z",
  ...extra,
})

interface Call {
  env: Env
  method: string
  path: string
  body: string
}
let calls: Call[]
let answer: (call: Call) => Response
let api: typeof import("@/lib/adminReference")
let model: typeof import("@/portals/admin/screens/reference/anomalyModel")
let drafts: typeof import("@/portals/admin/screens/reference/draftModel")
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

beforeEach(async () => {
  vi.resetModules()
  const host = stubHost("admin.lemelyig.com")
  host.session.set("lemely.admin.env", "staging")
  calls = []
  answer = () => json(200, {})
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const [, env, path] = url.match(/^\/api\/(staging|production)(.*)$/) ?? []
    const call = { env: env as Env, method: init.method ?? "GET", path, body: typeof init.body === "string" ? init.body : "" }
    calls.push(call)
    return answer(call)
  })
  const storage = await import("@/lib/auth/storage")
  const token = `h.${Buffer.from(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 })).toString("base64url")}.s`
  for (const env of ["staging", "production"] as const) storage.setSession({ accessToken: token, refreshToken: `r-${env}`, userId: "ada", role: "platform_admin" }, env)
  ;(await import("@/lib/adminEnv")).setAdminEnv("staging")
  api = await import("@/lib/adminReference")
  model = await import("@/portals/admin/screens/reference/anomalyModel")
  drafts = await import("@/portals/admin/screens/reference/draftModel")
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe("anomaly calls", () => {
  it("lists, marks expected and undoes through the reference routes", async () => {
    answer = (call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : call.method === "POST" ? json(201, ack()) : json(200, {}))
    await api.listAnomalies({ page: 2, includeAcked: false })
    await api.ackFinding({ rule: "row_unverified", dataset: "grade_boundaries", key: PAPER, findingSha256: SHA, reason: "ok" }, { env: "staging" })
    await api.unackFinding("ack 1", { env: "staging" })
    expect(calls.map(({ env, method, path }) => [env, method, path])).toEqual([
      ["staging", "GET", "/admin/reference/anomalies?page=2&includeAcked=false"],
      ["staging", "POST", "/admin/reference/anomalies/ack"],
      ["staging", "DELETE", "/admin/reference/anomalies/ack/ack%201"],
    ])
    expect(JSON.parse(calls[1].body)).toEqual({ rule: "row_unverified", dataset: "grade_boundaries", key: PAPER, findingSha256: SHA, reason: "ok" })
  })
})

describe("anomaly wording", () => {
  const cases: [Finding, string][] = [
    [finding("boundary_outlier", { detail: { maxMark: 130, outliers: [{ grade: "B", mark: 68, mean: 59, previous: [58, 59, 60] }] } }), "Grade B sits 9 marks above recent sessions"],
    [finding("boundary_grades", { detail: { thresholds: { A: 50 }, maxMark: 80, outOfOrder: [], aboveMax: [], missingGrades: ["A*"] } }), "A* threshold is blank"],
    [finding("dataset_empty", { key: {}, keyId: null }), "No grade boundaries loaded"],
    [finding("corpus_object", { dataset: "corpus_files", key: { sha256: SHA }, detail: { result: "missing" } }), "A stored file is missing"],
    [finding("scheme_total", { severity: "medium", dataset: "mark_schemes", key: PAPER, detail: { maximumMark: 80, totalMarks: 78 } }), "Scheme total does not match the paper"],
    [finding("source_broken", { severity: "medium", detail: { url: "https://example.org/gt.pdf" } }), "Source link no longer opens"],
    [finding("scheme_missing", { severity: "medium", dataset: "mark_schemes", key: PAPER, keyId: null }), "Paper has no mark scheme"],
    [finding("paper_file_missing", { severity: "medium", dataset: "corpus_files", key: PAPER, keyId: null }), "Paper file is missing"],
    [finding("corpus_unlinked", { severity: "low", dataset: "corpus_files", key: { sha256: SHA }, detail: { kind: "ms" } }), "A stored file isn't linked to a paper"],
    [finding("row_unverified", { severity: "low", detail: { verified: false } }), "Row isn't verified yet"],
    [finding("zone_dates", { severity: "low", dataset: "exam_dates", key: { subjectCode: "0606", sessionMonth: "may_june", sessionYear: 2027, paperVariant: 2 }, detail: { dates: { "1": "2027-05-11", "2": "2027-05-11", "6": "2027-05-12" } } }), "Zone 6 is 1 day later than the other zones"],
    [finding("session_missing", { severity: "low", key: { subjectCode: "0580", session: "w25" }, keyId: null, detail: { have: 0, expected: 12 } }), "0580 w25 isn't loaded"],
  ]

  it("has one plain title per rule, from the rule id", () => {
    expect(new Set(cases.map(([f]) => f.rule)).size).toBe(api.ANOMALY_RULES.length)
    for (const [f, title] of cases) expect(model.findingCopy(f).title, f.rule).toBe(title)
    for (const [f] of cases) expect(model.findingCopy(f).body.length, f.rule).toBeGreaterThan(10)
  })

  it("says the numbers behind a title", () => {
    expect(model.findingCopy(cases[0][0]).body).toBe("0580/42 · s25 sets B at 68. The same component averaged 59 across its last 3 sessions, which usually means a slip while reading the source.")
    expect(model.findingCopy(cases[4][0]).body).toBe("The scheme adds up to 78 marks, but the paper is out of 80.")
    expect(model.findingCopy(finding("boundary_grades", { detail: { thresholds: {}, maxMark: 80, outOfOrder: ["C"], aboveMax: [], missingGrades: [] } })).title).toBe("Grades are out of order")
    expect(model.findingCopy(finding("corpus_object", { detail: { result: "mismatch" } })).title).toBe("A stored file doesn't match its record")
  })

  it("names severity in words, never by colour alone", () => {
    expect(model.SEVERITY_LABEL).toEqual({ high: "High", medium: "Medium", low: "Low" })
  })

  it("offers Fix only in staging, on a row that exists and that a person can edit", () => {
    expect(model.canFix(finding("boundary_outlier"), "staging")).toBe(true)
    expect(model.canFix(finding("source_broken", { dataset: "mark_schemes" }), "staging")).toBe(true)
    expect(model.canFix(finding("boundary_outlier"), "production")).toBe(false)
    expect(model.canFix(finding("dataset_empty", { key: {}, keyId: null }), "staging")).toBe(false)
    expect(model.canFix(finding("scheme_missing", { keyId: "k1" }), "staging")).toBe(false)
    expect(model.canFix(finding("row_unverified", { keyId: null }), "staging")).toBe(false)
  })

  it("opens Fix only in the environment the screen started in, and only where writing is allowed", () => {
    const outlier = finding("boundary_outlier")
    expect(model.fixSheet(outlier, { writable: true, started: "staging", active: "staging" })).toEqual({
      kind: "edit",
      dataset: "grade_boundaries",
      row: { key: outlier.key, keyId: outlier.keyId },
      origin: "anomaly_fix",
    })
    // The tab moved to production after the screen drew: nothing opens.
    expect(model.fixSheet(outlier, { writable: true, started: "staging", active: "production" })).toBeNull()
    expect(model.fixSheet(outlier, { writable: false, started: "staging", active: "staging" })).toBeNull()
    expect(model.fixSheet(finding("row_unverified", { keyId: null }), { writable: true, started: "staging", active: "staging" })).toBeNull()
  })

  it("opens the review from ?review=1 only where writing is allowed, and drops the flag", async () => {
    const { reviewOnArrival } = await import("@/portals/admin/screens/reference/referenceModel")
    const asked = new URLSearchParams("dataset=mark_schemes&review=1")
    expect(reviewOnArrival(asked, true)?.toString()).toBe("dataset=mark_schemes")
    expect(reviewOnArrival(asked, false)).toBeNull()
    expect(reviewOnArrival(new URLSearchParams("dataset=mark_schemes"), true)).toBeNull()
    expect(reviewOnArrival(new URLSearchParams("review=yes"), true)).toBeNull()
  })

  it("links a source only when it is a plain https address", () => {
    expect(model.sourceLink("https://example.org/a.pdf")).toBe("https://example.org/a.pdf")
    expect(model.sourceLink("http://example.org/a.pdf")).toBeNull()
    expect(model.sourceLink("javascript:alert(1)")).toBeNull()
    expect(model.sourceLink("https://user:pw@example.org/")).toBeNull()
    expect(model.sourceLink(null)).toBeNull()
  })
})

describe("marking a finding expected", () => {
  it("asks for a reason the server will take: trimmed, not blank, at most 2000 characters", () => {
    expect(model.reasonProblem("   ")).toBe("Say why this is expected.")
    expect(model.reasonProblem(`  ${"x".repeat(2000)}  `)).toBeNull()
    expect(model.reasonProblem("x".repeat(2001))).toBe("Keep the reason to 2,000 characters or fewer.")
    expect(model.ackBody(finding("row_unverified"), "  Cambridge said so  ")).toMatchObject({ reason: "Cambridge said so", findingSha256: SHA })
  })

  it("sends nothing outside staging, nor once the tab has moved from the environment it started in", async () => {
    await expect(drafts.markExpected("production", finding("row_unverified"), "fine")).rejects.toMatchObject({ name: "EnvironmentMovedError" })
    ;(await import("@/lib/adminEnv")).setAdminEnv("production")
    await expect(drafts.markExpected("staging", finding("row_unverified"), "fine")).rejects.toMatchObject({ name: "EnvironmentMovedError" })
    await expect(drafts.undoExpected("staging", "ack-1")).rejects.toMatchObject({ name: "EnvironmentMovedError" })
    // Production throughout: still refused, since findings are only marked in staging.
    await expect(drafts.markExpected("production", finding("row_unverified"), "fine")).rejects.toMatchObject({ name: "EnvironmentMovedError" })
    await expect(drafts.undoExpected("production", "ack-1")).rejects.toMatchObject({ name: "EnvironmentMovedError" })
    expect(calls).toEqual([])
  })

  it("refuses a blank reason without asking the server", async () => {
    await expect(drafts.markExpected("staging", finding("row_unverified"), "  ")).rejects.toThrow("Say why this is expected.")
    expect(calls).toEqual([])
  })

  it("marks in staging and undoes the same mark", async () => {
    answer = (call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : json(201, ack({ id: "ack-7" })))
    const done = await drafts.markExpected("staging", finding("row_unverified"), "fine")
    expect(done.id).toBe("ack-7")
    await drafts.undoExpected("staging", done.id)
    expect(calls.map(({ env, method, path }) => [env, method, path])).toEqual([
      ["staging", "POST", "/admin/reference/anomalies/ack"],
      ["staging", "DELETE", "/admin/reference/anomalies/ack/ack-7"],
    ])
  })

  it("reads finding_changed as a moved finding, so the list refetches and the typed reason stays", async () => {
    answer = () => json(409, { detail: { code: "finding_changed", current: null } })
    const err = await drafts.markExpected("staging", finding("row_unverified"), "fine").catch((e: unknown) => e)
    expect(drafts.ackFailure(err)).toEqual({ refetch: true, message: "This finding changed since the scan. Check it again; your reason is kept." })
    expect(drafts.ackFailure(new Error("boom"))).toMatchObject({ refetch: false })
  })
})

describe("a Fix", () => {
  const row: ReferenceRow = {
    keyId: "k1",
    key: PAPER,
    row: { ...PAPER, maxMark: 80, thresholds: { A: 60 } },
    rowSha256: SHA,
    owner: "admin",
    lockedReason: null,
    draft: null,
    updatedAt: "2026-12-01T00:00:00Z",
  } as unknown as ReferenceRow

  it("saves its draft as anomaly_fix, and keeps saying so after starting again", () => {
    const session = drafts.openSession("grade_boundaries", row, "staging", "anomaly_fix")
    expect(drafts.saveBody(session, "upsert").origin).toBe("anomaly_fix")
    expect(drafts.saveBody(drafts.restart(session, row), "upsert").origin).toBe("anomaly_fix")
    expect(drafts.saveBody(drafts.openSession("grade_boundaries", row, "staging"), "upsert").origin).toBe("admin")
  })
})
