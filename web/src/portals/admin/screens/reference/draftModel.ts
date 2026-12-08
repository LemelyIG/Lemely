import type { QueryClient } from "@tanstack/react-query"
import { activeEnv, type AdminEnv } from "@/lib/adminEnv"
import {
  ackFinding,
  commitImport,
  discardDraft,
  previewImport,
  publishDrafts,
  referenceErrorCode,
  referenceErrorDetail,
  rollbackChangeset,
  unackFinding,
  type AnomalyAck,
  type DatasetId,
  type DraftListing,
  type Finding,
  type ImportFile,
  type JsonObject,
  type JsonValue,
  type PaperRef,
  type ReferenceRow,
  type SaveDraftBody,
} from "@/lib/adminReference"
import { adminMutationFailureMessage } from "@/lib/adminOutcome"
import { ApiError } from "@/lib/api"
import { parseCorpusFilename, type CorpusKind } from "@/lib/corpusFilename"
import { corpusContentType, CorpusUploadError } from "@/lib/corpusUpload"
import { isArchive, readZipEntries, ZIP_LIMITS, ZipMember, ZipRefusedError } from "@/lib/zipEntries"
import { ackBody, reasonProblem } from "./anomalyModel"
import { canEdit, canWrite, linkTarget, rowGone } from "./referenceModel"

/*
 * Staging edits with no React in them: who may write, what an open editor
 * holds, how a refusal reads, and what an upload plan must settle before
 * anything is sent. Loaded only once a write is allowed.
 */

export { canEdit, canWrite, rowGone }

// ── Where a write goes ─────────────────────────────────────────────────────

/** The admin switched environment after this began; nothing was sent. */
export class EnvironmentMovedError extends Error {
  constructor() {
    super("The environment changed, so nothing was sent.")
    this.name = "EnvironmentMovedError"
  }
}

/** The environment a write began in, while it is still the one in force. */
export function boundEnv(env: AdminEnv | null): AdminEnv {
  if (env === null || activeEnv() !== env) throw new EnvironmentMovedError()
  return env
}

/** How long a write waits for an answer before it counts as unanswered. */
const ANSWER_WITHIN_MS = 60_000

export async function publishIn(env: AdminEnv | null, body: { requestId: string; drafts: { id: string; revision: number }[]; reason?: string }) {
  return publishDrafts(body, { env: boundEnv(env), signal: AbortSignal.timeout(ANSWER_WITHIN_MS) })
}

export async function discardIn(env: AdminEnv | null, draft: { id: string; revision: number }) {
  return discardDraft(draft.id, draft.revision, { env: boundEnv(env) })
}

export async function rollbackIn(env: AdminEnv | null, id: string, body: { requestId: string; reason?: string }) {
  return rollbackChangeset(id, body, { env: boundEnv(env), signal: AbortSignal.timeout(ANSWER_WITHIN_MS) })
}

/** Checks the file, or with the check's fingerprint, turns it into drafts. */
export function importIn(env: AdminEnv | null, dataset: DatasetId, file: ImportFile): ReturnType<typeof previewImport>
export function importIn(env: AdminEnv | null, dataset: DatasetId, file: ImportFile, previewSha256: string): ReturnType<typeof commitImport>
export async function importIn(env: AdminEnv | null, dataset: DatasetId, file: ImportFile, previewSha256?: string) {
  const options = { env: boundEnv(env) }
  return previewSha256 === undefined ? previewImport(dataset, file, options) : commitImport(dataset, { ...file, previewSha256 }, options)
}

// ── The editor ─────────────────────────────────────────────────────────────

export type FieldKind = "text" | "number" | "boolean" | "choice"

export interface EditorField {
  /** The row field, or `thresholds.<grade>` for a grade boundary. */
  name: string
  label: string
  kind: FieldKind
  options?: readonly { value: string; label: string }[]
}

export const CORPUS_KINDS: readonly { value: CorpusKind; label: string }[] = [
  { value: "question_paper", label: "Question paper" },
  { value: "mark_scheme", label: "Mark scheme" },
  { value: "insert", label: "Insert" },
  { value: "source_pdf", label: "Source PDF" },
  { value: "other", label: "Other" },
]

/** Fields no editor offers: a mark scheme's marking and a file's measured facts. */
const FIXED: Partial<Record<DatasetId, readonly string[]>> = {
  mark_schemes: ["scheme", "sourceDocument"],
  corpus_files: ["sha256", "filename", "contentType", "bytes", "pages", "paper"],
}
const NUMBERS = new Set(["maxMark", "maxMarkAfterWeighting", "maximumMark", "durationMinutes", "totalMarks"])
const BOOLEANS = new Set(["verified", "active", "practical", "strong", "parseIncomplete"])
const LABEL: Record<string, string> = {
  sourceUrl: "Source link",
  source: "Source",
  examDate: "Exam date (YYYY-MM-DD)",
  startsAtLocal: "Starts at, local time",
  durationMinutes: "Length in minutes",
}

function words(name: string): string {
  const spaced = name.replace(/([a-z])([A-Z])/g, (_, a: string, b: string) => `${a} ${b.toLowerCase()}`)
  return spaced.charAt(0).toUpperCase() + spaced.slice(1)
}

function isObject(value: JsonValue | undefined): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value)
}

function kindOf(name: string, value: JsonValue): FieldKind | null {
  if (typeof value === "number" || NUMBERS.has(name)) return "number"
  if (typeof value === "boolean" || BOOLEANS.has(name)) return "boolean"
  if (typeof value === "string" || value === null) return "text"
  return null
}

function fieldsOf(dataset: DatasetId, key: JsonObject, row: JsonObject): EditorField[] {
  const fixed = new Set([...Object.keys(key), ...(FIXED[dataset] ?? [])])
  const fields: EditorField[] = []
  for (const [name, value] of Object.entries(row)) {
    if (fixed.has(name)) continue
    if (dataset === "corpus_files" && name === "kind") {
      fields.push({ name, label: "Kind", kind: "choice", options: CORPUS_KINDS })
    } else if (name === "thresholds" && isObject(value)) {
      for (const grade of Object.keys(value)) fields.push({ name: `thresholds.${grade}`, label: `Grade ${grade}`, kind: "number" })
    } else {
      const kind = kindOf(name, value)
      if (kind !== null) fields.push({ name, label: LABEL[name] ?? words(name), kind })
    }
  }
  return fields
}

export function editorFields(dataset: DatasetId, row: ReferenceRow): EditorField[] {
  return row.row === null ? [] : fieldsOf(dataset, row.key, row.row)
}

/** The row as it is now, as the server sends it beside a refusal. */
export interface RowNow {
  key: JsonObject
  keyId: string
  row: JsonObject | null
  owner: string | null
  rowSha256: string | null
}

export type Conflict =
  | { code: "row_changed"; current: RowNow | null }
  | { code: "draft_changed" | "draft_exists"; draft: unknown }
  | { code: "protected_row"; reason: string }
  | { code: "invalid"; issues: { field: string; message: string }[] }
  | { code: "other"; message: string }

export interface EditSession {
  dataset: DatasetId
  key: JsonObject
  keyId: string
  /** The environment the editor opened in; nothing is sent anywhere else. */
  env: AdminEnv
  /** Where the edit began: `anomaly_fix` when opened from an anomaly's Fix. */
  origin: SaveDraftBody["origin"]
  /** The hash the save is made against: the pending draft's own base, else the live row's when the editor opened. Never moved by a refetch. */
  base: string
  draftRevision: number | null
  /** The pending draft was made against an older row: it can only be discarded. */
  staleDraft: { id: string; revision: number } | null
  /** The row the typed values are laid over. */
  start: JsonObject
  fields: EditorField[]
  initial: Record<string, string>
  values: Record<string, string>
  /** The live row changed in staging while the editor was open. */
  liveMoved: boolean
  conflict: Conflict | null
  /** What was typed before starting again from the current row. */
  earlier: Record<string, string> | null
}

export class RowGoneError extends Error {
  constructor() {
    super("This row was removed since the page loaded.")
    this.name = "RowGoneError"
  }
}

function read(row: JsonObject, name: string): JsonValue | undefined {
  const [head, tail] = splitName(name)
  if (tail === null) return row[head]
  const inner = row[head]
  return isObject(inner) ? inner[tail] : undefined
}

function splitName(name: string): [string, string | null] {
  const at = name.indexOf(".")
  return at === -1 ? [name, null] : [name.slice(0, at), name.slice(at + 1)]
}

function shown(value: JsonValue | undefined): string {
  if (value === null || value === undefined) return ""
  if (typeof value === "boolean") return value ? "true" : "false"
  return typeof value === "object" ? JSON.stringify(value) : String(value)
}

function valuesOf(fields: readonly EditorField[], row: JsonObject): Record<string, string> {
  return Object.fromEntries(fields.map(({ name }) => [name, shown(read(row, name))]))
}

function sessionFrom(dataset: DatasetId, key: JsonObject, keyId: string, env: AdminEnv, base: string, start: JsonObject, draftRevision: number | null, origin: SaveDraftBody["origin"]): EditSession {
  const fields = fieldsOf(dataset, key, start)
  const values = valuesOf(fields, start)
  return { dataset, key, keyId, env, origin, base, draftRevision, staleDraft: null, start, fields, initial: values, values, liveMoved: false, conflict: null, earlier: null }
}

/** Opens from a fresh read of the row, starting from its pending draft if it has one. */
export function openSession(dataset: DatasetId, row: ReferenceRow, env: AdminEnv, origin: SaveDraftBody["origin"] = "admin"): EditSession {
  if (env !== "staging") throw new EnvironmentMovedError()
  if (row.row === null || row.rowSha256 === null) throw new RowGoneError()
  const { draft } = row
  const start = draft?.op === "upsert" && draft.payload !== null ? draft.payload : row.row
  // A draft is saved again against the base it was made on; the server refuses any other.
  const base = draft?.baseSha256 ?? row.rowSha256
  const session = sessionFrom(dataset, row.key, row.keyId, env, base, start, draft?.revision ?? null, origin)
  return draft?.stale ? { ...session, staleDraft: { id: draft.id, revision: draft.revision } } : session
}

export function typed(session: EditSession, name: string, value: string): EditSession {
  return { ...session, values: { ...session.values, [name]: value } }
}

export function isDirty(session: EditSession): boolean {
  return session.fields.some(({ name }) => session.values[name] !== session.initial[name])
}

function parsed(field: EditorField, raw: string): JsonValue {
  const value = raw.trim()
  if (field.kind === "boolean") return value === "true"
  if (value === "") return null
  return field.kind === "number" ? Number(value) : value
}

const isLink = (name: string) => /url$/i.test(name)

/** What is wrong with the typed values, by field, before anything is sent. */
export function fieldErrors(session: EditSession): Record<string, string> {
  const errors: Record<string, string> = {}
  for (const field of session.fields) {
    const value = (session.values[field.name] ?? "").trim()
    if (value === "") continue
    if (field.kind === "number" && !Number.isFinite(Number(value))) errors[field.name] = "Enter a number."
    else if (field.kind === "choice" && !field.options?.some((option) => option.value === value)) errors[field.name] = "Pick one of the options."
    else if (field.kind === "text" && isLink(field.name) && linkTarget(value) === null) errors[field.name] = "Enter a web address starting with https://."
  }
  return errors
}

function payloadOf(session: EditSession): JsonObject {
  const payload: JsonObject = structuredClone(session.start)
  for (const field of session.fields) {
    // An untouched field stays as stored: parsing it back could turn null into false or "5" into 5.
    if (session.values[field.name] === session.initial[field.name]) continue
    const value = parsed(field, session.values[field.name] ?? "")
    const [head, tail] = splitName(field.name)
    if (tail === null) payload[head] = value
    else payload[head] = { ...(isObject(payload[head]) ? payload[head] : {}), [tail]: value }
  }
  return payload
}

export function saveBody(session: EditSession, op: "upsert" | "delete"): SaveDraftBody {
  return {
    op,
    key: session.key,
    ...(op === "upsert" ? { payload: payloadOf(session) } : {}),
    baseSha256: session.base,
    origin: session.origin,
    ...(session.draftRevision === null ? {} : { draftRevision: session.draftRevision }),
  }
}

/**
 * A list refetch under an open editor. The typed values and the base stay as
 * they were, so a save is checked against the row the admin started from; the
 * editor only learns that the row moved.
 */
export function refreshed(session: EditSession, latest: ReferenceRow | undefined): EditSession {
  if (latest === undefined) return session
  const liveMoved = latest.rowSha256 !== session.base
  return liveMoved === session.liveMoved ? session : { ...session, liveMoved }
}

/** The save, bound to the editor's environment; null once the tab is elsewhere. */
export function saveRequest(session: EditSession, op: "upsert" | "delete"): { dataset: DatasetId; body: SaveDraftBody; options: { env: AdminEnv } } | null {
  if (activeEnv() !== session.env) return null
  return { dataset: session.dataset, body: saveBody(session, op), options: { env: session.env } }
}

function rowNow(value: unknown): RowNow | null {
  if (value === null || typeof value !== "object") return null
  const row = value as Partial<RowNow>
  if (!isObject(row.key as JsonValue)) return null
  return {
    key: row.key as JsonObject,
    keyId: typeof row.keyId === "string" ? row.keyId : "",
    row: isObject(row.row as JsonValue) ? (row.row as JsonObject) : null,
    owner: typeof row.owner === "string" ? row.owner : null,
    rowSha256: typeof row.rowSha256 === "string" ? row.rowSha256 : null,
  }
}

function issuesOf(value: unknown): { field: string; message: string }[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((issue: unknown) => {
    if (issue === null || typeof issue !== "object") return []
    const { field, message } = issue as { field?: unknown; message?: unknown }
    return typeof message === "string" ? [{ field: typeof field === "string" ? field : "", message }] : []
  })
}

export function conflictFrom(err: unknown): Conflict {
  const detail = referenceErrorDetail(err)
  switch (detail?.code) {
    case "row_changed":
      return { code: "row_changed", current: rowNow(detail.current) }
    case "draft_changed":
    case "draft_exists":
      return { code: detail.code, draft: detail.draft ?? null }
    case "protected_row":
      return { code: "protected_row", reason: typeof detail.reason === "string" ? detail.reason : "" }
    case "invalid":
      return { code: "invalid", issues: issuesOf(detail.issues) }
    case "too_large":
      return { code: "other", message: "That row is too large to save. Nothing has changed." }
    default:
      return { code: "other", message: adminMutationFailureMessage(err) }
  }
}

export interface ConflictLine {
  name: string
  label: string
  yours: string
  current: string
}

/** Each field where what was typed differs from the row as it is now. */
export function conflictLines(session: EditSession, current: RowNow): ConflictLine[] {
  const now = current.row ?? {}
  return session.fields
    .map(({ name, label }) => ({ name, label, yours: session.values[name] ?? "", current: shown(read(now, name)) }))
    .filter((line) => line.yours !== line.current)
}

/** Starts again from the row as it is now, keeping what was typed beside it. */
export function restart(session: EditSession, current: RowNow): EditSession {
  if (current.row === null || current.rowSha256 === null) throw new RowGoneError()
  const next = sessionFrom(session.dataset, current.key, current.keyId || session.keyId, session.env, current.rowSha256, current.row, session.draftRevision, session.origin)
  return { ...next, earlier: session.values }
}

// ── Publishing ─────────────────────────────────────────────────────────────

export function selectable(draft: DraftListing): boolean {
  return !draft.stale
}

export function initialSelection(drafts: readonly DraftListing[]): Set<string> {
  return new Set(drafts.filter(selectable).map(({ id }) => id))
}

export function publishRefs(drafts: readonly DraftListing[], selected: ReadonlySet<string>): { id: string; revision: number }[] {
  return drafts.filter((draft) => selected.has(draft.id) && selectable(draft)).map(({ id, revision }) => ({ id, revision }))
}

export function newRequestId(): string {
  return crypto.randomUUID()
}

/**
 * Whether the server answered. With no answer the publish may still have
 * happened, so the retry must carry the same request id, which the server
 * answers with the changeset it already made.
 */
export function outcomeOf(err: unknown): "uncertain" | "refused" | "moved" {
  if (err instanceof EnvironmentMovedError) return "moved"
  if (!(err instanceof ApiError)) return "uncertain"
  const { status } = err
  if (status === 0 || status === 408 || status === 429 || status >= 500) return "uncertain"
  return referenceErrorDetail(err)?.code === "busy_retry" ? "uncertain" : "refused"
}

export function nextRequestId(current: string, err: unknown): string {
  return outcomeOf(err) === "refused" ? newRequestId() : current
}

/** A save with no answer, then draft_exists: the first one landed. */
/** A save that got no answer, and what it sent. */
export interface LostSave {
  err: unknown
  body: SaveDraftBody
}

/** One text per value, whatever order the keys came in. */
function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`
  if (value !== null && typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical((value as Record<string, unknown>)[key])}`).join(",")}}`
  }
  return JSON.stringify(value ?? null)
}

/**
 * Whether a draft_exists after a save that got no answer is that save, landed.
 * Only when the pending draft holds exactly what was sent: another admin's
 * draft is never reported as this one's.
 */
export function savedEarlier(previous: LostSave | null, err: unknown): boolean {
  if (previous === null || outcomeOf(previous.err) !== "uncertain") return false
  const detail = referenceErrorDetail(err)
  const draft = detail?.code === "draft_exists" ? detail.draft : null
  if (draft === null || typeof draft !== "object" || Array.isArray(draft)) return false
  const { op, payload } = draft as Record<string, unknown>
  return op === previous.body.op && canonical(payload) === canonical(previous.body.payload)
}

export interface Problem {
  message: string
  retry: boolean
  issues: string[]
}

function issueLines(value: unknown): string[] {
  return issuesOf(value).map(({ field, message }) => (field ? `${field}: ${message}` : message))
}

const INVALID_UPLOAD = "This file didn't pass its checks, so it wasn't saved."
export const NO_ANSWER = "We didn't hear back, so it may or may not have happened. Trying again is safe: it won't happen twice."
export const MOVED = "You switched environment, so nothing was sent. Switch back to staging to carry on."

export function publishProblem(err: unknown): Problem & { staleIds: string[] } {
  const detail = referenceErrorDetail(err)
  const retry = outcomeOf(err) === "uncertain"
  const staleIds = detail?.code === "stale_drafts" && Array.isArray(detail.rows)
    ? detail.rows.flatMap((row: unknown) => (row !== null && typeof row === "object" && typeof (row as { draftId?: unknown }).draftId === "string" ? [(row as { draftId: string }).draftId] : []))
    : []
  const message = retry
    ? NO_ANSWER
    : err instanceof EnvironmentMovedError
      ? MOVED
      : ({
        stale_drafts: "Some rows changed in staging after these drafts were made. Discard those drafts and make them again.",
        draft_changed: "A draft changed while you were reviewing. Close the review and open it again.",
        protected_row: "A row here belongs to a teacher, so it can't be changed from the console.",
        invalid: "Nothing was published. Fix these first:",
        request_reused: "This review was already used for a different set of changes. Close it and open it again.",
        rows_changed: "Some rows changed in staging while you were reviewing. Close the review and open it again.",
        has_dependents: "Other rows depend on a row this would remove. Nothing was published.",
      } as Record<string, string>)[String(detail?.code)] ?? adminMutationFailureMessage(err)
  return { message, retry, staleIds, issues: issueLines(detail?.issues) }
}

export interface RollbackRow {
  dataset: string
  key: JsonObject
  keyId: string
  reason: string
}

export function rollbackProblem(err: unknown): Problem & { rows: RollbackRow[] } {
  const detail = referenceErrorDetail(err)
  const retry = outcomeOf(err) === "uncertain"
  const rows: RollbackRow[] = Array.isArray(detail?.rows)
    ? detail.rows.flatMap((row: unknown) => {
        const entry = row as Partial<RollbackRow> | null
        return entry !== null && typeof entry === "object" && isObject(entry.key as JsonValue)
          ? [{ dataset: String(entry.dataset ?? ""), key: entry.key as JsonObject, keyId: String(entry.keyId ?? ""), reason: String(entry.reason ?? "") }]
          : []
      })
    : []
  const message = retry
    ? NO_ANSWER
    : err instanceof EnvironmentMovedError
      ? MOVED
      : ({
        already_rolled_back: "This change was already rolled back.",
        rows_changed: "These rows changed after this release, so rolling it back would undo newer work:",
        has_dependents: "Other rows depend on rows this would remove:",
        invalid: "Rolling back would leave rows that fail their checks:",
        not_found: "This change no longer exists. Refresh the history.",
      } as Record<string, string>)[String(detail?.code)] ?? adminMutationFailureMessage(err)
  return { message, retry, rows, issues: issueLines(detail?.issues) }
}

// ── The upload plan ────────────────────────────────────────────────────────

export interface PlanItem {
  id: string
  file: File
  /** The bulk ZIP this file came out of. */
  from: string | null
  /** What the admin reads: the path inside the ZIP, or the file's name. Two folders may hold files of one name. */
  label: string
  kind: CorpusKind
  paper: PaperRef | null
  /** The admin said this file belongs to no paper. */
  noPaper: boolean
  /** Why this file is kept back and never sent, or null. */
  refusal: PlanRefusal | null
}

/** An archive (never opened inside a ZIP), a type the server takes no copy of, a ZIP with nothing in it. */
export type PlanRefusal = "archive" | "unsupported_type" | "empty_zip"

type ReadZip = (file: File) => AsyncIterable<File>
const readZip: ReadZip = (file) => readZipEntries(file, ZIP_LIMITS)

let planCount = 0

function planItem(file: File, from: string | null, refusal: PlanRefusal | null = null): PlanItem {
  const guess = parseCorpusFilename(file.name.split("/").pop() ?? file.name)
  const paper: PaperRef | null =
    guess !== null && guess.paperNumber !== null
      ? {
          board: guess.board,
          subjectCode: guess.subjectCode,
          sessionMonth: guess.sessionMonth,
          sessionYear: guess.sessionYear,
          paperNumber: guess.paperNumber,
          paperVariant: guess.paperVariant ?? 0,
        }
      : null
  planCount += 1
  const label = file instanceof ZipMember ? file.path : file.name
  return { id: `plan-${planCount}`, file, from, label, kind: guess?.kind ?? "other", paper, noPaper: false, refusal }
}

async function refusalOf(file: File): Promise<PlanRefusal | null> {
  if (await isArchive(file)) return "archive"
  return corpusContentType(file.name) === null ? "unsupported_type" : null
}

const ZIP_NAME = /\.zip$/i

/**
 * The files to upload, with what each one's name says. The server takes no ZIP,
 * so every ZIP is opened here into its files; an archive inside one is never
 * opened, only kept back with any file of a type the server takes no copy of.
 */
export async function planFiles(files: readonly File[], read: ReadZip = readZip): Promise<PlanItem[]> {
  const items: PlanItem[] = []
  for (const file of files) {
    if (!ZIP_NAME.test(file.name)) {
      items.push(planItem(file, null, await refusalOf(file)))
      continue
    }
    const before = items.length
    for await (const entry of read(file)) items.push(planItem(entry, file.name, await refusalOf(entry)))
    if (items.length === before) items.push(planItem(file, null, "empty_zip"))
  }
  return items
}

const planKey = ({ label, file }: PlanItem) => `${label}\u0000${file.size}`

/**
 * Another choice of files joins the plan waiting to be sent instead of
 * replacing it, so nothing the admin picked or settled is dropped. A file
 * already in the plan (same name and size) is not added again.
 */
export function addToPlan(current: readonly PlanItem[], added: readonly PlanItem[]): PlanItem[] {
  const seen = new Set(current.map(planKey))
  const plan = [...current]
  for (const item of added) {
    if (seen.has(planKey(item))) continue
    seen.add(planKey(item))
    plan.push(item)
  }
  return plan
}

/** The files that will be sent: everything not kept back. */
export function sendable(items: readonly PlanItem[]): PlanItem[] {
  return items.filter((item) => item.refusal === null)
}

export function notUploadedMessage(item: PlanItem): string {
  switch (item.refusal) {
    case "archive":
      return "This is an archive inside the ZIP, so it wasn't opened or uploaded. Unpack it and add its files."
    case "unsupported_type":
      return "Only PDF, PNG, JPEG, MP3 or CSV files can be uploaded, so this one wasn't."
    case "empty_zip":
      return "This ZIP has no files in it, so there was nothing to upload."
    default:
      return ""
  }
}

export function needsChoice(item: PlanItem): boolean {
  return item.refusal === null && item.paper === null && !item.noPaper
}

export function readyToUpload(items: readonly PlanItem[]): boolean {
  return sendable(items).length > 0 && !items.some(needsChoice)
}

export function withoutPaper(item: PlanItem): PlanItem {
  return { ...item, paper: null, noPaper: true }
}

export function withPaper(item: PlanItem, paper: PaperRef): PlanItem {
  return { ...item, paper, noPaper: false }
}

/** What the paper box says, as it is typed: until it reads as a paper, the file has none and waits for one. */
export function typedPaper(item: PlanItem, text: string): PlanItem {
  const paper = parsePaperCode(text)
  return paper === null ? { ...item, paper: null, noPaper: false } : withPaper(item, paper)
}

/** The panel closes by itself only when every file chosen went up; a file kept back keeps its reason on screen. */
export function closesAfterUpload(items: readonly PlanItem[], done: number, sent: number): boolean {
  return done > 0 && done === sent && sendable(items).length === items.length
}

export class UnsettledPlanError extends Error {
  constructor() {
    super("Every file needs a paper or an explicit no paper before anything is uploaded.")
    this.name = "UnsettledPlanError"
  }
}

/** A plan sent from the environment the panel opened in, and only while it still is. */
export async function uploadPlanIn<T>(env: AdminEnv | null, items: readonly PlanItem[], upload: (item: PlanItem) => Promise<T>): Promise<PromiseSettledResult<T>[]> {
  boundEnv(env)
  return uploadPlan(items, upload)
}

/** The only way a plan is sent: refused whole while any file is unsettled. */
export async function uploadPlan<T>(items: readonly PlanItem[], upload: (item: PlanItem) => Promise<T>): Promise<PromiseSettledResult<T>[]> {
  if (!readyToUpload(items)) throw new UnsettledPlanError()
  return Promise.allSettled(sendable(items).map((item) => upload(item)))
}

const PAPER_CODE = /^(\d{4})\/([1-9]\d?) ([msw]\d{2})$/

/**
 * A paper typed the way past papers name it: `9702/42 s24`. Read through the
 * file-name parser, which owns what each session letter means.
 */
export function parsePaperCode(text: string): PaperRef | null {
  const match = PAPER_CODE.exec(text.trim())
  if (match === null) return null
  const [, subjectCode, component, session] = match
  const guess = parseCorpusFilename(`${subjectCode}_${session}_qp_${component}.pdf`)
  if (guess === null || guess.paperNumber === null || guess.sessionYear === null) return null
  return {
    board: guess.board,
    subjectCode,
    sessionMonth: guess.sessionMonth,
    sessionYear: guess.sessionYear,
    paperNumber: guess.paperNumber,
    paperVariant: guess.paperVariant ?? 0,
  }
}

/** Why a file did not upload, in words. The file stays as it was; nothing half-made is kept. */
const UPLOAD_RETRYABLE: readonly unknown[] = ["busy_retry", "upload_incomplete", "not_found"]

/**
 * Whether sending the file again could go differently. A refusal the server
 * checked (a PDF with scripts, an empty ZIP, a file already there) would come
 * back the same, so it gets no retry.
 */
export function uploadRetryable(err: unknown): boolean {
  if (err instanceof CorpusUploadError) return err.code === "upload_failed"
  if (err instanceof ZipRefusedError || err instanceof UnsettledPlanError || err instanceof EnvironmentMovedError) return false
  if (!(err instanceof ApiError)) return true
  if (err.status === 0 || err.status === 429 || err.status >= 500) return true
  return UPLOAD_RETRYABLE.includes(referenceErrorDetail(err)?.code)
}

export function uploadFailureMessage(err: unknown): string {
  if (err instanceof UnsettledPlanError) return err.message
  if (err instanceof ZipRefusedError) return "We couldn't open that ZIP safely, so nothing in it was uploaded."
  if (err instanceof CorpusUploadError) {
    return {
      empty: "This file is empty.",
      too_large: "This file is over 100 MB.",
      unsupported_type: "Only PDF, PNG, JPEG, MP3 or CSV files can be uploaded. A ZIP is opened here and its files uploaded one by one.",
      bad_upload_url: "The upload couldn't start safely. Nothing was sent.",
      upload_failed: "The upload stopped part way. Try this file again.",
    }[err.code]
  }
  const detail = referenceErrorDetail(err)
  const reason = typeof detail?.reason === "string" ? detail.reason : detail?.code
  switch (reason) {
    case "pdf_embedded":
      return "This PDF has files attached inside it, so it can't be used. Save it again without attachments."
    case "pdf_active":
      return "This PDF contains scripts or actions that run when it opens, so it can't be used. Save it again as a plain PDF."
    case "pdf_too_complex":
      return "This PDF is too complex for us to check safely, so it can't be used. Print it to a new PDF and upload that."
    case "zip_not_accepted":
      return "A ZIP can't be uploaded as it is. Add it here again and its files are uploaded one by one."
    case "too_large":
      return "This file is over 100 MB."
    case "upload_incomplete":
      return "Not all of this file arrived. Try this file again."
    case "upload_exists":
      return "This file was already uploaded. Refresh the list to see it."
    case "not_found":
      return "This upload expired. Try this file again."
    case "busy_retry":
      return "The server is busy, so this file wasn't saved. Try it again in a minute."
    case "draft_exists":
      return "This file already has a change waiting for review."
    case "object_conflict":
      return "A different file is already stored under this one's fingerprint. Nothing was saved."
    case "edit_in_staging":
      return "Files can only be added in staging."
  }
  if (detail?.code === "invalid") return INVALID_UPLOAD
  return adminMutationFailureMessage(err)
}

const MAX_UPLOAD_ISSUES = 5
const MAX_ISSUE_LENGTH = 200

/**
 * The server's own reasons for an `invalid` refusal that has no copy of its
 * own, shown under the generic line. Plain text, a few short lines at most.
 */
export function uploadFailureIssues(err: unknown): string[] {
  const detail = referenceErrorDetail(err)
  if (detail?.code !== "invalid" || uploadFailureMessage(err) !== INVALID_UPLOAD) return []
  return issueLines(detail.issues)
    .slice(0, MAX_UPLOAD_ISSUES)
    .map((line) => (line.length > MAX_ISSUE_LENGTH ? `${line.slice(0, MAX_ISSUE_LENGTH - 1)}…` : line))
}

/** A file the admin stopped. Once every byte was sent, the finalize may already have run. */
export function stoppedMessage(sentAll: boolean): string {
  return sentAll
    ? "Stopped after the file was sent, so it may have been saved. Check the review before uploading it again."
    : "Stopped before it was sent, so it wasn't saved."
}

// ── Imports ────────────────────────────────────────────────────────────────

/** Why an import was refused, with the server's own issues when it gave them. */
export function importProblem(err: unknown): { message: string; issues: string[] } {
  if (err instanceof EnvironmentMovedError) return { message: MOVED, issues: [] }
  const detail = referenceErrorDetail(err)
  const issues = Array.isArray(detail?.issues)
    ? detail.issues.flatMap((issue: unknown) => {
        if (issue === null || typeof issue !== "object") return []
        const { row, field, message } = issue as { row?: unknown; field?: unknown; message?: unknown }
        if (typeof message !== "string") return []
        return [[typeof row === "number" ? `Row ${row}` : null, typeof field === "string" && field ? field : null, message].filter(Boolean).join(": ")]
      })
    : []
  switch (detail?.code) {
    case "too_large":
      return { message: "This file is too large to import in one go. Split it and import each part.", issues }
    case "preview_stale":
      return { message: "Staging changed since this file was checked. Check it again.", issues }
    case "invalid":
      return issues.length > 0
        ? { message: "Nothing was imported. Fix these first:", issues }
        : { message: "We couldn't read this file. Export the dataset to see the expected layout.", issues }
    default:
      return { message: adminMutationFailureMessage(err), issues }
  }
}

// ── Leaving while a write is on its way ────────────────────────────────────

export interface LeaveQuestion {
  question: string
  stayLabel: string
  leaveLabel: string
}

/** What the editor asks before it closes. A write already sent can't be called back, so it is never offered as a discard. */
export function leaveQuestion(sending: "save" | "discard" | null): LeaveQuestion {
  if (sending === "save") return { question: "Your save is still being sent. Leaving won't cancel it.", stayLabel: "Wait for it", leaveLabel: "Leave anyway" }
  if (sending === "discard") return { question: "The draft is still being discarded. Leaving won't cancel it.", stayLabel: "Wait for it", leaveLabel: "Leave anyway" }
  return { question: "You have changes that aren't saved. Discard them?", stayLabel: "Keep editing", leaveLabel: "Discard changes" }
}

/** The one thing said about a save that finished after the editor was left. */
export function leftSaveToast(err: unknown | null): { title: string; description: string } {
  if (err === null) return { title: "Saved as a draft", description: "Nothing is live until it's reviewed and published." }
  return { title: "We couldn't confirm your save", description: "Open the row again to see whether your draft is there." }
}

// ── A publish that got no answer ───────────────────────────────────────────

export interface PublishBody {
  requestId: string
  drafts: { id: string; revision: number }[]
  reason?: string
}

/*
 * Held in the environment's own query client, which a sign-out replaces, so
 * closing the review never drops the request id that makes a retry safe, and
 * the next account never inherits it. No query function: nothing refetches it.
 */
const UNANSWERED_KEY = ["admin", "reference", "unansweredPublish"] as const

export function unansweredPublish(client: QueryClient): PublishBody | null {
  return client.getQueryData<PublishBody>(UNANSWERED_KEY) ?? null
}

/** After an attempt: kept while the answer never came, forgotten once the server answered. */
export function settlePublish(client: QueryClient, body: PublishBody, err: unknown | null): void {
  if (err !== null && outcomeOf(err) === "uncertain") {
    client.setQueryDefaults(UNANSWERED_KEY, { gcTime: Infinity, staleTime: Infinity })
    client.setQueryData(UNANSWERED_KEY, body)
  } else {
    client.removeQueries({ queryKey: UNANSWERED_KEY, exact: true })
  }
}

/** The publish controls: always while an attempt is unanswered, so it can be sent again; otherwise once drafts are there. */
export function showsPublishControls({ loaded, drafts, uncertain }: { loaded: boolean; drafts: number; uncertain: boolean }): boolean {
  return uncertain || (loaded && drafts > 0)
}

/* Marking an anomaly expected: staging only, in the environment the click began in, with a reason the server accepts. */

function anomalyEnv(env: AdminEnv | null): AdminEnv {
  if (env !== "staging") throw new EnvironmentMovedError()
  return boundEnv(env)
}

export async function markExpected(env: AdminEnv | null, finding: Finding, reason: string): Promise<AnomalyAck> {
  const where = anomalyEnv(env)
  const problem = reasonProblem(reason)
  if (problem !== null) throw new Error(problem)
  return ackFinding(ackBody(finding, reason), { env: where })
}

export async function undoExpected(env: AdminEnv | null, ackId: string): Promise<void> {
  return unackFinding(ackId, { env: anomalyEnv(env) })
}

/** After a refused mark: whether the list must be read again, and what to say. */
export function ackFailure(err: unknown): { refetch: boolean; message: string } {
  if (referenceErrorCode(err) === "finding_changed") return { refetch: true, message: "This finding changed since the scan. Check it again; your reason is kept." }
  if (err instanceof EnvironmentMovedError || referenceErrorCode(err) === "edit_in_staging") return { refetch: false, message: "Switch to staging to mark findings expected." }
  return { refetch: false, message: adminMutationFailureMessage(err) }
}
