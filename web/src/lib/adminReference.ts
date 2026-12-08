import { ApiError, fetchBlobUrl, request } from "@/lib/api"
import { activeEnv, subscribeAdminEnv, type AdminEnv } from "@/lib/adminEnv"
import { sessionGeneration } from "@/lib/auth/storage"
import type { CorpusKind, CorpusSessionMonth } from "@/lib/corpusFilename"

/*
 * Typed calls for `/api/admin/reference` (the plan's HTTP table). No call takes a
 * fallback: an empty answer here reads as "no data", which must be a fact.
 *
 * Every call goes through `api.ts`, which fixes the environment and sign-in when
 * the call is made. A caller that may run later (a retry) passes `env`.
 */

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue }
export type JsonObject = { [key: string]: JsonValue }

export const DATASETS = ["grade_boundaries", "mark_schemes", "exam_dates", "catalogue", "corpus_files"] as const
export type DatasetId = (typeof DATASETS)[number]
/** The console also lists question papers, which have no rows yet. */
export type SummaryId = DatasetId | "question_papers"

export interface DatasetSummary {
  id: SummaryId
  label: string
  available: boolean
  /** Figures are null when the dataset is not available or has no such measure. */
  count: number | null
  coveragePct: number | null
  gaps: number | null
  pendingDrafts: number | null
}

export interface ReferenceSummary {
  environment: AdminEnv | null
  writable: boolean
  schemaRevision: string | null
  referenceVersion: number
  datasets: DatasetSummary[]
  /** Findings not marked expected, by severity. Absent from servers before anomalies. */
  openAnomalies?: Record<AnomalySeverity, number>
}

export const ANOMALY_RULES = [
  "boundary_outlier",
  "boundary_grades",
  "dataset_empty",
  "corpus_object",
  "scheme_total",
  "source_broken",
  "scheme_missing",
  "paper_file_missing",
  "corpus_unlinked",
  "row_unverified",
  "zone_dates",
  "session_missing",
] as const
export type AnomalyRule = (typeof ANOMALY_RULES)[number]
export type AnomalySeverity = "high" | "medium" | "low"
/** The server's limit on an ack reason or an alert note, after trimming. */
export const REASON_MAX_CHARS = 2000

export interface Finding {
  rule: AnomalyRule
  severity: AnomalySeverity
  dataset: DatasetId
  key: JsonObject
  /** Null when the finding is about a whole dataset rather than a row. */
  keyId: string | null
  detail: JsonObject
  findingSha256: string
  sourceUrl: string | null
}

export interface AnomalyAck {
  id: string
  rule: AnomalyRule
  dataset: DatasetId
  key: JsonObject
  keyId: string | null
  findingSha256: string
  reason: string
  ackedBy: string | null
  /** Display name, else email; null when the account is gone. Show this, never the id. */
  ackedByName: string | null
  createdAt: string
}

export interface AnomalyQuery {
  rule?: AnomalyRule
  severity?: AnomalySeverity
  dataset?: DatasetId
  includeAcked?: boolean
  page?: number
  pageSize?: number
}

export interface AnomalyPage {
  findings: (Finding & { ack: AnomalyAck | null })[]
  counts: { total: number; open: number; acked: number; byRule: Partial<Record<AnomalyRule, { total: number; open: number; acked: number }>> }
  checkedAt: string
  /** Some rule has more findings than the list carries. */
  truncated: boolean
  page: number
  pageSize: number
  total: number
}

export interface AckBody {
  rule: AnomalyRule
  dataset: DatasetId
  key: JsonObject
  findingSha256: string
  reason: string
}

export interface Page<T> {
  rows: T[]
  total: number
  page: number
}

/** The draft a row carries in a listing. */
export interface RowDraft {
  id: string
  op: "upsert" | "delete"
  revision: number
  payload: JsonObject | null
  /** The live row's hash when the draft was made; null for a draft of a row not live yet. */
  baseSha256: string | null
  /** The live row has changed since: the draft must be discarded and made again. */
  stale: boolean
}

export interface ReferenceRow {
  keyId: string
  key: JsonObject
  /**
   * Null when there is no live row: a draft of a row not live yet (`draft` set),
   * or a row removed between the server's two reads (`draft` null), which is gone.
   */
  row: JsonObject | null
  rowSha256: string | null
  owner: string | null
  lockedReason: string | null
  draft: RowDraft | null
  updatedAt: string | null
}

export type RowStatus = "live" | "draft" | "locked"
export type RowSource = "admin" | "import"

export interface RowQuery {
  subject?: string
  session?: string
  status?: RowStatus
  source?: RowSource
  q?: string
  sort?: string
  dir?: "asc" | "desc"
  page?: number
  pageSize?: number
}

export const COVERAGE_STATES = ["loaded", "ready", "missing", "not_expected", "not_offered"] as const
export type CoverageState = (typeof COVERAGE_STATES)[number]

export interface CoverageCell {
  session: string
  state: CoverageState
  have: number
  expected: number
}

export interface Coverage {
  sessions: string[]
  subjects: { code: string; name: string; cells: CoverageCell[] }[]
}

export interface ChangeCounts {
  added: number
  changed: number
  removed: number
}

export interface Changeset {
  id: string
  position: number
  kind: "publish" | "rollback"
  datasets: DatasetId[]
  summary: Partial<Record<DatasetId, ChangeCounts>>
  reason: string
  requestId: string
  revertsId: string | null
  rolledBackBy: string | null
  createdBy: string | null
  createdAt: string
}

export interface RowState {
  row: JsonObject
  owner: string | null
}

export interface ChangeRow {
  dataset: DatasetId
  key: JsonObject
  before: RowState | null
  after: RowState | null
}

export type ChangesetDetail = Changeset & Page<ChangeRow>

export interface Draft {
  id: string
  dataset: DatasetId
  key: JsonObject
  keyId: string
  op: "upsert" | "delete"
  payload: JsonObject | null
  baseSha256: string | null
  revision: number
  origin: string
  status: "pending" | "published" | "discarded"
  importId: string | null
  uploadId: string | null
  changesetId: string | null
  createdBy: string | null
  createdAt: string
}

/** A draft as the review lists it, beside the row it would change. */
export interface DraftListing extends Draft {
  live: RowState | null
  stale: boolean
}

export interface Issue {
  row: number | null
  field: string | null
  message: string
  level: "error" | "warning"
}

export interface SaveDraftBody {
  op: "upsert" | "delete"
  key: JsonObject
  payload?: JsonObject
  baseSha256: string | null
  draftRevision?: number
  /** `anomaly_fix` when the editor was opened from an anomaly's Fix. */
  origin: "admin" | "anomaly_fix"
}

export interface ImportFile {
  format: "csv" | "json"
  content: string
}

export interface ImportPreview {
  previewSha256: string
  counts: { added: number; changed: number; unchanged: number }
  rows: {
    row: number
    key: JsonObject
    keyId: string
    baseSha256: string | null
    status: "added" | "changed" | "unchanged"
    payload: JsonObject
  }[]
  issues: Issue[]
}

export interface PaperRef {
  board: "caie" | "edexcel" | "oxford_aqa"
  subjectCode: string
  sessionMonth: CorpusSessionMonth
  sessionYear: number | null
  paperNumber: number
  paperVariant: number
}

export interface CreateUploadBody {
  sha256: string
  bytes: number
  filename: string
  contentType: string
}

export type CreatedUpload =
  | { status: "upload"; uploadId: string; uploadUrl: string; expiresAt: string }
  | { status: "exists"; uploadId: string }

export interface FinalizeUploadBody {
  kind: CorpusKind
  paper?: PaperRef | null
  sourceUrl?: string | null
}

/** What a finalized upload becomes: a draft of one source file. */
export type CorpusDraft = Draft & { dataset: "corpus_files"; op: "upsert"; origin: "admin" }

export interface CallOptions {
  env?: AdminEnv
  signal?: AbortSignal
}

const ROOT = "/admin/reference"

function queryString(params: object): string {
  const search = new URLSearchParams()
  for (const [name, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(name, String(value))
  }
  const text = search.toString()
  return text === "" ? "" : `?${text}`
}

function post<T>(path: string, body: object, options: CallOptions): Promise<T> {
  return request<T>(`${ROOT}${path}`, { ...options, method: "POST", body: JSON.stringify(body) })
}

function get<T>(path: string, options: CallOptions): Promise<T> {
  return request<T>(`${ROOT}${path}`, options)
}

// Reads, in both environments.

export function getReferenceSummary(options: CallOptions = {}): Promise<ReferenceSummary> {
  return get("/summary", options)
}

export function listReferenceRows(dataset: DatasetId, query: RowQuery, options: CallOptions = {}): Promise<Page<ReferenceRow>> {
  return get(`/${dataset}/rows${queryString(query)}`, options)
}

/** One row in full: the only read that carries a mark scheme's payload. */
export function getReferenceRow(dataset: DatasetId, key: JsonObject, options: CallOptions = {}): Promise<ReferenceRow> {
  return get(`/${dataset}/row${queryString({ key: JSON.stringify(key) })}`, options)
}

export function getReferenceCoverage(dataset: DatasetId, options: CallOptions = {}): Promise<Coverage> {
  return get(`/${dataset}/coverage`, options)
}

export function listChangesets(page: number, options: CallOptions = {}): Promise<Page<Changeset>> {
  return get(`/changesets${queryString({ page })}`, options)
}

export function getChangeset(id: string, page: number, options: CallOptions = {}): Promise<ChangesetDetail> {
  return get(`/changesets/${encodeURIComponent(id)}${queryString({ page })}`, options)
}

export function getCorpusFileLink(sha256: string, options: CallOptions = {}): Promise<{ url: string; expiresInSeconds: number }> {
  return get(`/corpus_files/${encodeURIComponent(sha256)}/link`, options)
}

/**
 * Every live row as a file, or `null` when the admin has moved on (another
 * environment, or signed out) since asking: the file would be mislabelled.
 * The caller revokes the URL.
 */
export async function exportReference(
  dataset: DatasetId,
  format: "csv" | "json",
): Promise<{ url: string; filename: string } | null> {
  const env = activeEnv()
  const generation = sessionGeneration(env)
  let switched = false
  const unsubscribe = subscribeAdminEnv(() => {
    switched = true
  })
  let url: string
  try {
    url = await fetchBlobUrl(`${ROOT}/${dataset}/export?format=${format}`, { env: env ?? undefined })
  } finally {
    unsubscribe()
  }
  if (switched || activeEnv() !== env || sessionGeneration(env) !== generation) {
    URL.revokeObjectURL(url)
    return null
  }
  return { url, filename: `lemely-${dataset.replaceAll("_", "-")}${env ? `-${env}` : ""}.${format}` }
}

// Staging only: the server answers anything else with 409 `edit_in_staging`.

export function saveDraft(dataset: DatasetId, body: SaveDraftBody, options: CallOptions = {}): Promise<Draft> {
  return post(`/${dataset}/drafts`, body, options)
}

export function listAnomalies(query: AnomalyQuery, options: CallOptions = {}): Promise<AnomalyPage> {
  return get(`/anomalies${queryString(query)}`, options)
}

/** Staging only. 409 `finding_changed{current}` when the finding is no longer the one shown. */
export function ackFinding(body: AckBody, options: CallOptions = {}): Promise<AnomalyAck> {
  return post("/anomalies/ack", body, options)
}

export function unackFinding(id: string, options: CallOptions = {}): Promise<void> {
  return request(`${ROOT}/anomalies/ack/${encodeURIComponent(id)}`, { ...options, method: "DELETE" })
}

export function listDrafts(page: number, options: CallOptions = {}): Promise<Page<DraftListing>> {
  return get(`/drafts${queryString({ page })}`, options)
}

export function discardDraft(id: string, revision: number, options: CallOptions = {}): Promise<void> {
  return request(`${ROOT}/drafts/${encodeURIComponent(id)}${queryString({ revision })}`, { ...options, method: "DELETE" })
}

export function previewImport(dataset: DatasetId, file: ImportFile, options: CallOptions = {}): Promise<ImportPreview> {
  return post(`/${dataset}/import?dryRun=true`, file, options)
}

export function commitImport(
  dataset: DatasetId,
  body: ImportFile & { previewSha256: string },
  options: CallOptions = {},
): Promise<{ created: number; importId: string | null }> {
  return post(`/${dataset}/import`, body, options)
}

export function publishDrafts(
  body: { requestId: string; drafts: { id: string; revision: number }[]; reason?: string },
  options: CallOptions = {},
): Promise<Changeset> {
  return post("/publish", body, options)
}

export function rollbackChangeset(
  id: string,
  body: { requestId: string; reason?: string },
  options: CallOptions = {},
): Promise<Changeset> {
  return post(`/changesets/${encodeURIComponent(id)}/rollback`, body, options)
}

export function createCorpusUpload(body: CreateUploadBody, options: CallOptions = {}): Promise<CreatedUpload> {
  return post("/corpus_files/uploads", body, options)
}

export function finalizeCorpusUpload(id: string, body: FinalizeUploadBody, options: CallOptions = {}): Promise<CorpusDraft> {
  return post(`/corpus_files/uploads/${encodeURIComponent(id)}/finalize`, body, options)
}

/** The contract's `{code, …}` of a refusal, whether the body is flat or under FastAPI's `detail`. */
export function referenceErrorCode(err: unknown): string | null {
  const code = referenceErrorDetail(err)?.code
  return typeof code === "string" ? code : null
}

/** The `{code, …}` object a refusal carries, wherever the server put it. */
export function referenceErrorDetail(err: unknown): Record<string, unknown> | null {
  if (!(err instanceof ApiError)) return null
  for (const value of [err.detail, err.body]) {
    if (value !== null && typeof value === "object" && "code" in value && typeof value.code === "string") {
      return value as Record<string, unknown>
    }
  }
  return null
}
