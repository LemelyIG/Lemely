import type { AdminEnv } from "@/lib/adminEnv"
import { DATASETS, referenceErrorCode, referenceErrorDetail, type DatasetId } from "@/lib/adminReference"
import type { QueryClient } from "@tanstack/react-query"
import {
  listTransferRows,
  previewWait,
  releaseLabel,
  releaseRefusal,
  type Accept,
  type DiffCategory,
  type ReleaseChangeset,
  type ReleasePreview,
  type ReleaseStatus,
  type ReleaseSummary,
  type RollbackPreview,
  type Transfer,
} from "@/lib/adminRelease"
import { ApiError } from "@/lib/api"
import { ChunkCorruptError, PromotionUnfinishedError, type TransferIds, type TransferProgress } from "@/lib/releaseTransfer"
import type { CheckResult, ConfirmDeps, ConfirmOp, ConfirmState } from "../../confirm/confirmMachine"
import type { ConfirmSubject, Counts } from "../../confirm/confirmCopy"
import { DATASET_LABEL, keyLabel } from "../reference/referenceModel"

/*
 * The Releases screen's rules, apart from markup (plan Task 12). Building and
 * previewing work from either environment; commit and rollback need
 * production active (R17). Every read names its environment, and its query
 * key starts with it, because this screen reads staging and production at once.
 */

// ── Query keys ─────────────────────────────────────────────────────────────

export const RELEASE_PREVIEWS = ["env", "production", "admin", "releases", "preview"] as const

export const releaseKeys = {
  summary: (env: AdminEnv) => ["env", env, "admin", "releases", "summary"] as const,
  history: (env: AdminEnv, page: number) => ["env", env, "admin", "releases", "history", page] as const,
  preview: (transferId: string, accept: Accept) => [...RELEASE_PREVIEWS, transferId, accept] as const,
  rollbackPreview: (changesetId: string) => ["env", "production", "admin", "releases", "rollback-preview", changesetId] as const,
  rows: (transferId: string, dataset: DatasetId, category: DiffCategory, page: number, listSha256?: string) =>
    ["env", "production", "admin", "releases", "rows", transferId, dataset, category, page, listSha256] as const,
}

/**
 * What moves when a release or rollback lands: both summaries and the history.
 * A rollback also refreshes open transfer previews separately.
 */
export function landedQuery({ queryKey }: { queryKey: readonly unknown[] }): boolean {
  return queryKey[0] === "env" && queryKey[2] === "admin" && queryKey[3] === "releases" && (queryKey[4] === "summary" || queryKey[4] === "history")
}

// ── Access ─────────────────────────────────────────────────────────────────

export type ReleaseAccess = { kind: "off_host" } | { kind: "sign_in"; env: AdminEnv; text: string } | { kind: "ready" }

/** A release reads staging and writes production: it needs a session in both. */
export function releaseAccess({ adminHost, signedIn }: { adminHost: boolean; signedIn: Record<AdminEnv, boolean> }): ReleaseAccess {
  if (!adminHost) return { kind: "off_host" }
  if (!signedIn.staging) return { kind: "sign_in", env: "staging", text: "Sign in to staging to build a release." }
  if (!signedIn.production) return { kind: "sign_in", env: "production", text: "Sign in to production to release." }
  return { kind: "ready" }
}

// ── Include list ───────────────────────────────────────────────────────────

export interface Includable {
  id: DatasetId
  label: string
  count: number
  /** Drafts in staging the release leaves behind. */
  held: number
  empty: boolean
}

export function includable(summary: Pick<ReleaseSummary, "datasets">): Includable[] {
  const releasable = new Set<string>(DATASETS)
  return summary.datasets.flatMap((dataset) => {
    if (!dataset.available || !releasable.has(dataset.id)) return []
    const count = dataset.count ?? 0
    return [{ id: dataset.id as DatasetId, label: dataset.label, count, held: dataset.pendingDrafts ?? 0, empty: count === 0 }]
  })
}

// ── Drift and removals ─────────────────────────────────────────────────────

/** Each tick is the hash of the list it was given on; null is not ticked. */
export interface Ticks {
  drift: string | null
  removals: string | null
}

export const NO_TICKS: Ticks = { drift: null, removals: null }

export function acceptOf(ticks: Ticks): Accept {
  return { driftSha256: ticks.drift, removalsSha256: ticks.removals }
}

/** A tick survives only while its list is the same list. */
export function keepTicks(ticks: Ticks, preview: Pick<ReleasePreview, "driftSha256" | "removalsSha256">): Ticks {
  const drift = ticks.drift !== null && ticks.drift === preview.driftSha256 ? ticks.drift : null
  const removals = ticks.removals !== null && ticks.removals === preview.removalsSha256 ? ticks.removals : null
  return drift === ticks.drift && removals === ticks.removals ? ticks : { drift, removals }
}

/** The confirmation starts over when any of these change. */
export function releaseResetKey(transferId: string, preview: Pick<ReleasePreview, "previewSha256">, accept: Accept): string {
  return JSON.stringify([transferId, preview.previewSha256, accept.driftSha256, accept.removalsSha256])
}

// ── Builder ────────────────────────────────────────────────────────────────

export type TransferState =
  | { phase: "none" }
  | { phase: "running"; progress: TransferProgress | null; resume: boolean }
  | { phase: "ready"; transferId: string }
  /** Production holds a transfer this tab can resume or abandon (`error` null: left by a reload). */
  | { phase: "interrupted"; ids: TransferIds; error: unknown }
  /** Nothing reached production worth keeping. */
  | { phase: "failed"; error: unknown }

export interface BuilderState {
  selected: DatasetId[]
  transfer: TransferState
  ticks: Ticks
}

export type BuilderEvent =
  | { type: "toggle"; dataset: DatasetId }
  | { type: "start"; resume: boolean }
  | { type: "progress"; progress: TransferProgress }
  | { type: "ready"; transferId: string }
  | { type: "failed"; ids: TransferIds | null; error: unknown }
  | { type: "abandoned" }
  | { type: "tick"; list: keyof Ticks; hash: string | null }
  | { type: "preview"; preview: Pick<ReleasePreview, "driftSha256" | "removalsSha256"> }
  | { type: "stale" }
  | { type: "released" }

/** A transfer a reload left comes back with the datasets it carries, so its diff and ticks show. */
export function initialBuilder(saved: TransferIds | null): BuilderState {
  return { selected: saved ? saved.datasets : [], transfer: saved ? { phase: "interrupted", ids: saved, error: null } : { phase: "none" }, ticks: NO_TICKS }
}

/** The commit body: the hash the admin reviewed and each list they accepted. */
export function commitBody(preview: Pick<ReleasePreview, "previewSha256">, ticks: Ticks): { previewSha256: string; accept: Accept } {
  return { previewSha256: preview.previewSha256, accept: acceptOf(ticks) }
}

const COMMIT_OUTCOME: Record<string, "stale" | "unfinished" | "gone"> = {
  // The commit refused the body it was confirmed on: back to the diff, nothing ticked.
  preview_stale: "stale",
  drift_unaccepted: "stale",
  removals_unaccepted: "stale",
  // Production holds the transfer but not all of it: resume.
  transfer_incomplete: "unfinished",
  files_unstaged: "unfinished",
  // The transfer is gone: start again.
  transfer_closed: "gone",
  bundle_expired: "gone",
}

/** What a refused commit means for the builder; null leaves it as it is. */
export function commitOutcome(error: unknown): "stale" | "unfinished" | "gone" | null {
  return COMMIT_OUTCOME[referenceErrorCode(error) ?? ""] ?? null
}

/** A confirmation under way (re-auth to an unanswered send): the other one waits. */
export function confirmBusy(state: ConfirmState): boolean {
  return !["idle", "cancelled", "failed", "done"].includes(state.phase)
}

/** What a settled confirmation does to the builder; null leaves it as it is. */
export function commitEvent(state: ConfirmState, saved: TransferIds | null): BuilderEvent | null {
  if (state.phase === "done") return { type: "released" }
  if (state.phase !== "failed") return null
  switch (commitOutcome(state.error)) {
    case "stale":
      return { type: "stale" }
    case "unfinished":
      return { type: "failed", ids: saved, error: state.error }
    case "gone":
      return { type: "abandoned" }
    default:
      return null
  }
}

/** The dataset list waits while a transfer runs or a confirmation is out. */
export function includeLocked(transfer: TransferState, busy: boolean): boolean {
  return busy || transfer.phase === "running"
}

export type ChangesView = "interrupted" | "running" | "pick" | "prepare" | "preview"

/** What the "What changes" column shows. A ready transfer always shows its diff, datasets known or not. */
export function changesView({ transfer, selected }: BuilderState): ChangesView {
  if (transfer.phase === "interrupted" || transfer.phase === "running") return transfer.phase
  if (transfer.phase === "ready") return "preview"
  return selected.length === 0 ? "pick" : "prepare"
}

/** The transfer production holds for this builder, which a new selection abandons. */
export function discardable({ transfer }: BuilderState): string | null {
  if (transfer.phase === "ready") return transfer.transferId
  if (transfer.phase === "interrupted") return transfer.ids.transferId
  return null
}

export function builderReducer(state: BuilderState, event: BuilderEvent): BuilderState {
  const { transfer } = state
  switch (event.type) {
    case "toggle": {
      if (transfer.phase === "running") return state
      const selected = state.selected.includes(event.dataset)
        ? state.selected.filter((id) => id !== event.dataset)
        : DATASETS.filter((id) => id === event.dataset || state.selected.includes(id))
      // A transfer carries the datasets it was built from: a new pick needs a new one.
      return { selected, transfer: { phase: "none" }, ticks: NO_TICKS }
    }
    case "start":
      return transfer.phase === "running" ? state : { ...state, transfer: { phase: "running", progress: null, resume: event.resume }, ticks: NO_TICKS }
    case "progress":
      return transfer.phase === "running" ? { ...state, transfer: { ...transfer, progress: event.progress } } : state
    case "ready":
      return { ...state, transfer: { phase: "ready", transferId: event.transferId }, ticks: NO_TICKS }
    case "failed":
      return { ...state, transfer: event.ids ? { phase: "interrupted", ids: event.ids, error: event.error } : { phase: "failed", error: event.error } }
    case "abandoned":
      return { ...state, transfer: { phase: "none" }, ticks: NO_TICKS }
    case "tick":
      return transfer.phase === "ready" ? { ...state, ticks: { ...state.ticks, [event.list]: event.hash } } : state
    case "preview": {
      const ticks = keepTicks(state.ticks, event.preview)
      return ticks === state.ticks ? state : { ...state, ticks }
    }
    case "stale":
      return { ...state, ticks: NO_TICKS }
    case "released":
      return initialBuilder(null)
  }
}

// ── Release button ─────────────────────────────────────────────────────────

export type ReleaseAction =
  | { kind: "switch"; label: string; why: string }
  | { kind: "release"; label: string; why: null }
  | { kind: "blocked"; label: string; why: string }

/** "1 row", "1,315 rows". */
export const plural = (count: number, one: string) => (count === 1 ? `1 ${one}` : `${count.toLocaleString("en-GB")} ${one}s`)
const theseRows = (count: number) => (count === 1 ? "this 1 row" : `these ${plural(count, "row")}`)
export const driftTick = (count: number) => `Replace ${theseRows(count)} with staging’s version`
export const removalsTick = (count: number) => `Remove ${theseRows(count)} from production`
/** Matches the confirm kit's partial action: "Undo" for a rollback, "Restore" for a restore. */
export const undoOthers = (count: number, op: "rollback" | "restore" = "rollback") => {
  const verb = op === "rollback" ? "Undo" : "Restore"
  return count === 1 ? `${verb} the other row` : `${verb} the other ${plural(count, "row")}`
}
export const keepBlockedLabel = (undoable: number, blocked: number, op: "rollback" | "restore" = "rollback") =>
  `${undoOthers(undoable, op)} and keep ${blocked === 1 ? "this one as it is" : "these as they are"}`
export const blockedNote = (blocked: number) =>
  `The whole release can’t go back while ${blocked === 1 ? "this row is" : "these rows are"} blocked.`

function notCommittable(preview: ReleasePreview): string {
  const failing = preview.checks.find((check) => check.level === "error")
  if (failing) {
    const sentence = failing.message.replace(/\.$/, "")
    const count = failing.count > 0 ? ` (${plural(failing.count, "row")})` : ""
    return `${sentence}${count}. Fix them in staging, then prepare the release again.`
  }
  if (preview.issues.some((issue) => issue.field === "release")) return "Production already matches staging for these datasets. Nothing to release."
  return "Some rows did not pass the checks. Fix them in staging, then prepare the release again."
}

/** The release button opens the confirmation only for a release action, and only while nothing is in flight. */
export function canRelease(action: ReleaseAction | null, busy: boolean): boolean {
  return action?.kind === "release" && !busy
}

export function releaseAction(env: AdminEnv, preview: ReleasePreview, ticks: Ticks): ReleaseAction {
  const label = `Release ${preview.label} to production`
  if (env !== "production") return { kind: "switch", label: "Switch to production to release", why: "Releases are written while production is the environment in use." }
  if (!preview.committable) return { kind: "blocked", label, why: notCommittable(preview) }
  if (preview.driftSha256 !== null && ticks.drift !== preview.driftSha256) {
    return { kind: "blocked", label, why: "Tick the rows changed only in production to accept that this release replaces them." }
  }
  if (preview.removalsSha256 !== null && ticks.removals !== preview.removalsSha256) {
    return { kind: "blocked", label, why: "Tick the rows this release removes to accept the removals." }
  }
  return { kind: "release", label, why: null }
}

// ── Release confirmation ───────────────────────────────────────────────────

const count = (counts: Partial<Record<string, number>>, category: DiffCategory) => counts[category] ?? 0

export function releaseSubject(preview: ReleasePreview, ticks: Ticks): Extract<ConfirmSubject, { op: "release" }> {
  const counts: Partial<Record<DatasetId, Counts>> = {}
  let drift = 0
  let kept = 0
  for (const [dataset, byCategory] of Object.entries(preview.counts)) {
    if (!(DATASETS as readonly string[]).includes(dataset)) continue
    counts[dataset as DatasetId] = { added: count(byCategory, "added"), changed: count(byCategory, "changed"), removed: count(byCategory, "removed") }
    drift += count(byCategory, "drift")
    kept += count(byCategory, "kept")
  }
  return {
    op: "release",
    releaseNo: preview.label,
    counts,
    students: preview.impact.students,
    drift: ticks.drift !== null && ticks.drift === preview.driftSha256 ? drift : 0,
    kept,
  }
}

/** "Check again" after a lost commit answer: production's own record of the transfer. */
export function transferLanded(transfer: Pick<Transfer, "status" | "changesetId">): CheckResult<never> {
  if (transfer.status === "open") return { landed: null }
  return { landed: transfer.status === "committed" && transfer.changesetId !== null }
}

// ── History ────────────────────────────────────────────────────────────────

export interface HistoryAction {
  op: Extract<ConfirmOp, "rollback" | "restore">
  /** The changeset the server reverts: `revertTargetId`. */
  target: string
  label: string
}

/** Roll back a live or superseded release (R14), restore a rolled-back one; production only (R17). */
export function historyAction(changeset: ReleaseChangeset, env: AdminEnv): HistoryAction | null {
  if (env !== "production" || changeset.releaseNo === null || changeset.status === null || !changeset.revertTargetId) return null
  const label = releaseLabel(changeset.releaseNo)
  return { op: changeset.status === "rolled_back" ? "restore" : "rollback", target: changeset.revertTargetId, label }
}

const STATUS: Record<NonNullable<ReleaseStatus>, string> = { live: "Live", rolled_back: "Rolled back", superseded: "Superseded" }

export function statusText(status: ReleaseStatus): string | null {
  return status === null ? null : STATUS[status]
}

// ── Rollback ───────────────────────────────────────────────────────────────

export type RollbackChoice = "full" | "partial"

/** All-or-nothing unless rows are blocked; then only the rest, and only by choice. */
export function rollbackOptions(preview: Pick<RollbackPreview, "counts">): { full: boolean; partial: boolean } {
  const { undoable, blocked } = preview.counts
  return { full: blocked === 0 && undoable > 0, partial: blocked > 0 && undoable > 0 }
}

/** All-or-nothing by default; the partial choice is never made for the admin. */
export function initialChoice(preview: Pick<RollbackPreview, "counts">): RollbackChoice | null {
  return rollbackOptions(preview).full ? "full" : null
}

/** A choice belongs to the preview it was made on; a new preview starts over. */
export function choiceOn(
  picked: { sha: string | null; choice: RollbackChoice | null },
  preview: Pick<RollbackPreview, "counts" | "previewSha256">,
): RollbackChoice | null {
  return picked.sha === preview.previewSha256 ? picked.choice : initialChoice(preview)
}

export function rollbackBody(requestId: string, preview: Pick<RollbackPreview, "previewSha256">, choice: RollbackChoice) {
  return { requestId, previewSha256: preview.previewSha256, keepBlocked: choice === "partial" }
}

export function rollbackResetKey(changesetId: string, preview: Pick<RollbackPreview, "previewSha256">, choice: RollbackChoice): string {
  return JSON.stringify([changesetId, preview.previewSha256, choice])
}

export function rollbackSubject(op: HistoryAction["op"], label: string, preview: RollbackPreview, choice: RollbackChoice): ConfirmSubject {
  return {
    op,
    releaseNo: label,
    undoable: preview.counts.undoable,
    partial: choice === "partial",
    blocked: preview.blocked.map((row) => ({
      dataset: row.dataset,
      key: keyLabel(row.key),
      reason: row.reason,
      byRelease: row.byRelease === null ? null : releaseLabel(row.byRelease),
      message: row.message,
    })),
  }
}

/**
 * Request ids for one rollback dialog: one per preview and choice, so a retry
 * repeats it and a new choice makes a new one. The check after a lost answer
 * asks after the id that went out, even if a refetch has moved the preview.
 */
export function createRequestIds() {
  const ids = new Map<string, string>()
  let sent: string | null = null
  const idFor = (key: string) => {
    const known = ids.get(key)
    if (known) return known
    const id = crypto.randomUUID()
    ids.set(key, id)
    return id
  }
  return {
    idFor,
    sent(id: string) {
      sent = id
    },
    lookup: (key: string) => sent ?? idFor(key),
  }
}

const ROLLBACK_RELOAD = new Set(["preview_stale", "rollback_blocked", "request_reused"])

/** A refusal that means production moved: a new preview, and the choice made on the old one goes. */
export function rollbackReload(state: ConfirmState): boolean {
  return state.phase === "failed" && ROLLBACK_RELOAD.has(referenceErrorCode(state.error) ?? "")
}

/**
 * After a rollback lands: history, the live release and release previews move.
 * Check again and the done effect may both ask; the second joins a refetch
 * already out instead of aborting it (production allows one preview at a time).
 */
export function refreshAfterRollback(client: QueryClient): Promise<unknown> {
  const options = { cancelRefetch: false }
  return Promise.all([
    client.invalidateQueries({ predicate: landedQuery }, options),
    client.invalidateQueries({ queryKey: RELEASE_PREVIEWS }, options),
  ])
}

/**
 * What a rollback's confirmation sends and checks. Both answer as soon as
 * production does: the refetches that follow never hold a landed rollback in
 * `sending` (the done effect refreshes too).
 */
export function rollbackRequests(deps: {
  send(signal: AbortSignal): Promise<ReleaseChangeset>
  history(): Promise<readonly Pick<ReleaseChangeset, "requestId">[]>
  /** The request identity that went out. */
  requestId(): string
  refresh(): Promise<unknown>
}): Pick<ConfirmDeps<ReleaseChangeset>, "submit" | "check"> {
  return {
    submit: (signal) => deps.send(signal),
    check: async () => {
      const checked = rollbackLanded(await deps.history(), deps.requestId())
      if (checked.landed) void deps.refresh()
      return checked
    },
  }
}

/**
 * One page of a drift or removals list, read against the list's hash. A
 * `preview_stale` answer means the list moved: the release preview is asked
 * again, and its new hash brings a fresh list.
 */
export function readTransferRows(
  client: QueryClient,
  transferId: string,
  query: Parameters<typeof listTransferRows>[1],
  options: Parameters<typeof listTransferRows>[2],
) {
  return listTransferRows(transferId, query, options).catch((err: unknown) => {
    // Joins a preview refetch already out: production allows one preview at a time.
    if (referenceErrorCode(err) === "preview_stale") void client.invalidateQueries({ queryKey: RELEASE_PREVIEWS }, { cancelRefetch: false })
    throw err
  })
}

/** "Check again" after a lost rollback answer: the history either has the request or not. */
export function rollbackLanded(rows: readonly Pick<ReleaseChangeset, "requestId">[], requestId: string): CheckResult<never> {
  return { landed: rows.some((row) => row.requestId === requestId) }
}

// ── Copy ───────────────────────────────────────────────────────────────────

const PREPARE_AGAIN = "Prepare the release again."

const CODE_TEXT: Record<string, string> = {
  bundle_expired: `The frozen copy of staging expired. ${PREPARE_AGAIN}`,
  busy_retry: "The database is busy. Wait a moment, then try again.",
  chunk_mismatch: `Part of the data changed on the way to production. ${PREPARE_AGAIN}`,
  copy_failed: "A source file could not be copied. Try again in a moment.",
  dataset_unavailable: "That dataset cannot be released. Pick another one.",
  drift_unaccepted: "Rows changed only in production since you ticked them. Review the list again.",
  edit_in_staging: releaseRefusal("edit_in_staging") ?? "",
  elevation_required: "Production asked you to sign in again. Confirm it’s you, then try again.",
  empty_dataset: "A dataset you picked has no rows in staging. Leave it out or fill it first.",
  file_rejected: `Production refused a source file. Fix it in staging, then ${PREPARE_AGAIN.toLowerCase()}`,
  files_unstaged: "Some source files have not reached production yet. Resume the transfer.",
  invalid: "Some rows did not pass the checks. Fix them in staging, then prepare the release again.",
  link_refused: "Production could not fetch a source file from staging. Try again in a moment.",
  not_found: `That part of the release is no longer there. ${PREPARE_AGAIN}`,
  preview_stale: "Production changed since this preview. Review the new preview.",
  release_in_production: releaseRefusal("release_in_production") ?? "",
  removals_unaccepted: "The rows this release removes changed since you ticked them. Review the list again.",
  request_reused: "That choice was already sent with a different one. Open the rollback again.",
  rollback_blocked: "Some rows can no longer be undone. Review the rollback again.",
  schema_version: `Staging and production have different data formats. Update production first, then ${PREPARE_AGAIN.toLowerCase()}`,
  too_large: "The release is too large to send in one go. Pick fewer datasets.",
  too_many_requests: "Previews are limited to one at a time. Wait a moment, then try again.",
  too_slow_here: "Copying source files is slow right now. Resume the transfer later.",
  transfer_closed: `This transfer is already finished or abandoned. ${PREPARE_AGAIN}`,
  transfer_incomplete: "Some parts have not reached production yet. Resume the transfer.",
}

/** Every error code the release routes return (client contract). */
export const CONTRACT_CODES = Object.keys(CODE_TEXT)

export function releaseErrorText(error: unknown): string {
  const wait = previewWait(error)
  if (wait !== null) return `Previews are limited to one at a time. Wait ${plural(wait, "second")}, then try again.`
  if (error instanceof ChunkCorruptError) return `Part ${error.seq} of ${DATASET_LABEL[error.dataset]} did not arrive intact. ${PREPARE_AGAIN}`
  if (error instanceof PromotionUnfinishedError) return "Production is still finishing the release. Check the history in a minute."
  if (error instanceof ApiError) {
    const code = referenceErrorCode(error)
    if (code === "file_rejected") {
      const reason = referenceErrorDetail(error)?.reason
      if (typeof reason === "string" && reason) return `Production refused a source file: ${reason.replace(/\.$/, "")}. ${PREPARE_AGAIN}`
    }
    if (code && CODE_TEXT[code]) return CODE_TEXT[code]
    if (error.status === 0) return "Lemely couldn’t reach the server. Check your connection, then try again."
    if (error.status >= 500) return "The server had a problem. Try again in a moment."
  }
  if (error instanceof DOMException && error.name === "AbortError") return "Stopped."
  return "Something went wrong. Try again."
}

export function progressText(progress: TransferProgress): string {
  switch (progress.phase) {
    case "bundle":
      return "Freezing staging…"
    case "chunks":
      return `Sending part ${progress.chunksDone} of ${progress.chunksTotal}`
    case "files":
      return `Copying source file ${progress.filesDone} of ${progress.filesTotal}`
    case "done":
      return "Everything is in production. Preparing the preview…"
  }
}

type Versions = { schemaVersions: Partial<Record<DatasetId, number>> }

export type Drift = { kind: "match"; text: string } | { kind: "behind"; datasets: DatasetId[]; text: string } | { kind: "unknown"; text: string }

/**
 * Production's dataset versions against staging's, from the two summaries.
 * The schema revision is an opaque id, so it says only "different", never who
 * is behind; the versions are numbers and say both.
 */
export function driftOf(staging: Versions | undefined, production: Versions | undefined): Drift {
  if (production === undefined) return { kind: "unknown", text: "Sign in to production to compare" }
  if (staging === undefined) return { kind: "unknown", text: "Can't compare: couldn't read staging" }
  // A dataset production has and staging doesn't name can't be placed either way.
  const unlisted = DATASETS.filter((id) => production.schemaVersions[id] !== undefined && typeof staging.schemaVersions[id] !== "number")
  if (unlisted.length > 0) return { kind: "unknown", text: `Can't compare: staging doesn't list ${unlisted.length === 1 ? DATASET_LABEL[unlisted[0]] : `${unlisted.length} datasets`}` }
  const datasets = DATASETS.filter((id) => {
    const want = staging.schemaVersions[id]
    return want !== undefined && (production.schemaVersions[id] ?? 0) < want
  })
  if (datasets.length === 0) return { kind: "match", text: "Production matches staging" }
  const text = datasets.length === 1 ? `Production is behind on ${DATASET_LABEL[datasets[0]]}` : `Production is behind on ${datasets.length} datasets`
  return { kind: "behind", datasets, text }
}
