import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { AlertPage, AutomationsOverview, Job, Run, RunDetail } from "@/lib/adminAutomations"
import { stubHost, type StubbedHost } from "./support/adminHost"

/*
 * Phase 4 Task 12 (client-contract-automations.md): automations live in
 * staging. Every read and write names staging, whichever environment the tab
 * is in; writes refuse to start anywhere but staging.
 */

vi.mock("@/lib/offline/queryPersister", () => ({
  persister: { removeClient: () => Promise.resolve() },
}))
vi.mock("@/lib/offline/uploadQueue", () => ({ clearUploadQueue: () => Promise.resolve() }))

type Env = "staging" | "production"

const run = (extra: Partial<Run> = {}): Run => ({
  id: "run-1",
  jobId: "thresholds",
  trigger: "cron",
  status: "ok",
  createdAt: "2026-12-05T09:00:00Z",
  startedAt: "2026-12-05T09:00:05Z",
  finishedAt: "2026-12-05T09:00:09Z",
  summary: { found: 0, needsReview: 0 },
  ...extra,
})

const job = (extra: Partial<Job> = {}): Job => ({
  id: "thresholds",
  label: "Threshold watcher",
  enabled: false,
  revision: 1,
  intervalMinutes: 60,
  nextDueAt: "2026-12-05T10:00:00Z",
  failures: 0,
  lastRun: null,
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
let host: StubbedHost
let api: typeof import("@/lib/adminAutomations")
let model: typeof import("@/portals/admin/screens/automations/automationModel")
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

beforeEach(async () => {
  // adminEnv keeps the environment in memory once read: each test starts from storage.
  vi.resetModules()
  host = stubHost("admin.lemelyig.com")
  // The tab is in production: nothing about automations may follow it there.
  host.session.set("lemely.admin.env", "production")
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
  api = await import("@/lib/adminAutomations")
  model = await import("@/portals/admin/screens/automations/automationModel")
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe("automation calls", () => {
  it("reads automations, a run and alerts from staging while production is the active environment", async () => {
    answer = () => json(200, { jobs: [], alerts: { open: 0, high: 0 } })
    await api.getAutomations()
    await api.getRun("run 1")
    await api.listAlerts("resolved", 2)
    expect(calls.map(({ env, method, path }) => [env, method, path])).toEqual([
      ["staging", "GET", "/admin/automations"],
      ["staging", "GET", "/admin/automations/runs/run%201"],
      ["staging", "GET", "/admin/alerts?status=resolved&page=2"],
    ])
  })

  it("refuses to send a write unless staging is the active environment", async () => {
    await expect(api.setJobEnabled(job(), true)).rejects.toMatchObject({ name: "StagingOnlyError" })
    await expect(api.runJob("thresholds")).rejects.toMatchObject({ name: "StagingOnlyError" })
    await expect(api.resolveAlert("a-1")).rejects.toMatchObject({ name: "StagingOnlyError" })
    // Started in staging, but the tab has since moved to production.
    await expect(api.setJobEnabled(job(), true, "staging")).rejects.toMatchObject({ name: "StagingOnlyError" })
    await expect(api.runJob("thresholds", "staging")).rejects.toMatchObject({ name: "StagingOnlyError" })
    await expect(api.resolveAlert("a-1", null, "staging")).rejects.toMatchObject({ name: "StagingOnlyError" })
    // Started in production, and the tab has since moved to staging.
    ;(await import("@/lib/adminEnv")).setAdminEnv("staging")
    await expect(api.setJobEnabled(job(), true, "production")).rejects.toMatchObject({ name: "StagingOnlyError" })
    await expect(api.runJob("thresholds", "production")).rejects.toMatchObject({ name: "StagingOnlyError" })
    await expect(api.resolveAlert("a-1", null, "production")).rejects.toMatchObject({ name: "StagingOnlyError" })
    expect(calls).toEqual([])
  })

  it("sends exactly {revision, enabled}, a bodiless Run now and a resolve, all to staging", async () => {
    // The tab switches to staging the way the switcher does (memory, then storage).
    ;(await import("@/lib/adminEnv")).setAdminEnv("staging")
    answer = (call) => (call.path.endsWith("/run") ? json(202, { runId: "run-9" }) : json(200, job({ enabled: true, revision: 2 })))
    expect(await api.setJobEnabled(job({ revision: 1 }), true)).toMatchObject({ enabled: true, revision: 2 })
    expect(await api.runJob("mark_schemes")).toEqual({ runId: "run-9" })
    await api.resolveAlert("a 1")
    expect(calls).toEqual([
      { env: "staging", method: "PATCH", path: "/admin/automations/thresholds", body: JSON.stringify({ revision: 1, enabled: true }) },
      { env: "staging", method: "POST", path: "/admin/automations/mark_schemes/run", body: "" },
      { env: "staging", method: "POST", path: "/admin/alerts/a%201/resolve", body: "{}" },
    ])
  })

  it("reads job_changed's current job, and nothing from any other refusal", async () => {
    // The tab switches to staging the way the switcher does (memory, then storage).
    ;(await import("@/lib/adminEnv")).setAdminEnv("staging")
    const current = job({ enabled: true, revision: 5 })
    answer = () => json(409, { detail: { code: "job_changed", current } })
    const err = await api.setJobEnabled(job(), true).catch((e: unknown) => e)
    expect(model.jobChanged(err)).toEqual(current)
    answer = () => json(409, { detail: { code: "edit_in_staging" } })
    expect(model.jobChanged(await api.setJobEnabled(job(), true).catch((e: unknown) => e))).toBeNull()
    expect(model.jobChanged(new Error("x"))).toBeNull()
  })
})

describe("automation model", () => {
  it("keys every read under staging", () => {
    expect(model.automationKeys.overview[0]).toBe("env")
    expect(model.automationKeys.overview[1]).toBe("staging")
    expect(model.automationKeys.run("r")).toEqual(["env", "staging", "admin", "automations", "run", "r"])
    expect(model.automationKeys.alerts("open", 2)).toEqual(["env", "staging", "admin", "alerts", "open", 2])
    expect(api.AUTOMATIONS_KEY).toEqual(model.automationKeys.overview)
  })

  it("asks for a staging sign-in, and works only on the admin site", () => {
    expect(model.automationAccess({ adminHost: false, staging: true })).toEqual({ kind: "off_host" })
    expect(model.automationAccess({ adminHost: true, staging: false })).toEqual({ kind: "sign_in", text: "Sign in to staging to see automations." })
    expect(model.automationAccess({ adminHost: true, staging: true })).toEqual({ kind: "ready" })
  })

  it("offers controls only in staging", () => {
    expect(model.controlsIn("staging")).toEqual({ enabled: true, why: null })
    expect(model.controlsIn("production")).toEqual({ enabled: false, why: "Switch to staging to change automations" })
    expect(model.controlsIn(null).enabled).toBe(false)
  })

  it("names every run status in words", () => {
    const words = (["queued", "running", "ok", "needs_review", "failed"] as const).map((status) => model.runStatus(run({ status, summary: { found: 3, needsReview: 2 } })))
    expect(words.map(({ word }) => word)).toEqual(["Queued", "Running", "Done", "Needs review", "Failed"])
    expect(words[0].detail).toBe("Starts within a minute")
    expect(words[2].detail).toBe("3 found")
    expect(model.runStatus(run({ summary: { found: 0, needsReview: 0 } })).detail).toBe("Nothing new")
    expect(words[3].detail).toBe("2 drafts to review")
    expect(model.runStatus(run({ status: "needs_review", summary: { found: 1, needsReview: 1 } })).detail).toBe("1 draft to review")
    expect(model.runStatus(null)).toEqual({ word: "Never run", tone: "neutral", detail: null })
    expect(new Set(words.map(({ tone }) => tone)).size).toBeGreaterThan(2)
  })

  it("polls a queued or running run every 3 s, else every 60 s, and never while the page is hidden", () => {
    const overview = (status: Run["status"] | null): AutomationsOverview => ({ jobs: [job({ lastRun: status ? run({ status }) : null }), job({ id: "timetable" })], alerts: { open: 0, high: 0 } })
    expect(model.pollEvery(overview("running"), true)).toBe(3_000)
    expect(model.pollEvery(overview("queued"), true)).toBe(3_000)
    expect(model.pollEvery(overview("ok"), true)).toBe(60_000)
    expect(model.pollEvery(overview(null), true)).toBe(60_000)
    expect(model.pollEvery(undefined, true)).toBe(60_000)
    expect(model.pollEvery(overview("running"), false)).toBe(false)
    expect(model.pollEvery(overview("ok"), false)).toBe(false)
    const detail = (status: Run["status"]): RunDetail => ({ ...run({ status }), steps: [], draftCount: 0 })
    expect(model.runPollEvery(detail("running"), true)).toBe(3_000)
    expect(model.runPollEvery(detail("ok"), true)).toBe(false)
    expect(model.runPollEvery(detail("queued"), false)).toBe(false)
  })

  it("says what each job does; draft makers say they create drafts for review, and nothing offers a mode or auto-publish", () => {
    for (const id of ["thresholds", "mark_schemes", "timetable"] as const) expect(model.jobCopy(id).effect).toBe("Creates drafts for you to review")
    for (const id of ["anomaly_scan", "link_check", "corpus_gc"] as const) expect(model.jobCopy(id).effect).toBe("Reports only. Never changes data.")
    const all = JSON.stringify((["thresholds", "mark_schemes", "timetable", "anomaly_scan", "link_check", "corpus_gc"] as const).map(model.jobCopy))
    expect(all).not.toMatch(/auto-?publish|mode/i)
  })

  it("words a schedule", () => {
    expect(model.scheduleText(15)).toBe("Every 15 min")
    expect(model.scheduleText(60)).toBe("Hourly")
    expect(model.scheduleText(360)).toBe("Every 6 h")
    expect(model.scheduleText(1440)).toBe("Daily")
    expect(model.scheduleText(2880)).toBe("Every 2 days")
  })

  it("puts the other admin's job in place of ours", () => {
    const overview: AutomationsOverview = { jobs: [job(), job({ id: "timetable", label: "Timetable watcher" })], alerts: { open: 1, high: 0 } }
    const next = model.withJob(overview, job({ enabled: true, revision: 7 }))
    expect(next?.jobs[0]).toMatchObject({ enabled: true, revision: 7 })
    expect(next?.jobs[1]).toBe(overview.jobs[1])
    expect(model.withJob(undefined, job())).toBeUndefined()
  })

  it("undoes a toggle against the job as it is now, not as it was clicked", () => {
    expect(model.undoTarget(job({ enabled: true, revision: 4 }), true)).toEqual({ enabled: false, revision: 4 })
    // Someone else already turned it back: there is nothing to undo.
    expect(model.undoTarget(job({ enabled: false, revision: 5 }), true)).toBeNull()
    expect(model.undoTarget(undefined, true)).toBeNull()
  })

  it("compares the two environments' schema versions for the drift row", () => {
    const staging = { schemaVersions: { grade_boundaries: 4, mark_schemes: 2 } }
    expect(model.driftOf(staging, { schemaVersions: { grade_boundaries: 4, mark_schemes: 2 } })).toEqual({ kind: "match", text: "Production matches staging" })
    expect(model.driftOf(staging, { schemaVersions: { grade_boundaries: 3, mark_schemes: 2 } })).toEqual({ kind: "behind", datasets: ["grade_boundaries"], text: "Production is behind on Grade boundaries" })
    expect(model.driftOf(staging, { schemaVersions: { grade_boundaries: 3, mark_schemes: 1 } })).toMatchObject({ text: "Production is behind on 2 datasets" })
    expect(model.driftOf(staging, undefined)).toEqual({ kind: "unknown", text: "Sign in to production to compare" })
    expect(model.driftOf(undefined, staging)).toEqual({ kind: "unknown", text: "Can't compare: couldn't read staging" })
    // Staging not naming a version is said, not skipped.
    expect(model.driftOf({ schemaVersions: { mark_schemes: 2 } }, { schemaVersions: { grade_boundaries: 9, mark_schemes: 2 } })).toEqual({ kind: "unknown", text: "Can't compare: staging doesn't list Grade boundaries" })
    // Versions are numbers, compared as numbers.
    expect(model.driftOf({ schemaVersions: { grade_boundaries: 10, mark_schemes: 2 } }, { schemaVersions: { grade_boundaries: 9, mark_schemes: 2 } })).toMatchObject({ kind: "behind", datasets: ["grade_boundaries"] })
    // A dataset production has no version for at all is behind, not level.
    expect(model.driftOf({ schemaVersions: { grade_boundaries: 2 } }, { schemaVersions: {} })).toEqual({ kind: "behind", datasets: ["grade_boundaries"], text: "Production is behind on Grade boundaries" })
    // Production ahead is not "behind".
    expect(model.driftOf({ schemaVersions: { grade_boundaries: 9, mark_schemes: 2 } }, { schemaVersions: { grade_boundaries: 10, mark_schemes: 2 } })).toMatchObject({ kind: "match" })
  })

  it("pages alerts ten at a time", () => {
    const page: AlertPage = { rows: [], total: 12, page: 2 }
    expect(model.alertPages(page)).toBe(2)
    expect(model.alertPages({ ...page, total: 10 })).toBe(1)
    expect(model.alertPages({ ...page, total: 0 })).toBe(1)
  })

  it("moves back to a page that still exists when alerts are resolved", () => {
    // The last alert on page 2 was resolved: page 2 is gone.
    expect(model.fitAlertPage(2, { rows: [], total: 10, page: 2 })).toBe(1)
    // Nothing left at all: page 1, which shows the empty state.
    expect(model.fitAlertPage(3, { rows: [], total: 0, page: 3 })).toBe(1)
    expect(model.fitAlertPage(2, { rows: [], total: 12, page: 2 })).toBe(2)
    expect(model.fitAlertPage(2, undefined)).toBe(2)
  })

  it("follows only console paths and https pages from an alert", () => {
    expect(model.alertLink("/platform/automations")).toEqual({ href: "/platform/automations", internal: true })
    expect(model.alertLink("https://example.org/a")).toEqual({ href: "https://example.org/a", internal: false })
    for (const bad of ["//evil.example", "/\\evil.example", "/\\/evil.example", "http://example.org", "javascript:alert(1)", "evil.example"]) {
      expect(model.alertLink(bad), bad).toBeNull()
    }
  })

  it("links needs-review results to the drafts", () => {
    expect(model.reviewLink(run({ status: "needs_review", summary: { found: 2, needsReview: 2 } }))).toEqual({ to: "/platform/reference?review=1", text: "Review 2 drafts" })
    expect(model.reviewLink(run({ status: "ok" }))).toBeNull()
  })

  it("words durations in log lines", () => {
    expect(model.durationText(null)).toBe("—")
    expect(model.durationText(240)).toBe("0.2 s")
    expect(model.durationText(38_000)).toBe("38 s")
  })
})
