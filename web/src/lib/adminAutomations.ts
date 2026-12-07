import { request } from "@/lib/api"
import { activeEnv, type AdminEnv } from "@/lib/adminEnv"

/*
 * Typed calls for automations and alerts (client-contract-automations.md).
 * They live in staging: every read names staging whichever environment the
 * tab is in, and a write is refused before it is sent unless staging is the
 * environment in force and the one the screen started in.
 */

export const JOB_IDS = ["thresholds", "mark_schemes", "timetable", "anomaly_scan", "link_check", "corpus_gc"] as const
export type JobId = (typeof JOB_IDS)[number]

export type RunStatus = "queued" | "running" | "ok" | "needs_review" | "failed"

export interface Run {
  id: string
  jobId: JobId
  trigger: "cron" | "manual" | "follow_up"
  status: RunStatus
  createdAt: string
  startedAt: string | null
  finishedAt: string | null
  summary: { found: number; needsReview: number }
}

export interface LogLine {
  level: "ok" | "warning" | "error"
  code: string
  message: string
  ms: number | null
  at: string
}

export type RunDetail = Run & { steps: LogLine[]; draftCount: number }

export interface Job {
  id: JobId
  label: string
  enabled: boolean
  revision: number
  intervalMinutes: number
  nextDueAt: string
  failures: number
  lastRun: Run | null
}

export interface AutomationsOverview {
  jobs: Job[]
  alerts: { open: number; high: number }
}

export type AlertStatus = "open" | "resolved"

export interface Alert {
  id: string
  kind: string
  severity: "high" | "normal"
  title: string
  body: string
  link: string | null
  createdAt: string
  lastSeenAt: string
  times: number
  emailedAt: string | null
  resolvedAt: string | null
  resolvedBy: string | null
  /** Display name, else email; null when nobody resolved it or the account is gone. Show this, never the id. */
  resolvedByName: string | null
  note: string | null
}

export interface AlertPage {
  rows: Alert[]
  total: number
  page: number
}

/** Every automation read is staging's, so its cache entry says so. */
export const AUTOMATIONS_KEY = ["env", "staging", "admin", "automations"] as const

const STAGING = { env: "staging" } as const

/** The write was not sent: staging is not the environment in force, or not the one the screen began in. */
export class StagingOnlyError extends Error {
  constructor() {
    super("Automations change only in staging, so nothing was sent.")
    this.name = "StagingOnlyError"
  }
}

function inStaging(started: AdminEnv | null): typeof STAGING {
  if (started !== "staging" || activeEnv() !== "staging") throw new StagingOnlyError()
  return STAGING
}

const id = encodeURIComponent

export function getAutomations(signal?: AbortSignal): Promise<AutomationsOverview> {
  return request("/admin/automations", { ...STAGING, signal })
}

export function getRun(runId: string, signal?: AbortSignal): Promise<RunDetail> {
  return request(`/admin/automations/runs/${id(runId)}`, { ...STAGING, signal })
}

export function listAlerts(status: AlertStatus, page: number, signal?: AbortSignal): Promise<AlertPage> {
  return request(`/admin/alerts?status=${status}&page=${page}`, { ...STAGING, signal })
}

/** `started` is the environment the screen opened in; it defaults to the one in force. */
export async function setJobEnabled(job: Pick<Job, "id" | "revision">, enabled: boolean, started: AdminEnv | null = activeEnv()): Promise<Job> {
  const env = inStaging(started)
  return request(`/admin/automations/${id(job.id)}`, { ...env, method: "PATCH", body: JSON.stringify({ revision: job.revision, enabled }) })
}

export async function runJob(jobId: JobId, started: AdminEnv | null = activeEnv()): Promise<{ runId: string }> {
  const env = inStaging(started)
  return request(`/admin/automations/${id(jobId)}/run`, { ...env, method: "POST" })
}

export async function resolveAlert(alertId: string, note: string | null = null, started: AdminEnv | null = activeEnv()): Promise<Alert> {
  const env = inStaging(started)
  return request(`/admin/alerts/${id(alertId)}/resolve`, { ...env, method: "POST", body: JSON.stringify(note === null ? {} : { note }) })
}
