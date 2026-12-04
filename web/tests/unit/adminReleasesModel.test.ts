import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api"
import type { ReleaseChangeset, ReleasePreview, ReleaseSummary, RollbackPreview } from "@/lib/adminRelease"
import { ChunkCorruptError, PromotionUnfinishedError } from "@/lib/releaseTransfer"
import {
  acceptOf,
  blockedNote,
  driftTick,
  keepBlockedLabel,
  plural,
  removalsTick,
  undoOthers,
  builderReducer,
  discardable,
  initialBuilder,
  initialChoice,
  choiceOn,
  canRelease,
  CONTRACT_CODES,
  historyAction,
  includable,
  keepTicks,
  NO_TICKS,
  progressText,
  releaseAccess,
  releaseAction,
  releaseErrorText,
  releaseKeys,
  releaseResetKey,
  releaseSubject,
  rollbackBody,
  rollbackLanded,
  rollbackOptions,
  rollbackResetKey,
  rollbackSubject,
  statusText,
  transferLanded,
  landedQuery,
  commitBody,
  commitOutcome,
  createRequestIds,
  commitEvent,
  includeLocked,
  changesView,
  rollbackReload,
} from "@/portals/admin/screens/releases/releaseModel"

/* Plan Task 12: the Releases screen's rules, apart from markup. */

const preview = (extra: Partial<ReleasePreview> = {}): ReleasePreview => ({
  previewSha256: "p-1",
  nextReleaseNo: 4,
  label: "R-0004",
  counts: {
    grade_boundaries: { added: 3, changed: 1, removed: 2, adopted: 5, drift: 2, kept: 1, unchanged: 90 },
    mark_schemes: { added: 1, changed: 0, removed: 0, kept: 3 },
  },
  samples: [],
  checks: [{ code: "sources", level: "ok", message: "Every row cites a source", count: 0 }],
  issues: [],
  impact: { students: 1240, subjects: 3 },
  driftSha256: "d-1",
  removalsSha256: "r-1",
  committable: true,
  ...extra,
})

const release = (extra: Partial<ReleaseChangeset> = {}): ReleaseChangeset => ({
  id: "cs-4",
  position: 9,
  kind: "release",
  datasets: ["grade_boundaries"],
  summary: {},
  reason: "",
  requestId: "t-1",
  revertsId: null,
  rolledBackBy: null,
  createdBy: "ada",
  createdAt: "2026-12-04T10:00:00+00:00",
  releaseNo: 4,
  kept: null,
  status: "live",
  revertTargetId: "cs-4",
  ...extra,
})

const rollback = (extra: Partial<RollbackPreview> = {}): RollbackPreview => ({
  previewSha256: "rp-1",
  counts: { undoable: 7, blocked: 2 },
  blocked: [
    { dataset: "mark_schemes", key: { subjectCode: "0580", paperNumber: 4, paperVariant: 2, sessionMonth: "may_june", sessionYear: 2024 }, keyId: "k1", reason: "teacher", byRelease: null, message: null },
    { dataset: "grade_boundaries", key: { subjectCode: "0625" }, keyId: "k2", reason: "changed", byRelease: 5, message: null },
  ],
  ...extra,
})

describe("who can build a release", () => {
  it("off the admin host offers only the admin host, and asks for whichever sign-in is missing", () => {
    expect(releaseAccess({ adminHost: false, signedIn: { staging: true, production: true } })).toEqual({ kind: "off_host" })
    expect(releaseAccess({ adminHost: true, signedIn: { staging: false, production: true } })).toEqual({ kind: "sign_in", env: "staging", text: "Sign in to staging to build a release." })
    expect(releaseAccess({ adminHost: true, signedIn: { staging: true, production: false } })).toMatchObject({ kind: "sign_in", env: "production" })
    expect(releaseAccess({ adminHost: true, signedIn: { staging: true, production: true } })).toEqual({ kind: "ready" })
  })

  it("keys every cross-environment read by its environment", () => {
    expect(releaseKeys.summary("staging").slice(0, 2)).toEqual(["env", "staging"])
    expect(releaseKeys.history("production", 2).slice(0, 2)).toEqual(["env", "production"])
    expect(releaseKeys.preview("t-1", acceptOf(NO_TICKS)).slice(0, 2)).toEqual(["env", "production"])
    expect(releaseKeys.rows("t-1", "grade_boundaries", "drift", 1).slice(0, 2)).toEqual(["env", "production"])
  })
})

describe("include list", () => {
  it("lists releasable datasets with their count and how many drafts are held back", () => {
    const summary = {
      environment: "staging",
      writable: true,
      schemaRevision: "0066",
      referenceVersion: 3,
      schemaVersions: {},
      liveRelease: null,
      datasets: [
        { id: "grade_boundaries", label: "Grade boundaries", available: true, count: 1315, coveragePct: 90, gaps: 2, pendingDrafts: 4 },
        { id: "question_papers", label: "Question papers", available: false, count: null, coveragePct: null, gaps: null, pendingDrafts: null },
        { id: "exam_dates", label: "Exam dates", available: true, count: 0, coveragePct: null, gaps: null, pendingDrafts: 0 },
      ],
    } satisfies ReleaseSummary
    expect(includable(summary)).toEqual([
      { id: "grade_boundaries", label: "Grade boundaries", count: 1315, held: 4, empty: false },
      { id: "exam_dates", label: "Exam dates", count: 0, held: 0, empty: true },
    ])
  })
})

describe("drift and removal ticks", () => {
  it("accepts a list only by the hash it was ticked on, and drops the tick when that hash changes", () => {
    const ticks = { drift: "d-1", removals: "r-1" }
    expect(acceptOf(NO_TICKS)).toEqual({ driftSha256: null, removalsSha256: null })
    expect(acceptOf(ticks)).toEqual({ driftSha256: "d-1", removalsSha256: "r-1" })
    expect(keepTicks(ticks, preview())).toBe(ticks)
    expect(keepTicks(ticks, preview({ driftSha256: "d-2" }))).toEqual({ drift: null, removals: "r-1" })
    expect(keepTicks(ticks, preview({ driftSha256: null, removalsSha256: "r-9" }))).toEqual(NO_TICKS)
  })

  it("binds the confirmation to the transfer, the preview and what was accepted", () => {
    const a = releaseResetKey("t-1", preview(), acceptOf(NO_TICKS))
    expect(releaseResetKey("t-1", preview(), acceptOf(NO_TICKS))).toBe(a)
    expect(releaseResetKey("t-1", preview({ previewSha256: "p-2" }), acceptOf(NO_TICKS))).not.toBe(a)
    expect(releaseResetKey("t-1", preview(), acceptOf({ drift: "d-1", removals: null }))).not.toBe(a)
    expect(releaseResetKey("t-2", preview(), acceptOf(NO_TICKS))).not.toBe(a)
  })
})

describe("the release button", () => {
  const ticked = { drift: "d-1", removals: "r-1" }

  it("in staging reads Switch to production to release, and never releases", () => {
    expect(releaseAction("staging", preview(), ticked)).toMatchObject({ kind: "switch", label: "Switch to production to release" })
  })

  it("releases in production only when committable and every list is ticked", () => {
    expect(releaseAction("production", preview(), ticked)).toEqual({ kind: "release", label: "Release R-0004 to production", why: null })
    expect(releaseAction("production", preview(), { drift: null, removals: "r-1" })).toMatchObject({ kind: "blocked", why: expect.stringMatching(/changed only in production/) })
    expect(releaseAction("production", preview(), { drift: "d-1", removals: null })).toMatchObject({ kind: "blocked", why: expect.stringMatching(/removes/) })
    expect(releaseAction("production", preview({ driftSha256: null, removalsSha256: null }), NO_TICKS).kind).toBe("release")
  })

  it("says why when the preview is not committable", () => {
    const failing = preview({ committable: false, checks: [{ code: "order", level: "error", message: "Grades out of order", count: 3 }], issues: [{ dataset: "grade_boundaries", key: {}, field: "order", message: "x" }] })
    expect(releaseAction("production", failing, ticked)).toEqual({ kind: "blocked", label: "Release R-0004 to production", why: "Grades out of order (3 rows). Fix them in staging, then prepare the release again." })
    const same = preview({ committable: false, checks: [], issues: [{ dataset: "grade_boundaries", key: {}, field: "release", message: "Nothing changes" }] })
    expect(releaseAction("production", same, ticked).why).toBe("Production already matches staging for these datasets. Nothing to release.")
  })
})

describe("the release confirmation", () => {
  it("counts per dataset, students, accepted drift and kept teacher rows", () => {
    expect(releaseSubject(preview(), { drift: "d-1", removals: "r-1" })).toEqual({
      op: "release",
      releaseNo: "R-0004",
      counts: { grade_boundaries: { added: 3, changed: 1, removed: 2 }, mark_schemes: { added: 1, changed: 0, removed: 0 } },
      students: 1240,
      drift: 2,
      kept: 4,
    })
  })

  it("knows a lost answer landed from the transfer production holds", () => {
    expect(transferLanded({ status: "committed", changesetId: "cs-4" })).toEqual({ landed: true })
    expect(transferLanded({ status: "open", changesetId: null })).toEqual({ landed: null })
    expect(transferLanded({ status: "abandoned", changesetId: null })).toEqual({ landed: false })
    expect(transferLanded({ status: "committed", changesetId: null })).toEqual({ landed: false })
    // A changeset id alone is not a landing: only a committed transfer is.
    expect(transferLanded({ status: "open", changesetId: "cs-4" })).toEqual({ landed: null })
    expect(transferLanded({ status: "abandoned", changesetId: "cs-4" })).toEqual({ landed: false })
  })

  it("counts drift only once its list is ticked on the current hash", () => {
    expect(releaseSubject(preview(), NO_TICKS).drift).toBe(0)
    expect(releaseSubject(preview(), { drift: "d-old", removals: "r-1" }).drift).toBe(0)
  })

  it("opens the confirmation only for a release action while nothing is in flight", () => {
    const ticked = { drift: "d-1", removals: "r-1" }
    expect(canRelease(releaseAction("production", preview(), ticked), false)).toBe(true)
    expect(canRelease(releaseAction("production", preview(), ticked), true)).toBe(false)
    expect(canRelease(releaseAction("production", preview(), NO_TICKS), false)).toBe(false)
    expect(canRelease(releaseAction("production", preview({ committable: false }), ticked), false)).toBe(false)
    expect(canRelease(releaseAction("staging", preview(), ticked), false)).toBe(false)
    expect(canRelease(null, false)).toBe(false)
  })
})

describe("history", () => {
  it("offers Roll back on a live or superseded release and Restore on a rolled-back one, on revertTargetId, in production only", () => {
    expect(historyAction(release(), "production")).toEqual({ op: "rollback", target: "cs-4", label: "R-0004" })
    expect(historyAction(release({ status: "superseded" }), "production")?.op).toBe("rollback")
    expect(historyAction(release({ status: "rolled_back", revertTargetId: "cs-7" }), "production")).toEqual({ op: "restore", target: "cs-7", label: "R-0004" })
    expect(historyAction(release(), "staging")).toBeNull()
    expect(historyAction(release({ kind: "rollback", releaseNo: null, status: null }), "production")).toBeNull()
    expect(historyAction(release({ revertTargetId: null }), "production")).toBeNull()
  })

  it("names every status in words", () => {
    expect([statusText("live"), statusText("rolled_back"), statusText("superseded"), statusText(null)]).toEqual(["Live", "Rolled back", "Superseded", null])
  })
})

describe("rollback", () => {
  it("starts all-or-nothing: with blockers the full action is unavailable and the rest can be undone only by choice", () => {
    expect(rollbackOptions(rollback())).toEqual({ full: false, partial: true })
    expect(rollbackOptions(rollback({ counts: { undoable: 7, blocked: 0 }, blocked: [] }))).toEqual({ full: true, partial: false })
    expect(rollbackOptions(rollback({ counts: { undoable: 0, blocked: 2 } }))).toEqual({ full: false, partial: false })
  })

  it("sends keepBlocked true only for the partial choice, with the reviewed hash", () => {
    expect(rollbackBody("req-1", rollback(), "full")).toEqual({ requestId: "req-1", previewSha256: "rp-1", keepBlocked: false })
    expect(rollbackBody("req-1", rollback(), "partial")).toEqual({ requestId: "req-1", previewSha256: "rp-1", keepBlocked: true })
  })

  it("starts the confirmation over for a new preview or a new choice", () => {
    const a = rollbackResetKey("cs-4", rollback(), "full")
    expect(rollbackResetKey("cs-4", rollback(), "partial")).not.toBe(a)
    expect(rollbackResetKey("cs-4", rollback({ previewSha256: "rp-2" }), "full")).not.toBe(a)
  })

  it("lists blocked rows by name and reason, naming the later release", () => {
    const subject = rollbackSubject("rollback", "R-0004", rollback(), "partial")
    expect(subject).toMatchObject({ op: "rollback", releaseNo: "R-0004", undoable: 7, partial: true })
    if (subject.op === "release") throw new Error("wrong subject")
    expect(subject.blocked.map((row) => [row.key, row.reason, row.byRelease])).toEqual([
      ["0580/42 · s24", "teacher", null],
      ["0625", "changed", "R-0005"],
    ])
  })

  it("finds a lost rollback in the history by its request id", () => {
    const rows = [release({ id: "cs-9", kind: "rollback", requestId: "req-1" })]
    expect(rollbackLanded(rows, "req-1")).toEqual({ landed: true })
    expect(rollbackLanded(rows, "req-2")).toEqual({ landed: false })
  })
})

describe("copy", () => {
  it("has plain words for every error code in the contract", () => {
    for (const code of CONTRACT_CODES) {
      const text = releaseErrorText(new ApiError(409, "x", { code }))
      expect(text, code).toMatch(/^[A-Z].*\.$/)
      expect(text, code).not.toMatch(/_|\bproduction_|undefined|HTTP|\b4\d\d\b|\b5\d\d\b/)
    }
    expect(CONTRACT_CODES).toEqual(expect.arrayContaining(["too_slow_here", "too_many_requests", "busy_retry", "request_reused", "files_unstaged", "schema_version"]))
  })

  it("tells how long to wait after a 429", () => {
    expect(releaseErrorText(new ApiError(429, "x", { code: "too_many_requests", retryAfterSeconds: 4 }))).toBe("Previews are limited to one at a time. Wait 4 seconds, then try again.")
  })

  it("covers lost answers, corrupt chunks and unfinished promotion", () => {
    expect(releaseErrorText(new ApiError(0, "x"))).toMatch(/couldn.t reach/)
    expect(releaseErrorText(new ChunkCorruptError("mark_schemes", 2))).toMatch(/Mark schemes/)
    expect(releaseErrorText(new PromotionUnfinishedError())).toMatch(/still/)
    expect(releaseErrorText(new Error("boom"))).toMatch(/^[A-Z].*\.$/)
  })

  it("shows transfer progress in words", () => {
    expect(progressText({ phase: "bundle", chunksDone: 0, chunksTotal: 0, filesDone: 0, filesTotal: 0 })).toBe("Freezing staging…")
    expect(progressText({ phase: "chunks", chunksDone: 3, chunksTotal: 12, filesDone: 0, filesTotal: 2 })).toBe("Sending part 3 of 12")
    expect(progressText({ phase: "files", chunksDone: 12, chunksTotal: 12, filesDone: 1, filesTotal: 2 })).toBe("Copying source file 1 of 2")
  })
})

describe("the builder", () => {
  const ready = () => {
    let state = initialBuilder(null)
    state = builderReducer(state, { type: "toggle", dataset: "grade_boundaries" })
    state = builderReducer(state, { type: "start", resume: false })
    state = builderReducer(state, { type: "ready", transferId: "t-1" })
    return builderReducer(state, { type: "tick", list: "drift", hash: "d-1" })
  }

  it("ignores a tick before the transfer is ready", () => {
    const state = builderReducer(initialBuilder(null), { type: "toggle", dataset: "grade_boundaries" })
    expect(builderReducer(state, { type: "tick", list: "drift", hash: "d-1" })).toBe(state)
  })

  it("changing the selection discards the transfer and the ticks", () => {
    const state = ready()
    expect(discardable(state)).toBe("t-1")
    const next = builderReducer(state, { type: "toggle", dataset: "mark_schemes" })
    expect(next).toEqual({ selected: ["grade_boundaries", "mark_schemes"], transfer: { phase: "none" }, ticks: NO_TICKS })
    expect(discardable(next)).toBeNull()
  })

  it("keeps the selection while a transfer runs", () => {
    let state = builderReducer(initialBuilder(null), { type: "toggle", dataset: "grade_boundaries" })
    state = builderReducer(state, { type: "start", resume: false })
    expect(builderReducer(state, { type: "toggle", dataset: "grade_boundaries" })).toBe(state)
  })

  it("a stale preview clears every tick; a new preview keeps only matching ones", () => {
    const state = ready()
    expect(builderReducer(state, { type: "stale" }).ticks).toEqual(NO_TICKS)
    expect(builderReducer(state, { type: "preview", preview: preview() })).toBe(state)
    expect(builderReducer(state, { type: "preview", preview: preview({ driftSha256: "d-2" }) }).ticks).toEqual(NO_TICKS)
  })

  it("a half-failed transfer with saved ids can resume or be abandoned; one left by a reload starts there", () => {
    let state = builderReducer(initialBuilder(null), { type: "toggle", dataset: "grade_boundaries" })
    state = builderReducer(state, { type: "start", resume: false })
    const failed = builderReducer(state, { type: "failed", ids: { bundleId: "b-1", transferId: "t-1", datasets: ["grade_boundaries"] }, error: new ApiError(0, "x") })
    expect(failed.transfer).toMatchObject({ phase: "interrupted", ids: { transferId: "t-1" } })
    expect(discardable(failed)).toBe("t-1")
    expect(builderReducer(state, { type: "failed", ids: null, error: new Error("x") }).transfer.phase).toBe("failed")
    const saved = { bundleId: "b-1", transferId: "t-1", datasets: ["mark_schemes" as const] }
    expect(initialBuilder(saved)).toEqual({ selected: ["mark_schemes"], transfer: { phase: "interrupted", ids: saved, error: null }, ticks: NO_TICKS })
    expect(builderReducer(failed, { type: "abandoned" }).transfer).toEqual({ phase: "none" })
  })

  it("after a release nothing is selected and nothing is left to discard", () => {
    expect(builderReducer(ready(), { type: "released" })).toEqual(initialBuilder(null))
  })
})

describe("rollback choice", () => {
  it("defaults to the whole release only when nothing is blocked", () => {
    expect(initialChoice(rollback({ counts: { undoable: 7, blocked: 0 }, blocked: [] }))).toBe("full")
    expect(initialChoice(rollback())).toBeNull()
  })

  it("keeps a choice only on the preview it was made on", () => {
    const blocked = rollback()
    const sha = blocked.previewSha256
    expect(choiceOn({ sha, choice: "partial" }, blocked)).toBe("partial")
    expect(choiceOn({ sha: "older", choice: "partial" }, blocked)).toBeNull()
    expect(choiceOn({ sha: null, choice: null }, blocked)).toBeNull()
    const clear = rollback({ counts: { undoable: 7, blocked: 0 }, blocked: [] })
    expect(choiceOn({ sha: "older", choice: "partial" }, clear)).toBe("full")
  })

  it("keys the rollback preview by production and its target", () => {
    expect(releaseKeys.rollbackPreview("cs-4").slice(0, 2)).toEqual(["env", "production"])
  })

  it("after a landing refreshes the summaries and history only, never a preview", () => {
    const hit = (key: readonly unknown[]) => landedQuery({ queryKey: key })
    expect(hit(releaseKeys.summary("production"))).toBe(true)
    expect(hit(releaseKeys.summary("staging"))).toBe(true)
    expect(hit(releaseKeys.history("production", 2))).toBe(true)
    // A preview of a closed transfer would be refused; a second rollback preview would be 429.
    expect(hit(releaseKeys.preview("t1", { driftSha256: null, removalsSha256: null }))).toBe(false)
    expect(hit(releaseKeys.rollbackPreview("c3"))).toBe(false)
    expect(hit(releaseKeys.rows("t1", "grade_boundaries", "added", 1))).toBe(false)
    expect(hit(["env", "production", "admin", "reference", "summary"])).toBe(false)
  })
})

describe("commit", () => {
  it("sends the reviewed hash and every accepted list", () => {
    expect(commitBody(preview(), { drift: "d-1", removals: "r-1" })).toEqual({ previewSha256: preview().previewSha256, accept: { driftSha256: "d-1", removalsSha256: "r-1" } })
    expect(commitBody(preview({ driftSha256: null, removalsSha256: null }), NO_TICKS)).toEqual({
      previewSha256: preview().previewSha256,
      accept: { driftSha256: null, removalsSha256: null },
    })
  })

  it("sorts refusals into back-to-the-diff, resume and start-again", () => {
    const refused = (code: string) => new ApiError(409, code, { code })
    expect(commitOutcome(refused("preview_stale"))).toBe("stale")
    expect(commitOutcome(refused("drift_unaccepted"))).toBe("stale")
    expect(commitOutcome(refused("removals_unaccepted"))).toBe("stale")
    expect(commitOutcome(refused("transfer_incomplete"))).toBe("unfinished")
    expect(commitOutcome(refused("files_unstaged"))).toBe("unfinished")
    expect(commitOutcome(refused("transfer_closed"))).toBe("gone")
    expect(commitOutcome(refused("bundle_expired"))).toBe("gone")
    expect(commitOutcome(refused("invalid"))).toBeNull()
    expect(commitOutcome(new ApiError(0, "offline"))).toBeNull()
  })
})

describe("rollback request ids", () => {
  it("one id per preview and choice, and the check looks up the one sent", () => {
    const ids = createRequestIds()
    const first = ids.idFor("rp-1 partial")
    expect(ids.idFor("rp-1 partial")).toBe(first)
    expect(ids.lookup("rp-1 partial")).toBe(first)
    ids.sent(first)
    // The rollback landed and a refetch moved the preview: a new key, a new id...
    const next = ids.idFor("rp-2 partial")
    expect(next).not.toBe(first)
    // ...but the check still asks after the request that went out.
    expect(ids.lookup("rp-2 partial")).toBe(first)
    ids.sent(next)
    expect(ids.lookup("rp-2 partial")).toBe(next)
  })
})

describe("what a confirmation does to the builder", () => {
  const ids = { bundleId: "b", transferId: "t", datasets: ["grade_boundaries" as const] }
  const refused = (code: string) => ({ phase: "failed" as const, error: new ApiError(409, code, { code }) })
  it("lands, goes back to the diff, offers resume or starts again", () => {
    expect(commitEvent({ phase: "done", result: undefined }, ids)).toEqual({ type: "released" })
    expect(commitEvent(refused("preview_stale"), ids)).toEqual({ type: "stale" })
    const unfinished = refused("files_unstaged")
    expect(commitEvent(unfinished, ids)).toEqual({ type: "failed", ids, error: unfinished.error })
    expect(commitEvent(refused("transfer_closed"), ids)).toEqual({ type: "abandoned" })
    expect(commitEvent(refused("invalid"), ids)).toBeNull()
    expect(commitEvent({ phase: "unknown", checking: false }, ids)).toBeNull()
    expect(commitEvent({ phase: "cancelled", reason: "user" }, ids)).toBeNull()
  })

  it("locks the dataset list while a transfer runs or a confirmation is out", () => {
    expect(includeLocked({ phase: "running", progress: null, resume: false }, false)).toBe(true)
    expect(includeLocked({ phase: "ready", transferId: "t" }, true)).toBe(true)
    expect(includeLocked({ phase: "ready", transferId: "t" }, false)).toBe(false)
    expect(includeLocked({ phase: "none" }, false)).toBe(false)
  })

  it("shows a resumed transfer's diff even when no dataset is known", () => {
    const at = (transfer: Parameters<typeof includeLocked>[0], selected: ("grade_boundaries")[] = []) => changesView({ selected, transfer, ticks: NO_TICKS })
    expect(at({ phase: "ready", transferId: "t" })).toBe("preview")
    expect(at({ phase: "ready", transferId: "t" }, ["grade_boundaries"])).toBe("preview")
    expect(at({ phase: "none" })).toBe("pick")
    expect(at({ phase: "none" }, ["grade_boundaries"])).toBe("prepare")
    expect(at({ phase: "failed", error: null }, ["grade_boundaries"])).toBe("prepare")
    expect(at({ phase: "interrupted", ids, error: null })).toBe("interrupted")
    expect(at({ phase: "running", progress: null, resume: true })).toBe("running")
  })

  it("comes back from a reload with the diff and ticks to give before releasing", () => {
    const state = initialBuilder(ids)
    expect(state.selected).toEqual(["grade_boundaries"])
    const ready = builderReducer(builderReducer(state, { type: "start", resume: true }), { type: "ready", transferId: "t" })
    expect(changesView(ready)).toBe("preview")
    const needsTicks = preview({ driftSha256: "d-1", removalsSha256: "r-1", committable: true })
    expect(canRelease(releaseAction("production", needsTicks, ready.ticks), false)).toBe(false)
    const ticked = builderReducer(builderReducer(builderReducer(ready, { type: "preview", preview: needsTicks }), { type: "tick", list: "drift", hash: "d-1" }), {
      type: "tick",
      list: "removals",
      hash: "r-1",
    })
    expect(canRelease(releaseAction("production", needsTicks, ticked.ticks), false)).toBe(true)
  })
})

describe("a refused rollback", () => {
  it("reloads the preview and drops the choice when production moved or refused the request", () => {
    const refused = (code: string) => ({ phase: "failed" as const, error: new ApiError(409, code, { code }) })
    expect(rollbackReload(refused("preview_stale"))).toBe(true)
    expect(rollbackReload(refused("rollback_blocked"))).toBe(true)
    expect(rollbackReload(refused("request_reused"))).toBe(true)
    expect(rollbackReload(refused("invalid"))).toBe(false)
    expect(rollbackReload({ phase: "unknown", checking: false })).toBe(false)
  })
})

describe("phase 2 history titles", () => {
  it("names a release and a rollback for what they were", async () => {
    const { changesetTitle } = await import("@/portals/admin/screens/reference/referenceModel")
    expect(changesetTitle({ kind: "release" })).toBe("Released")
    expect(changesetTitle({ kind: "rollback" })).toBe("Rolled back")
    expect(changesetTitle({ kind: "publish" })).toBe("Published")
  })
})

describe("confirmBusy", () => {
  it("is busy from re-auth through an unanswered send, free once settled or under review", async () => {
    const { confirmBusy } = await import("@/portals/admin/screens/releases/releaseModel")
    const busy = (["reauth", "reading", "ready", "window", "held", "sending", "unknown"] as const).map((phase) => confirmBusy({ phase } as never))
    const free = (["idle", "cancelled", "failed", "done"] as const).map((phase) => confirmBusy({ phase } as never))
    expect(busy.every(Boolean)).toBe(true)
    expect(free.some(Boolean)).toBe(false)
  })
})

describe("counts in words", () => {
  it("says one row in the singular and many in the plural", () => {
    expect(plural(1, "row")).toBe("1 row")
    expect(plural(1315, "row")).toBe("1,315 rows")
    expect(plural(1, "draft")).toBe("1 draft")
    expect(removalsTick(1)).toBe("Remove this 1 row from production")
    expect(removalsTick(3)).toBe("Remove these 3 rows from production")
    expect(driftTick(1)).toBe("Replace this 1 row with staging’s version")
    expect(driftTick(2)).toBe("Replace these 2 rows with staging’s version")
    expect(undoOthers(1)).toBe("Undo the other row")
    expect(undoOthers(38)).toBe("Undo the other 38 rows")
    expect(keepBlockedLabel(38, 2)).toBe("Undo the other 38 rows and keep these as they are")
    expect(keepBlockedLabel(1, 1)).toBe("Undo the other row and keep this one as it is")
    expect(undoOthers(1, "restore")).toBe("Restore the other row")
    expect(undoOthers(7, "restore")).toBe("Restore the other 7 rows")
    expect(keepBlockedLabel(7, 1, "restore")).toBe("Restore the other 7 rows and keep this one as it is")
    expect(blockedNote(1)).toBe("The whole release can’t go back while this row is blocked.")
    expect(blockedNote(2)).toBe("The whole release can’t go back while these rows are blocked.")
  })
})
