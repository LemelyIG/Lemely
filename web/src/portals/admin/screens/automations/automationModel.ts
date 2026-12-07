import { AUTOMATIONS_KEY, type AlertPage, type AlertStatus, type AutomationsOverview, type Job, type JobId, type Run, type RunDetail } from "@/lib/adminAutomations"
import type { AdminEnv } from "@/lib/adminEnv"
import { adminMutationFailureMessage } from "@/lib/adminOutcome"
import { referenceErrorCode, referenceErrorDetail } from "@/lib/adminReference"

/*
 * The automations screen with no React in it: where it reads, who may change
 * it, and how a job, a run and its log read. Automations live in staging;
 * production shows them read only.
 */

export const automationKeys = {
  overview: AUTOMATIONS_KEY,
  run: (id: string) => [...AUTOMATIONS_KEY, "run", id] as const,
  alerts: (status: AlertStatus, page: number) => ["env", "staging", "admin", "alerts", status, page] as const,
}

export type AutomationAccess = { kind: "off_host" } | { kind: "sign_in"; text: string } | { kind: "ready" }

export function automationAccess({ adminHost, staging }: { adminHost: boolean; staging: boolean }): AutomationAccess {
  if (!adminHost) return { kind: "off_host" }
  if (!staging) return { kind: "sign_in", text: "Sign in to staging to see automations." }
  return { kind: "ready" }
}

export const READ_ONLY_WHY = "Switch to staging to change automations"

export function controlsIn(env: AdminEnv | null): { enabled: boolean; why: string | null } {
  return env === "staging" ? { enabled: true, why: null } : { enabled: false, why: READ_ONLY_WHY }
}

/** The job another admin saved first, when that is why ours was refused. */
export function jobChanged(err: unknown): Job | null {
  const detail = referenceErrorDetail(err)
  return detail?.code === "job_changed" && detail.current !== null && typeof detail.current === "object" ? (detail.current as Job) : null
}

export type Tone = "ok" | "warn" | "err" | "info" | "neutral"

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString("en-GB")} ${n === 1 ? one : many}`

export function runStatus(run: Run | null): { word: string; tone: Tone; detail: string | null } {
  if (run === null) return { word: "Never run", tone: "neutral", detail: null }
  const { found, needsReview } = run.summary
  switch (run.status) {
    case "queued":
      return { word: "Queued", tone: "info", detail: "Starts within a minute" }
    case "running":
      return { word: "Running", tone: "info", detail: "Working through its steps" }
    case "ok":
      return { word: "Done", tone: "ok", detail: found > 0 ? `${found.toLocaleString("en-GB")} found` : "Nothing new" }
    case "needs_review":
      return { word: "Needs review", tone: "warn", detail: `${plural(needsReview, "draft")} to review` }
    case "failed":
      return { word: "Failed", tone: "err", detail: "Open the log to see why" }
  }
}

export const isOpen = (run: Run | null | undefined) => run?.status === "queued" || run?.status === "running"

export const FAST_POLL_MS = 3_000
export const SLOW_POLL_MS = 60_000

/** How often the jobs list reads again: quickly while a run is open, never while the page is hidden. */
export function pollEvery(overview: AutomationsOverview | undefined, visible: boolean): number | false {
  if (!visible) return false
  return overview?.jobs.some((job) => isOpen(job.lastRun)) ? FAST_POLL_MS : SLOW_POLL_MS
}

/** A run's log reads again only while the run is open and the page is in view. */
export function runPollEvery(run: RunDetail | undefined, visible: boolean): number | false {
  return visible && isOpen(run) ? FAST_POLL_MS : false
}

export const DRAFTS_EFFECT = "Creates drafts for you to review"
export const REPORT_EFFECT = "Reports only. Never changes data."

const JOB_COPY: Record<JobId, { description: string; drafts: boolean }> = {
  thresholds: { description: "Watches the published grade thresholds for new or corrected boundaries.", drafts: true },
  mark_schemes: { description: "Reads new mark schemes from the source library into questions and marks.", drafts: true },
  timetable: { description: "Reads exam timetables and finds dates by zone. Never guesses a date.", drafts: true },
  anomaly_scan: { description: "Looks for outliers, blanks and totals that don't add up.", drafts: false },
  link_check: { description: "Checks that every cited source document still opens.", drafts: false },
  corpus_gc: { description: "Lists stored files that nothing refers to any more.", drafts: false },
}

export function jobCopy(id: JobId): { description: string; effect: string } {
  const { description, drafts } = JOB_COPY[id]
  return { description, effect: drafts ? DRAFTS_EFFECT : REPORT_EFFECT }
}

export function scheduleText(minutes: number): string {
  if (minutes === 60) return "Hourly"
  if (minutes === 1440) return "Daily"
  if (minutes === 10080) return "Weekly"
  if (minutes % 1440 === 0) return `Every ${minutes / 1440} days`
  if (minutes % 60 === 0) return `Every ${minutes / 60} h`
  return `Every ${minutes} min`
}

/** The overview with `job` in place of its older copy. */
export function withJob(overview: AutomationsOverview | undefined, job: Job): AutomationsOverview | undefined {
  if (overview === undefined) return undefined
  return { ...overview, jobs: overview.jobs.map((old) => (old.id === job.id ? job : old)) }
}

/** What Undo sends, read off the job as it is now; nothing when someone already put it back. */
export function undoTarget(current: Job | undefined, setTo: boolean): { enabled: boolean; revision: number } | null {
  if (current === undefined || current.enabled !== setTo) return null
  return { enabled: !setTo, revision: current.revision }
}

// One comparison of the two environments, shared with the anomaly view.
export { driftOf, type Drift } from "../releases/releaseModel"

export const ALERTS_PER_PAGE = 10

export function alertPages(page: AlertPage): number {
  return Math.max(1, Math.ceil(page.total / ALERTS_PER_PAGE))
}

/** The page to show once the list has shrunk: the last that still exists, or the first (and its empty state). */
export function fitAlertPage(page: number, data: AlertPage | undefined): number {
  return data === undefined ? page : Math.min(page, alertPages(data))
}

/** Where a run that left drafts sends the admin: the review of pending drafts. */
export function reviewLink(run: Run | null): { to: string; text: string } | null {
  if (run?.status !== "needs_review") return null
  return { to: "/platform/reference?review=1", text: `Review ${plural(run.summary.needsReview, "draft")}` }
}

export function durationText(ms: number | null): string {
  if (ms === null) return "—"
  return ms < 10_000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms / 1000)} s`
}

/** "12 min ago", "3 h ago", "2 days ago"; "just now" under a minute. */
export function agoText(iso: string | null, now = Date.now()): string | null {
  if (iso === null) return null
  const minutes = Math.floor((now - Date.parse(iso)) / 60_000)
  if (!Number.isFinite(minutes)) return null
  if (minutes < 1) return "just now"
  if (minutes < 60) return `${minutes} min ago`
  if (minutes < 1440) return `${Math.floor(minutes / 60)} h ago`
  return plural(Math.floor(minutes / 1440), "day") + " ago"
}

/** "3 steps · 1 warning · no errors": what a person reads before the steps themselves. */
export function logCounts(steps: { level: "ok" | "warning" | "error" }[]): { warnings: number; errors: number; text: string } {
  const warnings = steps.filter((line) => line.level === "warning").length
  const errors = steps.filter((line) => line.level === "error").length
  const text = [plural(steps.length, "step"), warnings === 0 ? "no warnings" : plural(warnings, "warning"), errors === 0 ? "no errors" : plural(errors, "error")].join(" · ")
  return { warnings, errors, text }
}

/** What a refused or failed change tells the admin; nothing about servers or codes. */
export function writeFailure(err: unknown): { title: string; description: string } {
  if (err instanceof Error && err.name === "StagingOnlyError") return { title: "Nothing changed", description: `${READ_ONLY_WHY}.` }
  if (referenceErrorCode(err) === "edit_in_staging") return { title: "Nothing changed", description: `${READ_ONLY_WHY}.` }
  return { title: "Nothing changed", description: adminMutationFailureMessage(err) }
}

/** An alert's link: a path inside the console, or a plain https page; anything else is dropped. */
export function alertLink(link: string | null): { href: string; internal: boolean } | null {
  if (link === null) return null
  // "//host" and "/\\host" both leave the console in a browser.
  if (/^\/(?![/\\])/.test(link)) return { href: link, internal: true }
  return /^https:\/\//i.test(link) ? { href: link, internal: false } : null
}

/** Polling pauses while the tab is hidden. */
export const pageVisible = () => typeof document === "undefined" || document.visibilityState === "visible"
