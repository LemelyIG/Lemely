import { fetchBlobUrl, request } from "@/lib/api"
import type { AdminEnv } from "@/lib/adminEnv"
import { ApiError } from "@/lib/api"
import { referenceErrorCode, referenceErrorDetail, type CallOptions, type ChangeCounts, type Changeset, type DatasetId, type JsonObject, type Page, type ReferenceSummary, type RowState } from "@/lib/adminReference"
import { elevatedRequest } from "@/lib/elevation"

/*
 * Typed calls for releases (the plan's HTTP tables, phase 3). Each call names
 * the environment its route lives in: a bundle is staging's, a transfer is
 * production's, so a tab switching mid-way never sends one to the other.
 * Production writes that need a fresh sign-in go through `elevatedRequest`.
 */

export interface ManifestChunk {
  seq: number
  bytes: number
  sha256: string
}

export interface ManifestDataset {
  schemaVersion: number
  count: number
  rowsSha256: string
  chunks: ManifestChunk[]
  excluded: { locked: number; protected: number; pendingDrafts: number }
}

export interface Manifest {
  format: 1
  environment: "staging"
  bundleId: string
  createdAt: string
  schemaRevision: string
  referenceVersion: number
  datasets: Partial<Record<DatasetId, ManifestDataset>>
}

export interface Bundle {
  manifest: Manifest
  manifestSha256: string
  expiresAt: string
}

/** A chunk production still lacks, with the manifest's hash, so a resumed transfer checks bytes before sending. */
export interface MissingChunk {
  dataset: DatasetId
  seq: number
  sha256: string
}

/** A corpus file the release needs; done once `staged` (held in production) or `promoted`. */
export interface TransferFile {
  sha256: string
  bytes: number | null
  status: "needed" | "staged" | "promoted"
  error: string | null
}

export interface Transfer {
  id: string
  status: "open" | "committed" | "abandoned"
  missingChunks: MissingChunk[]
  files: TransferFile[]
  changesetId: string | null
  releaseNo: number | null
  expiresAt: string
}

export interface Accept {
  driftSha256: string | null
  removalsSha256: string | null
}

export type DiffCategory = "added" | "changed" | "removed" | "adopted" | "unchanged" | "drift" | "kept"

export interface ReleaseCheck {
  code: string
  level: "ok" | "warning" | "error"
  message: string
  count: number
}

export interface DiffRow {
  dataset: DatasetId
  key: JsonObject
  keyId: string
  category: DiffCategory
  live: RowState | null
  target: JsonObject | null
  note: string | null
}

/** A row that fails a check; `field` is the check's code, or "release" when nothing changes. */
export interface ReleaseIssue {
  dataset: DatasetId
  key: JsonObject
  field: string
  message: string
}

export interface ReleasePreview {
  previewSha256: string
  nextReleaseNo: number
  /** How admins name it: "R-0004". */
  label: string
  counts: Partial<Record<DatasetId, Partial<Record<DiffCategory, number>>>>
  /** Up to five rows per dataset and category; never unchanged rows. */
  samples: DiffRow[]
  checks: ReleaseCheck[]
  issues: ReleaseIssue[]
  /** Students taking the affected subjects, and how many subjects. */
  impact: { students: number; subjects: number }
  driftSha256: string | null
  removalsSha256: string | null
  committable: boolean
}

export type ReleaseStatus = "live" | "rolled_back" | "superseded" | null

export type BlockedReason = "teacher" | "changed" | "in_use" | "object_missing"

/** A row a rollback cannot restore, and why; `byRelease` is the later release's number. */
export interface Blocker {
  dataset: DatasetId
  key: JsonObject
  keyId: string
  reason: BlockedReason
  byRelease: number | null
  /** For `in_use`: what still uses the row, in admin words. */
  message: string | null
}

/** A changeset as the history reads it. `status` is null on write answers and on non-releases. */
export type ReleaseChangeset = Omit<Changeset, "kind"> & {
  kind: "publish" | "rollback" | "release"
  releaseNo: number | null
  kept: Blocker[] | null
  status: ReleaseStatus
  /** The newest link of the revert chain: roll back or restore that id. */
  revertTargetId: string | null
}

export type CommitAnswer = ReleaseChangeset | { status: "promoting"; remaining: number }

export interface RollbackPreview {
  previewSha256: string
  counts: { undoable: number; blocked: number }
  blocked: Blocker[]
}

export interface LiveRelease {
  no: number
  label: string
  at: string
  by: string | null
}

export type ReleaseSummary = ReferenceSummary & {
  schemaVersions: Partial<Record<DatasetId, number>>
  liveRelease: LiveRelease | null
}

export type { ChangeCounts }

/** How admins name release `no`: R-0004. */
export function releaseLabel(no: number): string {
  return `R-${String(no).padStart(4, "0")}`
}

export function keptCount(changeset: Pick<ReleaseChangeset, "kept">): number {
  return changeset.kept?.length ?? 0
}

const RELEASE = "/admin/reference/release"
const REFERENCE = "/admin/reference"
const id = encodeURIComponent

type Signal = Pick<CallOptions, "signal">

function json(method: string, body: object, env: AdminEnv, { signal }: Signal = {}) {
  return { env, method, body: JSON.stringify(body), signal }
}

// Staging: the bundle.

export function createBundle(datasets: DatasetId[], options: Signal = {}): Promise<Bundle> {
  return request(`${RELEASE}/bundles`, json("POST", { datasets }, "staging", options))
}

/** The chunk's exact bytes: hashed as they came, never parsed first. */
export async function getBundleChunk(bundleId: string, dataset: DatasetId, seq: number, { signal }: Signal = {}): Promise<ArrayBuffer> {
  const url = await fetchBlobUrl(`${RELEASE}/bundles/${id(bundleId)}/chunks/${dataset}/${seq}`, { env: "staging", signal })
  try {
    return await (await fetch(url, { signal })).arrayBuffer()
  } finally {
    URL.revokeObjectURL(url)
  }
}

export function createBundleLink(bundleId: string, sha256: string, options: Signal = {}): Promise<{ url: string; expiresInSeconds: number }> {
  return request(`${RELEASE}/bundles/${id(bundleId)}/links`, json("POST", { sha256 }, "staging", options))
}

// Production: the transfer.

export function createTransfer(bundle: Pick<Bundle, "manifest" | "manifestSha256">, options: Signal = {}): Promise<Transfer> {
  const { manifest, manifestSha256 } = bundle
  return request(`${RELEASE}/transfers`, json("POST", { manifest, manifestSha256 }, "production", options))
}

export function getTransfer(transferId: string, { signal }: Signal = {}): Promise<Transfer> {
  return request(`${RELEASE}/transfers/${id(transferId)}`, { env: "production", signal })
}

export function putTransferChunk(
  transferId: string,
  chunk: { dataset: DatasetId; seq: number; sha256: string; body: ArrayBuffer },
  { signal }: Signal = {},
): Promise<void> {
  return request(`${RELEASE}/transfers/${id(transferId)}/chunks/${chunk.dataset}/${chunk.seq}`, {
    env: "production",
    method: "PUT",
    body: chunk.body,
    headers: { "Content-Type": "application/octet-stream", "X-Chunk-Sha256": chunk.sha256 },
    signal,
  })
}

export function deleteTransfer(transferId: string, options: Signal = {}): Promise<void> {
  return request(`${RELEASE}/transfers/${id(transferId)}`, { env: "production", method: "DELETE", signal: options.signal })
}

export function stageTransferFile(
  transferId: string,
  file: { sha256: string; url: string },
  options: Signal = {},
): Promise<{ status: "staged" | "present" }> {
  return request(`${RELEASE}/transfers/${id(transferId)}/files`, json("POST", file, "production", options))
}

export function previewTransfer(transferId: string, accept: Accept, options: Signal = {}): Promise<ReleasePreview> {
  return request(`${RELEASE}/transfers/${id(transferId)}/preview`, json("POST", { accept }, "production", options))
}

export function listTransferRows(
  transferId: string,
  query: { dataset: DatasetId; category: DiffCategory; page: number; pageSize: number; listSha256?: string },
  { signal }: Signal = {},
): Promise<Page<DiffRow>> {
  const search = new URLSearchParams({ ...query, page: String(query.page), pageSize: String(query.pageSize) })
  return request(`${RELEASE}/transfers/${id(transferId)}/rows?${search}`, { env: "production", signal })
}

/** Elevated. A retry with the same `previewSha256` returns the changeset the first one made. */
export function commitTransfer(
  transferId: string,
  body: { previewSha256: string; accept: Accept; reason?: string },
  options: Signal = {},
): Promise<CommitAnswer> {
  return elevatedRequest(`production`, `${RELEASE}/transfers/${id(transferId)}/commit`, json("POST", body, "production", options))
}

// Reads either side, named explicitly so one tab can show both.

export function getReleaseSummary(env: AdminEnv, { signal }: Signal = {}): Promise<ReleaseSummary> {
  return request(`${REFERENCE}/summary`, { env, signal })
}

export function listReleaseChangesets(page: number, env: AdminEnv, { signal }: Signal = {}): Promise<Page<ReleaseChangeset>> {
  return request(`${REFERENCE}/changesets?page=${page}`, { env, signal })
}

// Rollback and restore.

export function previewRollback(changesetId: string, env: AdminEnv, options: Signal = {}): Promise<RollbackPreview> {
  return request(`${REFERENCE}/changesets/${id(changesetId)}/rollback/preview`, json("POST", {}, env, options))
}

/** Elevated; production's rollback, which also restores a rolled-back release. Same `requestId` on every retry. */
export function rollbackInProduction(
  changesetId: string,
  body: { requestId: string; previewSha256: string; reason?: string; keepBlocked?: boolean },
  options: Signal = {},
): Promise<ReleaseChangeset> {
  // keepBlocked is sent even when false: only the admin's explicit choice makes it true.
  const sent = { ...body, keepBlocked: body.keepBlocked ?? false }
  return elevatedRequest("production", `${REFERENCE}/changesets/${id(changesetId)}/rollback`, json("POST", sent, "production", options))
}

const ENV_REFUSED: Record<string, string> = {
  release_in_production: "This only works while production is the environment in use. Switch to production, then try again.",
  edit_in_staging: "Releases are built from staging. Switch to staging, then try again.",
}

/** Plain words for a release refusal about the environment in use (409), or null for any other. */
export function releaseRefusal(error: unknown): string | null {
  const code = typeof error === "string" ? error : referenceErrorCode(error)
  return (code && ENV_REFUSED[code]) || null
}

/** A rollback preview refused for coming too soon (429): seconds to wait, else null. */
export function previewWait(error: unknown): number | null {
  if (!(error instanceof ApiError) || error.status !== 429 || referenceErrorCode(error) !== "too_many_requests") return null
  const seconds = referenceErrorDetail(error)?.retryAfterSeconds
  if (typeof seconds === "number" && seconds > 0) return Math.ceil(seconds)
  return error.retryAfter !== undefined ? Math.max(1, Math.ceil(error.retryAfter)) : 1
}

/** The database was busy: 503 in production, 409 in staging. Safe to resend the same body. */
export function isBusy(error: unknown): boolean {
  return referenceErrorCode(error) === "busy_retry"
}
