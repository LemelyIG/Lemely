import { ApiError, request } from "@/lib/api"

/*
 * Platform admin: the two missing-pages switches, their drain and their history.
 *
 * Wire contract: `.superpowers/sdd/s6-contract.md` (prefix `/api/admin/missing-pages`).
 * Everything here is either a typed call or a pure helper the screen and the tests share;
 * no reader-facing sentence ever carries a switch's internal name, an epoch, an id or an
 * error code.
 */

export type SwitchName = "missing_pages" | "missing_pages_mcq"
export const SWITCH_ORDER: readonly SwitchName[] = ["missing_pages", "missing_pages_mcq"]

export interface AdminRef {
  id: string
  name: string
}

export interface FeatureSwitch {
  name: SwitchName
  enabled: boolean
  /** Off, with results from its last run still to clear out. */
  draining: boolean
  epoch: number
  changedAt: string | null
  changedBy: AdminRef | null
  /** No stored row yet: reported as off. */
  missing?: boolean
}

export type HistoryAction = "switch_on" | "switch_off" | "drain"

/**
 * One switch change, or one drain call (the server folds that call's batches into one row:
 * `at` = start, `lastAt` = last batch, `after.records` summed, `after.done` false = more left).
 */
export interface HistoryRow {
  id: string
  at: string
  lastAt: string
  admin: AdminRef | null
  switch: SwitchName
  action: HistoryAction
  before: { enabled: boolean; draining: boolean; epoch: number } | null
  after: { enabled: boolean; draining: boolean; epoch: number; done?: boolean; records?: number } | null
  reason: string
}

export interface HistoryPage {
  rows: HistoryRow[]
  nextCursor: string | null
}

export interface MissingPagesState {
  switches: FeatureSwitch[]
  history: HistoryPage
}

export interface DrainPreview {
  /** The shutdown this drain belongs to; every drain call repeats it. */
  epoch: number
  /** False once nothing is left to clear out. */
  pending: boolean
  records: number
  livePublications: number
  restorablePublications: number
  generationsToWithdraw: number
  claimsToSupersede: number
  blockers: number
  notices: number
  owners: number
  students: number
}

export interface DrainResult {
  /** The shutdown this call drained (the one the request named). */
  epoch: number
  done: boolean
  remaining: number
  records: number
  publicationsRetired: number
  restorableFinalised: number
  generationsWithdrawn: number
  claimsSuperseded: number
  /** Papers left mid-marking that went back to ordinary marking. */
  runsReleased: number
  notices: number
}

export const REASON_MAX = 500

const BASE = "/admin/missing-pages"
const path = (name: SwitchName, rest = "") => `${BASE}/switches/${encodeURIComponent(name)}${rest}`

export function getMissingPages(): Promise<MissingPagesState> {
  return request<MissingPagesState>(BASE)
}

export function getMissingPagesHistory(cursor: string): Promise<HistoryPage> {
  return request<HistoryPage>(`${BASE}/history?cursor=${encodeURIComponent(cursor)}`)
}

export function setSwitch(name: SwitchName, enabled: boolean, reason: string): Promise<FeatureSwitch> {
  return request<FeatureSwitch>(path(name), {
    method: "POST",
    body: JSON.stringify({ enabled, reason: reason.trim() }),
  })
}

export function getDrainPreview(name: SwitchName): Promise<DrainPreview> {
  return request<DrainPreview>(path(name, "/drain-preview"))
}

/** One drain call, bound to the preview's `epoch` so a stale preview can't drain a later shutdown. */
export function drainOnce(name: SwitchName, reason: string, epoch: number): Promise<DrainResult> {
  return request<DrainResult>(path(name, "/drain"), {
    method: "POST",
    body: JSON.stringify({ reason: reason.trim(), epoch }),
  })
}

/** The machine code in `{"detail": {"code": ...}}`, or null. */
export function errorCode(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null
  const detail = err.detail as { code?: unknown } | undefined
  return detail && typeof detail === "object" && typeof detail.code === "string" ? detail.code : null
}

/** 503 `busy_retry` (lock held, deadlock, conflict or slow batch): safe to try again after a pause. */
function isBusy(err: unknown): boolean {
  return errorCode(err) === "busy_retry" || (err instanceof ApiError && err.status === 503)
}

/** True when the server says this step is not built yet (HTTP 501). */
export function isNotBuilt(err: unknown): boolean {
  return err instanceof ApiError && err.status === 501
}

/** A reason the server will accept: not blank, at most 500 characters. */
export function reasonProblem(reason: string): string | null {
  const trimmed = reason.trim()
  if (trimmed === "") return "Add a short reason. It is shown in the history."
  if (trimmed.length > REASON_MAX) return `Keep the reason to ${REASON_MAX} characters or fewer.`
  return null
}

// ── Drain loop ───────────────────────────────────────────────────────────────

export interface DrainTotals {
  records: number
  publicationsRetired: number
  restorableFinalised: number
  generationsWithdrawn: number
  claimsSuperseded: number
  runsReleased: number
  notices: number
}

export const ZERO_TOTALS: DrainTotals = {
  records: 0,
  publicationsRetired: 0,
  restorableFinalised: 0,
  generationsWithdrawn: 0,
  claimsSuperseded: 0,
  runsReleased: 0,
  notices: 0,
}

export type DrainOutcome =
  | { kind: "done"; totals: DrainTotals }
  /** Someone else finished it, or the switch was turned back on. */
  | { kind: "nothing"; totals: DrainTotals }
  | { kind: "blocked"; blockers: number; totals: DrainTotals }
  /** The switch changed since the preview (a new shutdown); never retried automatically. */
  | { kind: "stale"; totals: DrainTotals }
  | { kind: "busy"; totals: DrainTotals }
  | { kind: "unavailable"; totals: DrainTotals }
  | { kind: "failed"; error: unknown; totals: DrainTotals }
  | { kind: "cancelled"; totals: DrainTotals }

export interface DrainProgress {
  totals: DrainTotals
  remaining: number
}

function add(a: DrainTotals, r: DrainResult): DrainTotals {
  return {
    records: a.records + r.records,
    publicationsRetired: a.publicationsRetired + r.publicationsRetired,
    restorableFinalised: a.restorableFinalised + r.restorableFinalised,
    generationsWithdrawn: a.generationsWithdrawn + r.generationsWithdrawn,
    claimsSuperseded: a.claimsSuperseded + r.claimsSuperseded,
    runsReleased: a.runsReleased + (r.runsReleased ?? 0),
    notices: a.notices + r.notices,
  }
}

/**
 * Call the drain route until it says `done`, reporting running totals after each call.
 *
 * Each call commits its own batches server-side, so stopping between calls (a refusal,
 * a lock timeout, the dialog closing) leaves nothing half-written; calling again resumes.
 * `start` carries totals from an earlier attempt, so a retry after "busy" keeps counting.
 */
export async function runDrain(
  drain: () => Promise<DrainResult>,
  onProgress: (p: DrainProgress) => void,
  opts: { start?: DrainTotals; isCancelled?: () => boolean } = {},
): Promise<DrainOutcome> {
  let totals = opts.start ?? ZERO_TOTALS
  for (;;) {
    if (opts.isCancelled?.()) return { kind: "cancelled", totals }
    let result: DrainResult
    try {
      result = await drain()
    } catch (err) {
      if (isNotBuilt(err)) return { kind: "unavailable", totals }
      const code = errorCode(err)
      if (code === "drain_blocked") {
        const blockers = ((err as ApiError).detail as { blockers?: unknown }).blockers
        return { kind: "blocked", blockers: typeof blockers === "number" ? blockers : 0, totals }
      }
      if (isBusy(err)) return { kind: "busy", totals }
      if (code === "stale_drain") return { kind: "stale", totals }
      if (code === "not_draining") return { kind: "nothing", totals }
      return { kind: "failed", error: err, totals }
    }
    totals = add(totals, result)
    onProgress({ totals, remaining: result.remaining })
    if (result.done) return { kind: "done", totals }
  }
}

// ── Reader-facing words ──────────────────────────────────────────────────────

export const SWITCH_COPY: Record<SwitchName, { title: string; short: string; body: string }> = {
  missing_pages: {
    title: "Missing-pages marking",
    short: "All missing-pages marking",
    body:
      "Lets Lemely mark a paper when some pages weren't uploaded, for every school. Turning this off stops all missing-pages marking, multiple-choice papers included. Ordinary marking is not affected.",
  },
  missing_pages_mcq: {
    title: "Multiple-choice papers",
    short: "Multiple-choice papers",
    body:
      "Missing-pages marking for multiple-choice papers only. Turning this off also stops papers whose type can't be confirmed. Other papers keep going. It only works while the main switch is on.",
  },
}

/** The effect of turning a switch on or off, in plain words. */
export function switchEffect(name: SwitchName, next: boolean): string {
  if (name === "missing_pages") {
    return next
      ? "Schools can start marking papers with missing pages again. Results that were cleared out don't come back."
      : "Missing-pages marking stops straight away for every school, multiple-choice papers included. Results students can already see stay up until you clear them out. Ordinary marking keeps working."
  }
  return next
    ? "Multiple-choice papers can be marked with missing pages again, while the main switch is on. Results that were cleared out don't come back."
    : "Missing-pages marking stops straight away for multiple-choice papers and for papers whose type can't be confirmed. Other papers keep going. Results students can already see stay up until you clear them out."
}

export function switchStatus(s: FeatureSwitch): { label: string; tone: "ok" | "neutral" | "warn" } {
  if (s.enabled) return { label: "On", tone: "ok" }
  if (s.draining) return { label: "Off, results to clear out", tone: "warn" }
  return { label: "Off", tone: "neutral" }
}

const plural = (n: number, one: string, many: string) => `${n.toLocaleString("en-GB")} ${n === 1 ? one : many}`

/** "4 Dec 2026, 14:03". Named month, so the date can't be misread. */
export function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  })
}

export function lastChanged(s: FeatureSwitch): string {
  if (!s.changedAt) return "Never changed. It starts off."
  const who = s.changedBy?.name ? ` by ${s.changedBy.name}` : ""
  return `Last changed ${formatWhen(s.changedAt)}${who}`
}

/** What the history row says happened, in words. */
export function historyAction(row: HistoryRow): string {
  if (row.action === "switch_on") return "Turned on"
  if (row.action === "switch_off") return "Turned off"
  const records = row.after?.records
  const count = typeof records === "number" ? `: ${plural(records, "paper", "papers")}` : ""
  return row.after?.done === false ? `Cleared out${count}, more left` : `Cleared out${count}`
}

/** When it happened; a drain call that ran past its starting minute shows its range. */
export function historyWhen(row: HistoryRow): string {
  const start = formatWhen(row.at)
  const end = row.lastAt ? formatWhen(row.lastAt) : start
  if (end === start) return start
  const sameDay = new Date(row.at).toDateString() === new Date(row.lastAt).toDateString()
  const endTime = new Date(row.lastAt).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
  return `${start} to ${sameDay ? endTime : end}`
}

export function historyWho(row: HistoryRow): string {
  return row.admin?.name ?? "A former admin"
}

/** The plain consequences shown before a drain runs, one sentence per line. */
export function previewLines(p: DrainPreview): string[] {
  const lines = [
    `${plural(p.livePublications, "result", "results")} that students can see now will be withdrawn.`,
  ]
  if (p.generationsToWithdraw > 0) {
    lines.push(`${plural(p.generationsToWithdraw, "unpublished result", "unpublished results")} will be removed.`)
  }
  if (p.claimsToSupersede > 0) {
    lines.push(`${plural(p.claimsToSupersede, "marking job", "marking jobs")} still waiting or running will be stopped.`)
  }
  if (p.restorablePublications > 0) {
    lines.push(
      `${plural(p.restorablePublications, "deleted result", "deleted results")} will stay deleted and can't be restored.`,
    )
  }
  // Only the people counted are told: not every student on a paper is (the counts say who).
  const people = [
    ...(p.owners > 0 ? [plural(p.owners, "uploader", "uploaders")] : []),
    ...(p.students > 0 ? [plural(p.students, "student", "students")] : []),
  ].join(" and ")
  lines.push(
    p.notices === 0
      ? "Nobody needs a notice. No email is sent."
      : `${people || plural(p.notices, "person", "people")} will see a notice on the paper in the app. No email is sent, so people who don't open the paper won't hear about it.`,
  )
  lines.push("Official results and complete marking are not touched.")
  return lines
}

export function doneLines(t: DrainTotals): string[] {
  return [
    `${plural(t.records, "paper", "papers")} cleared out.`,
    `${plural(t.publicationsRetired, "result", "results")} withdrawn from students.`,
    ...(t.runsReleased > 0 ? [`${plural(t.runsReleased, "paper", "papers")} went back to ordinary marking.`] : []),
    `${plural(t.notices, "in-app notice", "in-app notices")} added. No email was sent.`,
  ]
}

export function progressLabel(p: DrainProgress): string {
  const total = p.totals.records + p.remaining
  return `${p.totals.records.toLocaleString("en-GB")} of ${total.toLocaleString("en-GB")} papers cleared out`
}

export function progressPercent(p: DrainProgress): number {
  const total = p.totals.records + p.remaining
  return total === 0 ? 100 : (p.totals.records / total) * 100
}

export const BLOCKED_COPY = (blockers: number) =>
  `${plural(blockers, "paper is", "papers are")} in a state that stops this from running safely, so nothing more was cleared out. Ask the engineering team to check ${blockers === 1 ? "it" : "them"}, then try again.`

export const BUSY_COPY = "Lemely is busy with these papers right now. Nothing was lost. Try again in a few seconds and it carries on where it stopped."

export const DRAIN_PENDING_COPY =
  "This can't be turned on yet. Results from the last time it was on still need clearing out. Use Clear out first, then turn it on."

export const STALE_COPY =
  "The switch changed while you were looking, so nothing more was cleared out. Here are the latest numbers: check the counts again before you carry on."

export const NOTHING_LEFT_COPY = "Nothing left to clear out. You can turn the switch back on when you're ready."

export const UNAVAILABLE_COPY = "Clearing out from here is coming soon."

/** How a failed drain preview reads: busy (try again), nothing left (409 not_draining), or an error. */
export function previewFailure(err: unknown): { kind: "busy" } | { kind: "nothing" } | { kind: "error" } {
  if (isBusy(err)) return { kind: "busy" }
  if (errorCode(err) === "not_draining") return { kind: "nothing" }
  return { kind: "error" }
}

/** A failed switch change, in words. */
export function switchFailureMessage(err: unknown): string {
  if (errorCode(err) === "drain_pending") return DRAIN_PENDING_COPY
  if (isBusy(err)) return "Lemely is busy with this switch right now. Nothing has changed. Try again in a few seconds."
  if (err instanceof ApiError && err.status === 0) {
    return "We couldn't reach Lemely just then. Nothing has changed. Check your connection and try again."
  }
  if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
    return "You don't have access to change this."
  }
  if (err instanceof ApiError && err.status === 422) {
    return "That reason wasn't accepted. Keep it short and try again. Nothing has changed."
  }
  return "That didn't go through. Nothing has changed. Try again."
}
