import type { BinnyMood, BinnyMotion } from "@/components/redesign"
import type { MarkingProgress, RecentUpload, TileQuestion, UploadResults } from "@/lib/markingTypes"
import { formatMegabytes } from "@/lib/uploadProgress"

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
  if (progress.status === "failed" || progress.lost) {
    return { kind: "stopped", sent: true, tiles: groupTiles(progress.questions, { running: false }), message: progress.error }
  }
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

export type RecentRowAction = { kind: "open" | "regrade" | "add_scheme" | "names" | "retry"; label: string; tone: "tonal" | "outline" }

/** One row of the teacher's Recent uploads. L12 builds class-set rows of this shape. */
export interface RecentRow {
  key: string
  title: string
  sub: string
  status: { text: string; tone: "muted" | "ok" | "bad" | "chip"; bar?: number }
  action: RecentRowAction | null
  paperId: string | null
  /** Where "Open" goes. Absent means the review queue. */
  openTo?: string
}

const REVIEW_QUEUE = "/teacher/review"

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

export function recentRowFromUpload(upload: RecentUpload, now: Date = new Date()): RecentRow {
  const title = upload.code ? `${upload.title} · ${upload.code}` : upload.title
  const sub = `${upload.papers} ${upload.papers === 1 ? "paper" : "papers"} · uploaded ${relativeTime(upload.uploadedAt, now)}${upload.uploaderName ? ` · by ${upload.uploaderName}` : ""}`
  const row = (status: RecentRow["status"], action: RecentRowAction | null): RecentRow => ({
    key: upload.paperId, title, sub, status, action, paperId: upload.paperId,
    ...(action?.kind === "open" ? { openTo: resultsPath(upload.results) } : {}),
  })
  if (upload.namesNeedYou && upload.namesNeedYou > 0) {
    return row({ text: `${upload.namesNeedYou} ${upload.namesNeedYou === 1 ? "name needs" : "names need"} you`, tone: "chip" }, { kind: "names", label: "Check names", tone: "tonal" })
  }
  switch (upload.kind) {
    case "marking":
      return row(
        {
          text: upload.total ? `Marking ${upload.done ?? 0} of ${upload.total}` : "Marking",
          tone: "muted",
          bar: upload.total ? (upload.done ?? 0) / upload.total : undefined,
        },
        null,
      )
    case "marked":
      return row(
        { text: upload.toReview ? `Marked · ${upload.toReview} to review` : "Marked", tone: "ok" },
        { kind: "open", label: "Open", tone: "outline" },
      )
    case "stopped":
      return row({ text: "Marking stopped", tone: "bad" }, { kind: "regrade", label: "Start again", tone: "tonal" })
    case "no_scheme":
      return row({ text: "No mark scheme", tone: "bad" }, { kind: "add_scheme", label: "Add scheme", tone: "tonal" })
    default:
      return row({ text: "Next in line", tone: "muted" }, null)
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
  /** Pages the scan lacks. Marking goes ahead without them, and the button says so. */
  missingPages?: number
}): { label: string; disabled: boolean } {
  const label = input.schemePending
    ? "Adding your mark scheme…"
    : input.canConfirm
      ? (input.missingPages ?? 0) > 0 ? "Mark without them" : "Yes, mark it"
      : "Choose paper"
  return { label, disabled: input.detecting || input.starting || input.schemePending || !input.emailVerified }
}
