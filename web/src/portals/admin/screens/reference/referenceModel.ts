import type { AdminEnv } from "@/lib/adminEnv"
import {
  COVERAGE_STATES,
  DATASETS,
  type ChangeRow,
  type Changeset,
  type Coverage,
  type CoverageCell,
  type CoverageState,
  type DatasetId,
  type JsonObject,
  type JsonValue,
  type ReferenceRow,
  type ReferenceSummary,
  type RowQuery,
  type RowSource,
  type RowStatus,
  type SummaryId,
} from "@/lib/adminReference"

/*
 * The reference data screen's rules, with no React in them: what the URL may
 * say, what a saved view may hold, and how each dataset's rows read.
 */

export const PAGE_SIZE = 50
export const PANEL_ID = "reference-panel"
export const tabId = (id: SummaryId) => `reference-tab-${id}`
export const VIEWS = ["rows", "coverage", "history", "anomalies"] as const
export type ReferenceView = (typeof VIEWS)[number]

export interface ReferenceFilters {
  subject: string | null
  session: string | null
  status: RowStatus | null
  source: RowSource | null
}

export interface ReferenceState extends ReferenceFilters {
  dataset: SummaryId
  view: ReferenceView
  q: string
  sort: string | null
  dir: "asc" | "desc"
  page: number
}

export const referenceKeys = {
  summary: ["admin", "reference", "summary"] as const,
  rows: (dataset: DatasetId, query: RowQuery) => ["admin", "reference", "rows", dataset, query] as const,
  coverage: (dataset: DatasetId) => ["admin", "reference", "coverage", dataset] as const,
  changesets: (page: number) => ["admin", "reference", "changesets", page] as const,
  changeset: (id: string, page: number) => ["admin", "reference", "changeset", id, page] as const,
}

export const DATASET_LABEL: Record<DatasetId, string> = {
  grade_boundaries: "Grade boundaries",
  mark_schemes: "Mark schemes",
  exam_dates: "Exam dates",
  catalogue: "Catalogue",
  corpus_files: "Source files",
}

export const STATUS_LABEL: Record<RowStatus, string> = { live: "Live", draft: "Draft", locked: "Locked" }
export const SOURCE_LABEL: Record<RowSource, string> = { admin: "Console", import: "Imported" }

export interface SortField {
  field: string
  label: string
}

/** Every field is one the row carries; the server sorts. */
export const SORT_FIELDS: Record<DatasetId, readonly SortField[]> = {
  grade_boundaries: [
    { field: "subjectCode", label: "Subject" },
    { field: "sessionYear", label: "Year" },
    { field: "maxMark", label: "Max mark" },
  ],
  mark_schemes: [
    { field: "subjectCode", label: "Subject" },
    { field: "sessionYear", label: "Year" },
    { field: "maximumMark", label: "Max mark" },
  ],
  exam_dates: [
    { field: "subjectCode", label: "Subject" },
    { field: "examDate", label: "Date" },
    { field: "durationMinutes", label: "Length" },
  ],
  catalogue: [
    { field: "code", label: "Code" },
    { field: "name", label: "Name" },
    { field: "kind", label: "Kind" },
  ],
  corpus_files: [
    { field: "filename", label: "File name" },
    { field: "kind", label: "Kind" },
    { field: "bytes", label: "Size" },
  ],
}

// ── The URL ────────────────────────────────────────────────────────────────

const SUBJECT = /^[A-Za-z0-9]{1,16}$/
/** A coverage session: m, s or w (Feb/Mar, May/June, Oct/Nov) and two year digits. */
const SESSION = /^[msw]\d{2}$/
const PAGE = /^[1-9]\d{0,5}$/
const MAX_Q = 100
const STATUSES: readonly string[] = ["live", "draft", "locked"]
const SOURCES: readonly string[] = ["admin", "import"]

export function isDataset(value: string | null): value is DatasetId {
  return (DATASETS as readonly (string | null)[]).includes(value)
}

/** The catalogue has no sessions, so the server has no coverage, subject list or session list for it. */
export function hasCoverage(dataset: SummaryId): dataset is Exclude<DatasetId, "catalogue"> {
  return isDataset(dataset) && dataset !== "catalogue"
}

/** The server refuses a mark scheme spreadsheet. */
export const EXPORT_FORMATS: Record<DatasetId, readonly ("csv" | "json")[]> = {
  grade_boundaries: ["csv", "json"],
  mark_schemes: ["json"],
  exam_dates: ["csv", "json"],
  catalogue: ["csv", "json"],
  corpus_files: ["csv", "json"],
}

/** The server floors to one decimal; this never rounds up past it. */
export function coverageText(pct: number): string {
  const floored = Math.floor(Math.max(0, Math.min(100, pct)) * 10) / 10
  return `${floored.toLocaleString("en-GB", { maximumFractionDigits: 1 })}%`
}

/** What a dataset without coverage cannot show: the coverage view and the filters it lists. */
function fitDataset(state: ReferenceState): ReferenceState {
  if (state.dataset !== "catalogue") return state
  return { ...state, view: state.view === "coverage" ? "rows" : state.view, subject: null, session: null }
}

function cleanFilters(read: (name: keyof ReferenceFilters) => unknown): ReferenceFilters {
  const subject = read("subject")
  const session = read("session")
  const status = read("status")
  const source = read("source")
  return {
    subject: typeof subject === "string" && SUBJECT.test(subject) ? subject : null,
    session: typeof session === "string" && SESSION.test(session) ? session : null,
    status: typeof status === "string" && STATUSES.includes(status) ? (status as RowStatus) : null,
    source: typeof source === "string" && SOURCES.includes(source) ? (source as RowSource) : null,
  }
}

/** Anything the URL holds that the screen does not know falls back to its default. */
/** A link that asks for the review (`?review=1`): the address without the flag, or null when nothing should open. */
export function reviewOnArrival(params: URLSearchParams, writable: boolean): URLSearchParams | null {
  if (!writable || params.get("review") !== "1") return null
  const next = new URLSearchParams(params)
  next.delete("review")
  return next
}

export function parseReferenceState(params: URLSearchParams): ReferenceState {
  const asked = params.get("dataset")
  const dataset: SummaryId = isDataset(asked) || asked === "question_papers" ? asked : "grade_boundaries"
  const view = VIEWS.find((value) => value === params.get("view")) ?? "rows"
  const wanted = params.get("sort")
  const sort = isDataset(dataset) ? (SORT_FIELDS[dataset].find(({ field }) => field === wanted)?.field ?? null) : null
  const page = params.get("page") ?? ""
  return fitDataset({
    dataset,
    view,
    ...cleanFilters((name) => params.get(name)),
    q: (params.get("q") ?? "").trim().slice(0, MAX_Q),
    sort,
    dir: sort !== null && params.get("dir") === "desc" ? "desc" : "asc",
    page: PAGE.test(page) ? Number(page) : 1,
  })
}

/** The inverse, leaving defaults out so a plain screen has a plain address. */
export function referenceParams(state: ReferenceState): URLSearchParams {
  const params = new URLSearchParams()
  if (state.dataset !== "grade_boundaries") params.set("dataset", state.dataset)
  if (state.view !== "rows") params.set("view", state.view)
  for (const name of ["subject", "session", "status", "source"] as const) {
    const value = state[name]
    if (value !== null) params.set(name, value)
  }
  if (state.q !== "") params.set("q", state.q)
  if (state.sort !== null) {
    params.set("sort", state.sort)
    if (state.dir === "desc") params.set("dir", "desc")
  }
  if (state.page > 1) params.set("page", String(state.page))
  return params
}

export function rowQuery(state: ReferenceState): RowQuery {
  const query: RowQuery = { page: state.page, pageSize: PAGE_SIZE }
  if (state.subject !== null) query.subject = state.subject
  if (state.session !== null) query.session = state.session
  if (state.status !== null) query.status = state.status
  if (state.source !== null) query.source = state.source
  if (state.q !== "") query.q = state.q
  if (state.sort !== null) {
    query.sort = state.sort
    query.dir = state.dir
  }
  return query
}

/** Another dataset keeps the paper being looked at and drops what may not exist there. */
export function datasetState(state: ReferenceState, dataset: SummaryId): ReferenceState {
  return fitDataset({ ...state, dataset, status: null, source: null, q: "", sort: null, dir: "asc", page: 1 })
}

// ── Saved views: the four filters, never a search, a page or a row ─────────

export const SAVED_VIEWS_KEY = "lemely.admin.referenceViews"
const MAX_VIEWS = 12

export function savedFilters({ subject, session, status, source }: ReferenceFilters): ReferenceFilters {
  return { subject, session, status, source }
}

export function hasFilters(filters: ReferenceFilters): boolean {
  return Object.values(savedFilters(filters)).some((value) => value !== null)
}

export function filterLabel(filters: ReferenceFilters): string {
  const parts = [
    filters.subject,
    filters.session,
    filters.status && STATUS_LABEL[filters.status],
    filters.source && SOURCE_LABEL[filters.source],
  ].filter(Boolean)
  return parts.length === 0 ? "All rows" : parts.join(" · ")
}

function sameFilters(a: ReferenceFilters, b: ReferenceFilters): boolean {
  return a.subject === b.subject && a.session === b.session && a.status === b.status && a.source === b.source
}

export function matchingView(views: readonly ReferenceFilters[], filters: ReferenceFilters): ReferenceFilters | null {
  return views.find((view) => sameFilters(view, filters)) ?? null
}

export function withSavedView(views: readonly ReferenceFilters[], filters: ReferenceFilters): ReferenceFilters[] {
  const view = savedFilters(filters)
  if (!hasFilters(view)) return [...views]
  return [view, ...withoutSavedView(views, view)].slice(0, MAX_VIEWS)
}

export function withoutSavedView(views: readonly ReferenceFilters[], filters: ReferenceFilters): ReferenceFilters[] {
  return views.filter((view) => !sameFilters(view, filters))
}

export function parseSavedViews(text: string | null): ReferenceFilters[] {
  let value: unknown
  try {
    value = JSON.parse(text ?? "[]")
  } catch {
    return []
  }
  if (!Array.isArray(value)) return []
  let views: ReferenceFilters[] = []
  for (const entry of value.slice(0, MAX_VIEWS).reverse()) {
    if (entry === null || typeof entry !== "object") continue
    const fields = entry as Record<string, unknown>
    views = withSavedView(views, cleanFilters((name) => fields[name]))
  }
  return views
}

// ── Rows ───────────────────────────────────────────────────────────────────

export interface Column {
  id: string
  label: string
  numeric?: boolean
  /** The grade letter a boundary column is for. */
  grade?: string
  sort?: string
}

export interface RowCells {
  title: string
  sub: string
  values: Record<string, string>
  source: { label: string; href: string | null }
}

function text(value: JsonValue | undefined): string {
  return typeof value === "string" || typeof value === "number" ? String(value) : ""
}

const SESSION_LETTER: Record<string, string> = { feb_mar: "m", may_june: "s", oct_nov: "w", specimen: "Specimen" }

/** The exam session in the code the past papers use: `s24`. */
function sessionCode(row: JsonObject): string {
  const month = text(row.sessionMonth)
  if (month === "") return ""
  const letter = SESSION_LETTER[month] ?? month
  const year = text(row.sessionYear)
  if (month === "specimen") return year === "" ? letter : `${letter} ${year}`
  return year === "" ? `${letter} · No year` : `${letter}${year.slice(-2)}`
}

function paperCode(row: JsonObject): string {
  const number = text(row.paperNumber)
  const variant = text(row.paperVariant)
  // A timetable's variant is already the whole component ("22").
  const component = typeof row.paperVariant === "string" ? variant : `${number}${variant === "0" ? "" : variant}`
  return [text(row.subjectCode), component].filter(Boolean).join("/")
}

function thresholds(row: JsonObject): JsonObject {
  const value = row.thresholds
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value : {}
}

/**
 * What a row shows: the live row, else the draft of a row not live yet, else
 * only its key, for a row removed between the server's two reads.
 */
export function shownRow({ row, draft, key }: ReferenceRow): JsonObject {
  return row ?? draft?.payload ?? key
}

/** A row removed between the server's two reads: there is nothing to edit from. */
export function rowGone({ row, rowSha256, draft }: ReferenceRow): boolean {
  return (row === null || rowSha256 === null) && draft === null
}

/** Only staging, named staging by its own server, which says it may write. */
export function canWrite(env: AdminEnv | null, summary: ReferenceSummary | undefined): boolean {
  return env === "staging" && summary?.environment === "staging" && summary.writable === true
}

/** A live row nobody else owns. A draft of a row not live yet is edited from the review. */
export function canEdit(dataset: SummaryId, row: ReferenceRow): boolean {
  return isDataset(dataset) && row.lockedReason === null && row.row !== null && row.rowSha256 !== null
}

/** The grades these rows carry, best first. `A*` outranks `A`; the rest is the alphabet. */
export function gradeLetters(rows: readonly ReferenceRow[]): string[] {
  const letters = new Set(rows.flatMap((entry) => Object.keys(thresholds(shownRow(entry)))))
  const rank = (grade: string) => (grade.endsWith("*") ? grade[0] : `${grade}~`)
  return [...letters].sort((a, b) => (rank(a) < rank(b) ? -1 : 1))
}

const MAX_MARK_FIELD = { grade_boundaries: "maxMark", mark_schemes: "maximumMark" } as const

export function columnsFor(dataset: DatasetId, rows: readonly ReferenceRow[]): Column[] {
  switch (dataset) {
    case "grade_boundaries":
      return [
        { id: MAX_MARK_FIELD[dataset], label: "Max", numeric: true, sort: MAX_MARK_FIELD[dataset] },
        ...gradeLetters(rows).map((grade) => ({ id: `grade:${grade}`, label: grade, numeric: true, grade })),
      ]
    case "mark_schemes":
      return [{ id: MAX_MARK_FIELD[dataset], label: "Max", numeric: true, sort: MAX_MARK_FIELD[dataset] }]
    case "exam_dates":
      return [
        { id: "examDate", label: "Date", numeric: true, sort: "examDate" },
        { id: "startsAtLocal", label: "Starts", numeric: true },
        { id: "durationMinutes", label: "Length", numeric: true, sort: "durationMinutes" },
        { id: "zone", label: "Zone", numeric: true },
      ]
    case "catalogue":
      return [
        { id: "kind", label: "Kind", sort: "kind" },
        { id: "detail", label: "Details" },
      ]
    case "corpus_files":
      return [
        { id: "kind", label: "Kind", sort: "kind" },
        { id: "bytes", label: "Size", numeric: true, sort: "bytes" },
        { id: "pages", label: "Pages", numeric: true },
      ]
  }
}

/** The field the first column sorts by. */
export const TITLE_COLUMN: Record<DatasetId, { label: string; sort: string }> = {
  grade_boundaries: { label: "Component", sort: "subjectCode" },
  mark_schemes: { label: "Paper", sort: "subjectCode" },
  exam_dates: { label: "Paper", sort: "subjectCode" },
  catalogue: { label: "Entry", sort: "code" },
  corpus_files: { label: "File", sort: "filename" },
}

const DASH = "–"

function unit(value: JsonValue | undefined, name: string): string {
  return typeof value === "number" ? `${value} ${name}` : ""
}

function longDate(value: JsonValue | undefined): string {
  const iso = text(value)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso
  const date = new Date(`${iso}T00:00:00Z`)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })
}

function fileSize(value: JsonValue | undefined): string {
  if (typeof value !== "number") return ""
  if (value < 1024) return `${value} B`
  const kilobytes = value / 1024
  return kilobytes < 1024 ? `${Math.round(kilobytes)} KB` : `${(kilobytes / 1024).toFixed(1)} MB`
}

const KIND_LABEL: Record<string, string> = {
  subject: "Subject",
  paper: "Paper",
  topic: "Topic",
  question_paper: "Question paper",
  mark_scheme: "Mark scheme",
  insert: "Insert",
  source_pdf: "Source PDF",
  other: "Other",
}

/** A plain web address, or null: a row's text is data, so it never becomes another kind of link. */
export function linkTarget(value: JsonValue | undefined): string | null {
  if (typeof value !== "string") return null
  try {
    const url = new URL(value)
    const web = url.protocol === "https:" || url.protocol === "http:"
    return web && url.username === "" && url.password === "" ? value : null
  } catch {
    return null
  }
}

function sourceOf(value: JsonValue | undefined): RowCells["source"] {
  const href = linkTarget(value)
  if (href === null) return { label: text(value) || "None", href: null }
  const url = new URL(href)
  return { label: url.pathname.split("/").filter(Boolean).pop() ?? url.hostname, href }
}

function join(...parts: string[]): string {
  return parts.filter(Boolean).join(" · ")
}

/** One row as the table shows it. `names` maps a subject code to its name. */
export function rowCells(dataset: DatasetId, entry: ReferenceRow, names: Record<string, string>): RowCells {
  const row = shownRow(entry)
  const subject = names[text(row.subjectCode)] ?? ""
  const named = (values: Record<string, string>): Record<string, string> =>
    Object.fromEntries(Object.entries(values).map(([id, value]) => [id, value || DASH]))
  switch (dataset) {
    case "grade_boundaries": {
      const option = row.kind === "option"
      const components = Array.isArray(row.componentNumbers) ? row.componentNumbers.map(text).filter(Boolean) : []
      const grades = Object.entries(thresholds(row)).map(([grade, mark]) => [`grade:${grade}`, text(mark)])
      return {
        title: (option ? join(`${text(row.subjectCode)} option ${text(row.optionCode)}`) : paperCode(row)) || DASH,
        sub: join(sessionCode(row), option && components.length > 0 ? `Components ${components.join(", ")}` : subject),
        values: named({ maxMark: text(option ? row.maxMarkAfterWeighting : row.maxMark), ...Object.fromEntries(grades) }),
        source: sourceOf(row.sourceUrl),
      }
    }
    case "mark_schemes":
      return {
        title: paperCode(row) || DASH,
        sub: join(sessionCode(row), subject),
        values: named({ maximumMark: text(row.maximumMark) }),
        source: sourceOf(row.sourceDocument),
      }
    case "exam_dates":
      return {
        title: paperCode(row) || DASH,
        sub: join(sessionCode(row), subject),
        values: named({
          examDate: longDate(row.examDate),
          startsAtLocal: text(row.startsAtLocal).slice(0, 5),
          durationMinutes: unit(row.durationMinutes, "min"),
          zone: text(row.zone),
        }),
        source: sourceOf(row.source),
      }
    case "catalogue": {
      const code = text(row.code)
      const details =
        row.kind === "subject"
          ? join(row.active === false ? "Inactive" : "Active", text(row.syllabusVersion))
          : row.kind === "paper"
            ? join(text(row.tier), unit(row.durationMinutes, "min"), unit(row.totalMarks, "marks"), row.practical === true ? "practical" : "")
            : join(text(row.parentCode) && `under ${text(row.parentCode)}`, row.strong === true ? "strong match" : "")
      return {
        title: (row.kind === "paper" ? `${text(row.subjectCode)} paper ${text(row.paperNumber)}` : [text(row.subjectCode), code].filter(Boolean).join(" ")) || DASH,
        sub: text(row.name),
        values: named({ kind: KIND_LABEL[text(row.kind)] ?? "", detail: row.kind === undefined ? "" : details }),
        source: sourceOf(row.sourceUrl),
      }
    }
    case "corpus_files": {
      const paper = row.paper !== null && typeof row.paper === "object" && !Array.isArray(row.paper) ? row.paper : {}
      return {
        title: text(row.filename) || DASH,
        sub: join(paperCode(paper), sessionCode(paper)) || "No paper",
        values: named({ kind: KIND_LABEL[text(row.kind)] ?? "", bytes: fileSize(row.bytes), pages: text(row.pages) }),
        source: sourceOf(row.sourceUrl),
      }
    }
  }
}

const LOCKED_NOTE: Record<string, string> = {
  teacher: "Added by a teacher",
  no_unique_key: "Missing the zone or year that identifies it",
}

export interface RowStatusView {
  label: string
  tone: "ok" | "warn" | "info" | "neutral"
  note: string | null
}

export const GONE_NOTE = "Removed since this page loaded"

export function rowStatus(entry: ReferenceRow): RowStatusView {
  const { draft, lockedReason } = entry
  if (rowGone(entry)) return { label: "Gone", tone: "neutral", note: GONE_NOTE }
  if (lockedReason !== null) return { label: "Locked", tone: "neutral", note: LOCKED_NOTE[lockedReason] ?? null }
  if (draft !== null) {
    if (entry.row === null) return { label: "New row drafted", tone: "info", note: null }
    return { label: draft.op === "delete" ? "Removal drafted" : "Change drafted", tone: "info", note: null }
  }
  const row = shownRow(entry)
  if (row.kind === "option" && row.parseIncomplete === true) return { label: "Incomplete", tone: "warn", note: null }
  if (row.verified === true) return { label: "Verified", tone: "ok", note: null }
  if (row.verified === false) return { label: "Unverified", tone: "warn", note: null }
  return { label: "Live", tone: "neutral", note: null }
}

export function pageRange(page: number, total: number): { from: number; to: number; last: number } {
  const last = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const from = (page - 1) * PAGE_SIZE + 1
  if (from > total) return { from: 0, to: 0, last }
  return { from, to: Math.min(total, page * PAGE_SIZE), last }
}

// ── Coverage ───────────────────────────────────────────────────────────────

export const COVERAGE_LABEL: Record<CoverageState, string> = {
  loaded: "Loaded",
  ready: "Ready",
  missing: "Missing",
  not_expected: "Not due yet",
  not_offered: "Not offered",
}

export function cellText(cell: CoverageCell): string {
  return cell.state === "not_expected" || cell.state === "not_offered" ? DASH : `${cell.have}/${cell.expected}`
}

export function countStates(subjects: Coverage["subjects"]): Record<CoverageState, number> {
  const counts = Object.fromEntries(COVERAGE_STATES.map((state) => [state, 0])) as Record<CoverageState, number>
  for (const { cells } of subjects) for (const { state } of cells) counts[state] += 1
  return counts
}

// ── History ────────────────────────────────────────────────────────────────

export interface FieldChange {
  field: string
  before: string | null
  after: string | null
}

const MAX_VALUE = 160

/** How far before the first difference a cut value starts, so the change has some context. */
const LEAD = 40

function fullText(value: JsonValue | undefined): string | null {
  if (value === undefined) return null
  if (value === null || value === "") return "Empty"
  if (typeof value === "boolean") return value ? "Yes" : "No"
  return typeof value === "object" ? JSON.stringify(value) : String(value)
}

/** A long value cut to the stretch from just before `from`, marked where it was cut. */
function cut(full: string | null, from: number): string | null {
  if (full === null || full.length <= MAX_VALUE) return full
  const start = Math.min(Math.max(0, from - LEAD), full.length - (MAX_VALUE - 1))
  const head = start > 0 ? "…" : ""
  const room = MAX_VALUE - head.length
  return start + room >= full.length ? `${head}${full.slice(start)}` : `${head}${full.slice(start, start + room - 1)}…`
}

/** Both sides of a change, each cut around where they first differ, so a cut never hides the change. */
function shownPair(before: JsonValue | undefined, after: JsonValue | undefined): [string | null, string | null] {
  const old = fullText(before)
  const now = fullText(after)
  let from = 0
  if (old !== null && now !== null) while (from < old.length && from < now.length && old[from] === now[from]) from += 1
  return [cut(old, from), cut(now, from)]
}

const words = (field: string) => field.replace(/([a-z])([A-Z])/g, (_, a: string, b: string) => `${a} ${b.toLowerCase()}`)

/** Nested objects one level down (`thresholds A`), so a changed grade reads as one line. */
function flat(row: JsonObject | undefined): Map<string, JsonValue> {
  const fields = new Map<string, JsonValue>()
  for (const [name, value] of Object.entries(row ?? {})) {
    if (value !== null && typeof value === "object" && !Array.isArray(value)) {
      for (const [inner, leaf] of Object.entries(value)) fields.set(`${words(name)} ${words(inner)}`, leaf)
    } else {
      fields.set(words(name), value)
    }
  }
  return fields
}

export function changedFields({ before, after }: ChangeRow): FieldChange[] {
  const old = flat(before?.row)
  const now = flat(after?.row)
  return [...new Set([...old.keys(), ...now.keys()])]
    .filter((field) => JSON.stringify(old.get(field)) !== JSON.stringify(now.get(field)))
    .map((field) => {
      const [before, after] = shownPair(old.get(field), now.get(field))
      return { field, before, after }
    })
}

/** A row by its key alone, which a removed row still has. */
export function keyLabel(key: JsonObject): string {
  if (typeof key.sha256 === "string") return `File ${key.sha256.slice(0, 12)}`
  const option = text(key.optionCode)
  const paper = option === "" ? paperCode(key) : `${text(key.subjectCode)} option ${option}`
  const code = text(key.code)
  const name = code === "" ? paper : [text(key.subjectCode), code].filter(Boolean).join(" ")
  const zone = text(key.zone)
  return join(name, sessionCode(key), zone && `zone ${zone}`) || "Row"
}

/** Production's history also holds releases from staging (phase 3). */
export function changesetTitle({ kind }: { kind: Changeset["kind"] | "release" }): string {
  if (kind === "rollback") return "Rolled back"
  return kind === "release" ? "Released" : "Published"
}

export function changesetWhen({ createdAt }: Pick<Changeset, "createdAt">): string {
  const date = new Date(createdAt)
  if (Number.isNaN(date.getTime())) return "Date unknown"
  return date.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" })
}
