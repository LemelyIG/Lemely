import { afterEach, describe, expect, it, vi } from "vitest"

import { ApiError } from "../../src/lib/api"
import {
  BLOCKED_COPY,
  DRAIN_PENDING_COPY,
  NOTHING_LEFT_COPY,
  STALE_COPY,
  previewFailure,
  type DrainPreview,
  type DrainResult,
  type HistoryRow,
  doneLines,
  drainOnce,
  getDrainPreview,
  getMissingPages,
  getMissingPagesHistory,
  historyAction,
  historyWhen,
  formatWhen,
  historyWho,
  isNotBuilt,
  previewLines,
  progressLabel,
  progressPercent,
  reasonProblem,
  runDrain,
  setSwitch,
  switchFailureMessage,
  switchStatus,
} from "../../src/lib/missing-pages-api"

/*
 * S6 · the missing-pages admin client, against `.superpowers/sdd/s6-contract.md`.
 * Pins the wire paths and bodies, the drain loop's stop rules, and the words: no
 * reader-facing line may carry an internal switch name, an epoch, an id, an error code,
 * or the word "emailed" (nothing is emailed, design v17 §6.2).
 */

afterEach(() => vi.unstubAllGlobals())

function stubFetch(...responses: Response[]) {
  const store = new Map<string, string>()
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
  })
  const fn = vi.fn(async () => responses.shift() ?? new Response("{}", { status: 500 }))
  vi.stubGlobal("fetch", fn)
  return fn
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } })

const err = (status: number, detail: unknown) => new ApiError(status, "x", detail)

const callOf = (fn: ReturnType<typeof vi.fn>, i = 0) => {
  const [url, init] = fn.mock.calls[i] as unknown as [string, RequestInit | undefined]
  return { url: String(url), method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null }
}

const result = (over: Partial<DrainResult> = {}): DrainResult => ({
  epoch: 8,
  done: false,
  remaining: 0,
  records: 0,
  publicationsRetired: 0,
  restorableFinalised: 0,
  generationsWithdrawn: 0,
  claimsSuperseded: 0,
  runsReleased: 0,
  notices: 0,
  ...over,
})

const preview = (over: Partial<DrainPreview> = {}): DrainPreview => ({
  epoch: 8,
  pending: true,
  records: 12,
  livePublications: 9,
  restorablePublications: 0,
  generationsToWithdraw: 0,
  claimsToSupersede: 0,
  blockers: 0,
  notices: 9,
  owners: 4,
  students: 5,
  ...over,
})

const row = (over: Partial<HistoryRow> = {}): HistoryRow => ({
  id: "row-1",
  at: "2026-12-04T10:00:00Z",
  lastAt: "2026-12-04T10:00:00Z",
  admin: { id: "u1", name: "Sara" },
  switch: "missing_pages",
  action: "switch_off",
  before: { enabled: true, draining: false, epoch: 3 },
  after: { enabled: false, draining: true, epoch: 4 },
  reason: "Pausing",
  ...over,
})

const INTERNAL = /missing_pages|epoch|drain_|busy_retry|not_draining|\bid\b|emailed|\b(4|5)\d\d\b/i

describe("wire calls", () => {
  it("reads the state and pages history by cursor", async () => {
    const fn = stubFetch(json({ switches: [], history: { rows: [], nextCursor: null } }), json({ rows: [], nextCursor: null }))
    await getMissingPages()
    await getMissingPagesHistory("a b/c")
    expect(callOf(fn, 0)).toMatchObject({ url: "/api/admin/missing-pages", method: "GET" })
    expect(callOf(fn, 1).url).toBe("/api/admin/missing-pages/history?cursor=a%20b%2Fc")
  })

  it("posts a switch change with a trimmed reason", async () => {
    const fn = stubFetch(json({ name: "missing_pages_mcq", enabled: false }))
    await setSwitch("missing_pages_mcq", false, "  too many complaints  ")
    expect(callOf(fn)).toEqual({
      url: "/api/admin/missing-pages/switches/missing_pages_mcq",
      method: "POST",
      body: { enabled: false, reason: "too many complaints" },
    })
  })

  it("reads the preview and posts one drain call", async () => {
    const fn = stubFetch(json(preview()), json(result({ done: true })))
    await getDrainPreview("missing_pages")
    await drainOnce("missing_pages", " why ", 8)
    expect(callOf(fn, 0)).toMatchObject({ url: "/api/admin/missing-pages/switches/missing_pages/drain-preview", method: "GET" })
    expect(callOf(fn, 1)).toEqual({
      url: "/api/admin/missing-pages/switches/missing_pages/drain",
      method: "POST",
      body: { reason: "why", epoch: 8 },
    })
  })

  it("surfaces 409 drain_pending as the clear-out-first explanation", async () => {
    stubFetch(json({ detail: { code: "drain_pending" } }, 409))
    const e = await setSwitch("missing_pages", true, "back on").catch((x: unknown) => x)
    expect(switchFailureMessage(e)).toBe(DRAIN_PENDING_COPY)
  })

  it("knows a 501 drain route is not built yet", async () => {
    stubFetch(json({ detail: "Not Implemented" }, 501))
    const e = await getDrainPreview("missing_pages").catch((x: unknown) => x)
    expect(isNotBuilt(e)).toBe(true)
    expect(isNotBuilt(err(409, { code: "not_draining" }))).toBe(false)
  })
})

describe("runDrain", () => {
  it("stops on stale_drain without retrying", async () => {
    const drain = vi
      .fn<() => Promise<DrainResult>>()
      .mockResolvedValueOnce(result({ records: 2, remaining: 3 }))
      .mockRejectedValueOnce(err(409, { code: "stale_drain" }))
      .mockResolvedValue(result({ done: true }))
    const out = await runDrain(drain, () => {})
    expect(drain).toHaveBeenCalledTimes(2)
    expect(out).toMatchObject({ kind: "stale", totals: { records: 2 } })
  })

  it("adds up runs returned to ordinary marking", async () => {
    const drain = vi
      .fn<() => Promise<DrainResult>>()
      .mockResolvedValueOnce(result({ records: 1, remaining: 1, runsReleased: 2 }))
      .mockResolvedValueOnce(result({ records: 1, runsReleased: 1, done: true }))
    expect(await runDrain(drain, () => {})).toMatchObject({ kind: "done", totals: { runsReleased: 3 } })
  })

  it("calls again while done is false and adds up the totals", async () => {
    const drain = vi
      .fn<() => Promise<DrainResult>>()
      .mockResolvedValueOnce(result({ records: 5, remaining: 7, publicationsRetired: 4, notices: 3 }))
      .mockResolvedValueOnce(result({ records: 7, remaining: 0, publicationsRetired: 5, notices: 6, done: true }))
    const seen: number[] = []
    const out = await runDrain(drain, (p) => seen.push(p.totals.records))
    expect(drain).toHaveBeenCalledTimes(2)
    expect(seen).toEqual([5, 12])
    expect(out).toMatchObject({ kind: "done", totals: { records: 12, publicationsRetired: 9, notices: 9 } })
  })

  it("stops on blocked, busy, not draining, 501 and other errors, keeping totals so far", async () => {
    const after = (e: unknown) =>
      runDrain(
        vi.fn<() => Promise<DrainResult>>().mockResolvedValueOnce(result({ records: 2, remaining: 1 })).mockRejectedValueOnce(e),
        () => {},
      )
    expect(await after(err(409, { code: "drain_blocked", blockers: 3 }))).toMatchObject({ kind: "blocked", blockers: 3, totals: { records: 2 } })
    expect(await after(err(503, { code: "busy_retry" }))).toMatchObject({ kind: "busy", totals: { records: 2 } })
    expect(await after(err(503, undefined))).toMatchObject({ kind: "busy" })
    expect(await after(err(409, { code: "not_draining" }))).toMatchObject({ kind: "nothing" })
    expect(await after(err(501, undefined))).toMatchObject({ kind: "unavailable" })
    expect(await after(err(500, undefined))).toMatchObject({ kind: "failed", totals: { records: 2 } })
  })

  it("resumes from earlier totals and stops when cancelled", async () => {
    let cancel = false
    const drain = vi.fn<() => Promise<DrainResult>>(async () => {
      cancel = true
      return result({ records: 1, remaining: 4 })
    })
    const out = await runDrain(drain, () => {}, {
      start: { records: 10, publicationsRetired: 0, restorableFinalised: 0, generationsWithdrawn: 0, claimsSuperseded: 0, runsReleased: 0, notices: 0 },
      isCancelled: () => cancel,
    })
    expect(drain).toHaveBeenCalledTimes(1)
    expect(out).toMatchObject({ kind: "cancelled", totals: { records: 11 } })
  })
})

describe("words", () => {
  it("requires a reason of 1 to 500 characters", () => {
    expect(reasonProblem("   ")).not.toBeNull()
    expect(reasonProblem("ok")).toBeNull()
    expect(reasonProblem("x".repeat(500))).toBeNull()
    expect(reasonProblem("x".repeat(501))).not.toBeNull()
  })

  it("names each switch state", () => {
    const base = { name: "missing_pages" as const, epoch: 2, changedAt: null, changedBy: null }
    expect(switchStatus({ ...base, enabled: true, draining: false }).label).toBe("On")
    expect(switchStatus({ ...base, enabled: false, draining: true })).toMatchObject({ tone: "warn" })
    expect(switchStatus({ ...base, enabled: false, draining: false }).label).toBe("Off")
  })

  it("describes history rows without internals", () => {
    expect(historyAction(row({ action: "switch_on" }))).toBe("Turned on")
    expect(historyAction(row())).toBe("Turned off")
    expect(historyAction(row({ action: "drain", after: { enabled: false, draining: false, epoch: 4, done: true, records: 1 } }))).toBe(
      "Cleared out: 1 paper",
    )
    expect(historyAction(row({ action: "drain", after: { enabled: false, draining: true, epoch: 4, done: false, records: 30 } }))).toBe(
      "Cleared out: 30 papers, more left",
    )
    expect(historyWho(row({ admin: null }))).toBe("A former admin")
  })

  it("shows a drain call's time range only when it ran past the minute it started", () => {
    const time = (iso: string) => new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
    expect(historyWhen(row())).toBe(formatWhen("2026-12-04T10:00:00Z"))
    expect(historyWhen(row({ lastAt: "2026-12-04T10:00:40Z" }))).toBe(formatWhen("2026-12-04T10:00:00Z"))
    expect(historyWhen(row({ action: "drain", lastAt: "2026-12-04T10:02:10Z" }))).toBe(
      `${formatWhen("2026-12-04T10:00:00Z")} to ${time("2026-12-04T10:02:10Z")}`,
    )
    expect(historyWhen(row({ action: "drain", lastAt: "2026-12-06T10:02:10Z" }))).toBe(
      `${formatWhen("2026-12-04T10:00:00Z")} to ${formatWhen("2026-12-06T10:02:10Z")}`,
    )
  })

  it("preview explains withdrawal and in-app notices, says no email, never 'emailed'", () => {
    const lines = previewLines(preview({ generationsToWithdraw: 2, claimsToSupersede: 1, restorablePublications: 1 }))
    const text = lines.join(" ")
    expect(text).toContain("9 results that students can see now will be withdrawn.")
    expect(text).toContain("4 uploaders and 5 students will see a notice on the paper in the app.")
    expect(text).toContain("No email is sent")
    expect(text).toContain("can't be restored")
    for (const line of lines) expect(line).not.toMatch(INTERNAL)
    expect(previewLines(preview({ notices: 0 })).join(" ")).toContain("Nobody needs a notice")
  })

  it("progress and results read as counts", () => {
    const p = { totals: { records: 3, publicationsRetired: 2, restorableFinalised: 0, generationsWithdrawn: 0, claimsSuperseded: 0, runsReleased: 0, notices: 2 }, remaining: 9 }
    expect(progressLabel(p)).toBe("3 of 12 papers cleared out")
    expect(progressPercent(p)).toBe(25)
    expect(progressPercent({ ...p, totals: { ...p.totals, records: 0 }, remaining: 0 })).toBe(100)
    for (const line of [...doneLines(p.totals), BLOCKED_COPY(2), BLOCKED_COPY(1)]) expect(line).not.toMatch(INTERNAL)
  })

  it("done lines count papers returned to ordinary marking only when there are some", () => {
    const t = { records: 3, publicationsRetired: 2, restorableFinalised: 0, generationsWithdrawn: 0, claimsSuperseded: 0, runsReleased: 2, notices: 2 }
    expect(doneLines(t).join(" ")).toContain("2 papers went back to ordinary marking.")
    expect(doneLines({ ...t, runsReleased: 0 }).join(" ")).not.toContain("ordinary marking")
    expect(STALE_COPY).toContain("check the counts again")
    for (const line of [...doneLines(t), ...previewLines(preview()), STALE_COPY, NOTHING_LEFT_COPY]) {
      expect(line).not.toMatch(INTERNAL)
      expect(line).not.toMatch(/scheme/i)
    }
  })

  it("busy (503 busy_retry) on a switch change or a preview says try again in a few seconds", () => {
    const busy = err(503, { code: "busy_retry" })
    expect(switchFailureMessage(busy)).toContain("Try again in a few seconds")
    expect(previewFailure(busy)).toEqual({ kind: "busy" })
    expect(previewFailure(err(409, { code: "not_draining" }))).toEqual({ kind: "nothing" })
    expect(previewFailure(err(500, undefined))).toMatchObject({ kind: "error" })
  })

  it("notice line counts only the people told, never implies every student", () => {
    const text = previewLines(preview({ owners: 3, students: 0, notices: 3 })).join(" ")
    expect(text).toContain("3 uploaders will see a notice on the paper in the app.")
    expect(text).not.toMatch(/0 students|every student|all students/)
  })

  it("switch failures are plain", () => {
    for (const e of [err(0, undefined), err(403, undefined), err(422, { code: "invalid" }), err(500, undefined), new Error("boom")]) {
      expect(switchFailureMessage(e)).not.toMatch(INTERNAL)
    }
  })
})
