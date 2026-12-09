import type { BinnyMood, BinnyMotion } from "@/components/redesign"
import type { ClassResult, MarkingProgress, PaperLink, RecentUpload, TileQuestion, UploadResults } from "@/lib/markingTypes"
import { ApiError } from "@/lib/api"
import { formatMegabytes } from "@/lib/uploadProgress"
import { BATCH_COPY, LINK_COPY, RELEASE_COPY } from "./linkCopy"

/* Every decision the marking screens make lives here, so the screens stay thin.
 * L12 depends on `BoardTileState`, `BoardTile`, `tileStateFor`, `groupTiles`,
 * `RecentRow` and `recentRowFromUpload` by these exact names. */

export type BoardTileState = "waiting" | "now" | "done" | "blank" | "missing" | "stopped"

export interface BoardTile {
  key: string
  label: string
  state: BoardTileState
  note: string | null
}

export const TILE_NOTE: Record<BoardTileState, string | null> = {
  waiting: null,
  done: null,
  now: "Marking",
  blank: "Blank",
  missing: "Page missing",
  stopped: "Stopped",
}

/** One question's tile state. Blank comes only from the optional `blank` flag (L12). */
export function tileStateFor(q: TileQuestion, ctx: { isCurrent: boolean }): BoardTileState {
  if (q.state === "missing") return "missing"
  if (q.state === "stopped") return "stopped"
  if (q.state === "done") return q.blank === true ? "blank" : "done"
  return ctx.isCurrent ? "now" : "waiting"
}

/** "4", "4a", "4(a)(ii)", "4.1" → "4". An id with no leading number keeps its own tile. */
export function tileGroupKey(id: string): string {
  const match = /^(\d+)/.exec(id.trim())
  return match ? match[1] : id.trim()
}

function combine(states: BoardTileState[]): BoardTileState {
  if (states.includes("missing")) return "missing"
  if (states.includes("stopped")) return "stopped"
  if (states.every((s) => s === "blank")) return "blank"
  if (states.every((s) => s === "done" || s === "blank")) return "done"
  return "waiting"
}

/** Tiles in mark-scheme order, one per question number. While running, the first
 * unfinished tile is "now" (the server marks in order). */
export function groupTiles(questions: readonly TileQuestion[], opts: { running: boolean }): BoardTile[] {
  const groups = new Map<string, BoardTileState[]>()
  for (const question of questions) {
    const key = tileGroupKey(question.id)
    const list = groups.get(key) ?? []
    list.push(tileStateFor(question, { isCurrent: false }))
    groups.set(key, list)
  }
  const tiles: BoardTile[] = [...groups].map(([key, states]) => {
    const state = combine(states)
    return { key, label: /^\d/.test(key) ? `Q${key}` : key, state, note: TILE_NOTE[state] }
  })
  if (opts.running) {
    const index = tiles.findIndex((t) => t.state === "waiting")
    if (index !== -1) tiles[index] = { ...tiles[index], state: "now", note: TILE_NOTE.now }
  }
  return tiles
}

export function etaLabel(seconds: number | null): string | null {
  if (seconds === null) return null
  if (seconds < 60) return "under a minute left"
  return `about ${Math.ceil(seconds / 60)} min left`
}

export function joinList(items: readonly string[]): string {
  if (items.length <= 1) return items.join("")
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`
}

export function missingAlert(progress: MarkingProgress, tiles: readonly BoardTile[]): string | null {
  const missing = tiles.filter((t) => t.state === "missing").map((t) => t.label)
  if (missing.length === 0) return null
  const pages = progress.missingPages
  const lead =
    pages.length === 1
      ? `Page ${pages[0]} is missing`
      : pages.length > 1
        ? `Pages ${joinList(pages.map(String))} are missing`
        : "A page is missing"
  return `${lead}, so ${joinList(missing)} can’t be marked.`
}

export type LocalSend =
  | { phase: "sending"; loaded: number; total: number | undefined; pages: number | null }
  | { phase: "saved_offline"; savedAt: number; pages: number | null; title: string }
  | { phase: "send_failed"; message: string }

export type MarkingView =
  | { kind: "loading" }
  | { kind: "sending"; big: string; unit: string; detail: string; fraction: number | null }
  | { kind: "saved_offline"; savedAt: number; pages: number | null; title: string }
  | { kind: "next_in_line" }
  | { kind: "reading" }
  | { kind: "came_back" }
  | { kind: "marking"; done: number; total: number; eta: string | null; tiles: BoardTile[]; alert: string | null }
  | { kind: "stopped"; sent: boolean; tiles: BoardTile[]; message: string | null }
  | { kind: "no_scheme" }
  /** A practical test or a retired subject: refused before any charge, in the server's own words. */
  | { kind: "refused"; message: string | null }
  | { kind: "complete" }
  | { kind: "status_error" }

export interface MarkingViewInput {
  local: LocalSend | null
  progress: MarkingProgress | undefined
  progressError: boolean
  /** The screen opened on a run it did not start (recovery). */
  cameBack: boolean
}

function sendingView(loaded: number, total: number | undefined, pages: number | null): MarkingView {
  const mb = (bytes: number) => (bytes / 1_000_000).toFixed(1)
  const what = pages ? `sending ${pages} ${pages === 1 ? "page" : "pages"}` : "sending"
  if (total !== undefined && total > 0) {
    return {
      kind: "sending",
      big: String(Math.round((loaded / total) * 100)),
      unit: "%",
      detail: `${what} · ${mb(loaded)} of ${formatMegabytes(total)}`,
      fraction: loaded / total,
    }
  }
  return { kind: "sending", big: mb(loaded), unit: "MB", detail: what, fraction: null }
}

export function selectMarkingView(input: MarkingViewInput): MarkingView {
  const { local, progress } = input
  if (local?.phase === "sending") return sendingView(local.loaded, local.total, local.pages)
  if (local?.phase === "saved_offline") return { kind: "saved_offline", savedAt: local.savedAt, pages: local.pages, title: local.title }
  if (local?.phase === "send_failed") return { kind: "stopped", sent: false, tiles: [], message: local.message }
  if (!progress) return input.progressError ? { kind: "status_error" } : { kind: "loading" }
  if (progress.status === "complete") return { kind: "complete" }
  if (progress.stage === "no_scheme") return { kind: "no_scheme" }
  if (progress.stage === "refused") return { kind: "refused", message: progress.error }
  if (progress.status === "failed" || progress.lost) {
    return { kind: "stopped", sent: true, tiles: groupTiles(progress.questions, { running: false }), message: progress.error }
  }
  // The follow gave up on a run that was not over: what is on screen is stale, so offer Try again.
  if (input.progressError) return { kind: "status_error" }
  if (progress.stage === "queued") return { kind: "next_in_line" }
  if (progress.questions.length === 0) return input.cameBack ? { kind: "came_back" } : { kind: "reading" }
  const tiles = groupTiles(progress.questions, { running: progress.status === "processing" && progress.stage === "mark" })
  return {
    kind: "marking",
    done: tiles.filter((t) => t.state === "done" || t.state === "blank").length,
    total: tiles.length,
    eta: etaLabel(progress.etaSeconds),
    tiles,
    alert: missingAlert(progress, tiles),
  }
}

export function binnyFor(view: MarkingView, role: "student" | "teacher"): { mood: BinnyMood; motion: BinnyMotion } | null {
  if (role === "teacher") return null
  switch (view.kind) {
    case "sending":
      return { mood: "open", motion: "idle" }
    case "marking":
    case "reading":
    case "came_back":
      return { mood: "thinking", motion: "idle" }
    case "next_in_line":
      return { mood: "happy", motion: "idle" }
    default:
      return null
  }
}

/**
 * Where a student's finished, followed run opens. The result is addressed by its attempt: the
 * upload id the board holds is not a position in the student's history, so it opens nothing.
 * Without an attempt (the student deleted it) there is no result to open, so go home.
 */
export function finishedRunPath(progress: MarkingProgress | undefined): string {
  return progress?.attemptId ? `/student/result/${encodeURIComponent(progress.attemptId)}` : "/student"
}

export const SAFE_TO_LEAVE = "Safe to leave. We’ll let you know when it’s ready."

export function footerFor(view: MarkingView): string | null {
  if (view.kind === "sending") return "Keep Lemely open until sending finishes."
  if (view.kind === "marking" || view.kind === "next_in_line" || view.kind === "came_back" || view.kind === "reading") return SAFE_TO_LEAVE
  return null
}

export function titleFor(view: MarkingView): string {
  return view.kind === "sending" || view.kind === "saved_offline" ? "Sending" : "Marking"
}

export function subtitleFor(progress: MarkingProgress | undefined, fallback: string): string {
  const paper = progress?.paper
  return paper ? `${paper.code} · Paper ${paper.paperNumber}` : fallback
}

export function stoppedCopy(sent: boolean): { action: string; note: string } {
  return sent
    ? { action: "Start marking again", note: "Your scan is already sent. Starting again re-marks the same file." }
    : { action: "Try again", note: "Nothing was sent, so trying again sends the file fresh." }
}

export function relativeTime(iso: string, now: Date): string {
  const minutes = Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 60_000))
  if (minutes < 1) return "just now"
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours} h ago`
  return hours < 48 ? "yesterday" : `${Math.round(hours / 24)} days ago`
}

export type RecentRowAction = {
  kind: "open" | "regrade" | "add_scheme" | "names" | "retry" | "release" | "show" | "show_batch"
  label: string
  tone: "tonal" | "outline" | "primary"
}

/** What the teacher can press on a paper's "Marked as" line. */
export type LinkActionKind = "change" | "choose" | "leave_unlinked" | "go_to_classes" | "retry_read" | "retry_save"

export interface LinkAction {
  kind: LinkActionKind
  label: string
  primary?: boolean
}

/** One line about a paper's student: what we know, what is wrong, and what the teacher can do. */
export interface LinkLine {
  tone: "quiet" | "ok" | "attention" | "problem"
  text: string
  hint: string | null
  actions: LinkAction[]
}

/** Something that went wrong while saving a student choice. */
export type LinkProblem = { kind: "save_failed" } | { kind: "taken"; name: string } | { kind: "left_class" }

const choose: LinkAction = { kind: "choose", label: LINK_COPY.chooseStudent }

function line(tone: LinkLine["tone"], text: string, actions: LinkAction[] = [], hint: string | null = null): LinkLine {
  return { tone, text, hint, actions }
}

/** The exact words for a paper's student link, or null for a paper that is not in a batch. */
export function linkLine(link: PaperLink | null | undefined, problem?: LinkProblem | null): LinkLine | null {
  if (problem) {
    if (problem.kind === "save_failed") return line("problem", LINK_COPY.saveFailed, [{ kind: "retry_save", label: LINK_COPY.tryAgain, primary: true }])
    if (problem.kind === "taken") return line("problem", LINK_COPY.taken(problem.name), [choose])
    return line("problem", LINK_COPY.leftClass, [choose])
  }
  if (!link) return null
  switch (link.state) {
    case "reading":
      return line("quiet", LINK_COPY.reading)
    case "auto":
    case "confirmed":
      return link.student
        ? line("ok", LINK_COPY.markedAs(link.student.displayName), [{ kind: "change", label: LINK_COPY.change }])
        : line("problem", LINK_COPY.leftClass, [choose])
    case "weak":
      return line("attention", LINK_COPY.weak, [choose], LINK_COPY.weakHint)
    case "no_name":
      return line("attention", LINK_COPY.noName, [choose])
    case "no_match":
      return line("attention", LINK_COPY.noMatch, [choose, { kind: "leave_unlinked", label: LINK_COPY.leaveUnlinked }])
    case "no_roster":
      return line("quiet", LINK_COPY.noRoster, [{ kind: "go_to_classes", label: LINK_COPY.goToClasses }])
    case "read_failed":
      return line("attention", LINK_COPY.readFailed, [{ kind: "retry_read", label: LINK_COPY.tryAgain, primary: true }, choose])
    case "declined":
      return line("quiet", LINK_COPY.declined, [{ kind: "change", label: LINK_COPY.change }])
  }
}

/** The line as plain text, "Marked as Amira Hassan · change". */
export function linkLineText(l: LinkLine): string {
  const change = l.actions.find((a) => a.kind === "change")
  return change ? `${l.text} · ${change.label}` : l.text
}

export function movedToast(to: string, from: string): string {
  return LINK_COPY.moved(to, from)
}

/** The copy of the release confirm: the count to release and how many papers still need a name. */
export function releaseConfirmCopy(ready: number, missing: number) {
  return {
    title: RELEASE_COPY.title(ready),
    body: RELEASE_COPY.body,
    missing: missing > 0 ? RELEASE_COPY.missing(missing) : null,
    confirm: RELEASE_COPY.confirm,
    cancel: RELEASE_COPY.cancel,
  }
}

/** One row of the teacher's Recent uploads. L12 builds class-set rows of this shape. */
export interface RecentRow {
  key: string
  title: string
  sub: string
  status: { text: string; tone: "muted" | "ok" | "bad" | "chip"; bar?: number }
  action: RecentRowAction | null
  paperId: string | null
  /** Where "Open" goes: a path, "pick-class", or absent for the review queue. */
  openTo?: string
  /** Set for a paper in an upload batch. */
  batchId?: string | null
  /** Live papers in the batch. */
  paperCount?: number
  /** A single-paper batch's "Marked as" line. */
  link?: LinkLine | null
  /** The "N to review" chip, which opens the review queue. */
  chip?: { text: string; to: string } | null
  /** Where a released batch's papers landed, for the class picker. */
  classResults?: ClassResult[]
}

/** A batch this tab is still sending files to cannot be released yet: a file that arrives after would be refused. */
export function holdRelease(row: RecentRow, sending: ReadonlySet<string>): RecentRow {
  if (row.action?.kind !== "release" || !row.batchId || !sending.has(row.batchId)) return row
  return { ...row, status: { text: BATCH_COPY.stillSending, tone: "muted" }, action: null }
}

const REVIEW_QUEUE = "/teacher/review"

/** The marking board for one uploaded paper. */
export function teacherBoardPath(paperId: string): string {
  return `/teacher/upload/${encodeURIComponent(paperId)}`
}

/** The results page for a marked upload (L8's routes), or the review queue when it has no link. */
export function resultsPath(results: UploadResults | null | undefined): string {
  if (results?.kind === "class_exam" && results.classId && results.examKey) {
    return `/teacher/classes/${encodeURIComponent(results.classId)}/papers/${encodeURIComponent(results.examKey)}`
  }
  if (results?.kind === "student_paper" && results.studentId && results.attemptId) {
    return `/teacher/students/${encodeURIComponent(results.studentId)}/papers/${encodeURIComponent(results.attemptId)}`
  }
  return REVIEW_QUEUE
}

const NEEDS_NAME = new Set<PaperLink["state"]>(["weak", "no_match", "no_name", "read_failed"])

/** Whether a link names a student who is still in one of the teacher's classes. */
export function isLinked(link: PaperLink | null | undefined): boolean {
  return Boolean(link?.student) && (link?.state === "auto" || link?.state === "confirmed")
}

/** Whether a link is one the teacher still has to settle. */
export function needsName(link: PaperLink | null | undefined): boolean {
  return Boolean(link) && NEEDS_NAME.has(link!.state)
}

/** Where "Open" goes. "pick-class" means several classes hold the results, so ask which. */
export function openTarget(upload: RecentUpload): string {
  const inBatch = upload.batchId != null && upload.released !== undefined && upload.released !== null
  if (!inBatch) return resultsPath(upload.results)
  if (!upload.released) return teacherBoardPath(upload.paperId)
  if (upload.papers === 1 && upload.results?.kind === "student_paper") return resultsPath(upload.results)
  const classes = upload.classResults ?? []
  if (classes.length === 1) return resultsPath({ kind: "class_exam", classId: classes[0].classId, examKey: classes[0].examKey, studentId: null, attemptId: null })
  if (classes.length > 1) return "pick-class"
  return REVIEW_QUEUE
}

export function recentRowFromUpload(upload: RecentUpload, now: Date = new Date()): RecentRow {
  const title = upload.code ? `${upload.title} · ${upload.code}` : upload.title
  const ago = `uploaded ${relativeTime(upload.uploadedAt, now)}`
  const by = upload.uploaderName ? ` · by ${upload.uploaderName}` : ""
  const legacySub = `${upload.papers} ${upload.papers === 1 ? "paper" : "papers"} · ${ago}${by}`
  // A batch the viewer owns carries its release state; a colleague's row and an old paper do not.
  const own = upload.batchId != null && upload.released !== undefined && upload.released !== null
  const single = upload.papers === 1
  const batchBase = { batchId: upload.batchId ?? null, paperCount: upload.papers }
  const base = (sub: string, over: Partial<RecentRow> = {}) => ({
    key: upload.paperId, title, sub, paperId: upload.paperId, ...(upload.batchId != null ? batchBase : {}), ...over,
  })
  const row = (sub: string, status: RecentRow["status"], action: RecentRowAction | null, over: Partial<RecentRow> = {}): RecentRow => {
    // Open goes to the paper's results. A row with none would land on the review queue, which is not a view of
    // this paper (owner decision 9): it offers no Open until there is a results page to open.
    const openTo = action?.kind === "open" ? openTarget(upload) : undefined
    const offered = openTo === REVIEW_QUEUE ? null : action
    return { ...base(sub, over), status, action: offered, ...(offered?.kind === "open" ? { openTo } : {}) }
  }

  if (!own) {
    if (upload.namesNeedYou && upload.namesNeedYou > 0) {
      return row(legacySub, { text: BATCH_COPY.nameNeedsYou(upload.namesNeedYou), tone: "chip" }, { kind: "names", label: BATCH_COPY.checkNames, tone: "tonal" })
    }
    return legacyRow(upload, row, legacySub)
  }

  const link = single ? linkLine(upload.link) : null
  const classResults = upload.classResults ?? []
  const batchSub = (text: string) => `${text} · ${ago}${by}`
  const toReview = upload.toReview && upload.toReview > 0 ? { text: BATCH_COPY.toReview(upload.toReview), to: REVIEW_QUEUE } : null
  const extras: Partial<RecentRow> = { link, classResults, chip: upload.kind === "marked" ? toReview : null }
  const released = upload.released === true

  if (upload.kind === "marked") {
    if (released) {
      if (upload.notShown) {
        // The row's paper is the batch's first, and any paper may be the one that is not shown, so a batch of several is retried whole.
        const kind = single ? "show" : "show_batch"
        return row(batchSub(BATCH_COPY.released(upload.papers)), { text: LINK_COPY.notShown, tone: "bad" }, { kind, label: LINK_COPY.tryAgain, tone: "tonal" }, extras)
      }
      const reached = classResults.length > 0 || upload.results?.kind === "student_paper"
      const sub = reached ? BATCH_COPY.released(upload.papers) : BATCH_COPY.noneLinked(upload.papers)
      return row(batchSub(sub), { text: "Marked", tone: "ok" }, { kind: "open", label: BATCH_COPY.open, tone: "outline" }, extras)
    }
    const markedSub = single ? legacySub : batchSub(BATCH_COPY.unreleased(upload.papers, upload.done ?? upload.papers))
    if (!single && upload.namesNeedYou && upload.namesNeedYou > 0) {
      return row(markedSub, { text: BATCH_COPY.nameNeedsYou(upload.namesNeedYou), tone: "chip" }, { kind: "names", label: BATCH_COPY.checkNames, tone: "tonal" }, extras)
    }
    const status = { text: "Marked", tone: "ok" as const }
    if (single && needsName(upload.link)) return row(markedSub, status, null, extras)
    if ((upload.readyToRelease ?? 0) > 0) return row(markedSub, status, { kind: "release", label: BATCH_COPY.release, tone: "primary" }, extras)
    return row(markedSub, status, { kind: "open", label: BATCH_COPY.open, tone: "outline" }, extras)
  }

  const sub = single || released ? legacySub : batchSub(BATCH_COPY.unreleased(upload.papers, upload.done ?? 0))
  if (!single && upload.namesNeedYou && upload.namesNeedYou > 0) {
    return row(sub, { text: BATCH_COPY.nameNeedsYou(upload.namesNeedYou), tone: "chip" }, { kind: "names", label: BATCH_COPY.checkNames, tone: "tonal" }, extras)
  }
  return legacyRow(upload, (s, status, action) => row(s, status, action, extras), sub)
}

/** The status and action of a row that is not finished marking, or of a paper with no batch. */
function legacyRow(
  upload: RecentUpload,
  row: (sub: string, status: RecentRow["status"], action: RecentRowAction | null) => RecentRow,
  sub: string,
): RecentRow {
  switch (upload.kind) {
    case "marking":
      return row(
        sub,
        {
          text: upload.total ? `Marking ${upload.done ?? 0} of ${upload.total}` : "Marking",
          tone: "muted",
          bar: upload.total ? (upload.done ?? 0) / upload.total : undefined,
        },
        null,
      )
    case "marked":
      return row(sub, { text: upload.toReview ? `Marked · ${upload.toReview} to review` : "Marked", tone: "ok" }, { kind: "open", label: "Open", tone: "outline" })
    case "stopped":
      return row(sub, { text: "Marking stopped", tone: "bad" }, { kind: "regrade", label: "Start again", tone: "tonal" })
    case "no_scheme":
      return row(sub, { text: "No mark scheme", tone: "bad" }, { kind: "add_scheme", label: "Add scheme", tone: "tonal" })
    case "refused":
      return row(sub, { text: "Not marked", tone: "muted" }, null)
    default:
      return row(sub, { text: "Next in line", tone: "muted" }, null)
  }
}

/** Whether opening the scan screen should hand over to a run already on the server.
 * A lost run (`stale`) has nothing behind it: sending the student to its board would
 * trap them on a dead run, so the scan screen stays. */
export function shouldFollowActiveRun(
  run: { status: string; stale: boolean } | null | undefined,
  fresh: boolean,
): boolean {
  return !fresh && Boolean(run) && !run?.stale && (run?.status === "processing" || run?.status === "failed")
}

/** "1 page", "12 pages". */
export function pagesLabel(count: number): string {
  return `${count} ${count === 1 ? "page" : "pages"}`
}

/** "6 pages" until the paper's own page count is known and the scan is short of it, then "6 of 16". */
export function pagesCountLabel(have: number, expected: number | null): string {
  return expected !== null && have < expected ? `${have} of ${expected}` : pagesLabel(have)
}

/** How many pages the scan lacks against the detected paper; zero when the paper's count is unknown. */
export function missingPageCount(have: number, expected: number | null): number {
  return expected === null ? 0 : Math.max(0, expected - have)
}

/** The Check screen's primary button: its words, and whether it can be pressed yet. */
export function confirmControl(input: {
  canConfirm: boolean
  detecting: boolean
  starting: boolean
  emailVerified: boolean
  /** A mark scheme is still on its way: a run started now would be paid for without it. */
  schemePending: boolean
  /** The usage gate says no one can pay for this run: choosing another paper stays open, starting does not. */
  blocked?: boolean
  /** Pages the scan lacks. Marking goes ahead without them, and the button says so. */
  missingPages?: number
}): { label: string; disabled: boolean } {
  const label = input.schemePending
    ? "Adding your mark scheme…"
    : input.canConfirm
      ? (input.missingPages ?? 0) > 0 ? "Mark without them" : "Yes, mark it"
      : "Choose paper"
  const unpaid = input.canConfirm && Boolean(input.blocked)
  return { label, disabled: input.detecting || input.starting || input.schemePending || !input.emailVerified || unpaid }
}

/**
 * What a failed release says. The server refuses the first release of a batch with no paper ready (409 `nothing_to_release`),
 * which a retry will not fix; any other failure is worth trying again.
 */
export function releaseErrorCopy(error: unknown): string {
  const detail = error instanceof ApiError && error.status === 409 ? error.detail : undefined
  const code = typeof detail === "object" && detail !== null ? (detail as { code?: unknown }).code : undefined
  return code === "nothing_to_release" ? BATCH_COPY.nothingToRelease : BATCH_COPY.releaseFailed
}
