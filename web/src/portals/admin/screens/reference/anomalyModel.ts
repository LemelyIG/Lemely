import type { AdminEnv } from "@/lib/adminEnv"
import {
  REASON_MAX_CHARS,
  type AckBody,
  type AnomalyQuery,
  type AnomalyRule,
  type AnomalySeverity,
  type Finding,
  type JsonObject,
  type JsonValue,
} from "@/lib/adminReference"
import { DATASET_LABEL, keyLabel } from "./referenceModel"

/*
 * The anomaly finder's words. Findings are read in either environment;
 * marking one expected is a write and lives in draftModel.ts.
 */

export const anomalyKeys = {
  all: (env: AdminEnv) => ["env", env, "admin", "reference", "anomalies"] as const,
  list: (env: AdminEnv, query: AnomalyQuery) => ["env", env, "admin", "reference", "anomalies", query] as const,
}

export const SEVERITY_LABEL: Record<AnomalySeverity, string> = { high: "High", medium: "Medium", low: "Low" }

/** Rules about a row a person can open and correct. The rest have nothing to edit here. */
const FIXABLE: ReadonlySet<AnomalyRule> = new Set(["boundary_outlier", "boundary_grades", "scheme_total", "source_broken", "row_unverified"])

export function canFix(finding: Finding, env: AdminEnv | null): boolean {
  return env === "staging" && FIXABLE.has(finding.rule) && finding.keyId !== null
}

/** The editor sheet a Fix opens: only where writing is allowed and while the tab is still in the environment the screen started in. */
export function fixSheet(
  finding: Finding,
  { writable, started, active }: { writable: boolean; started: AdminEnv | null; active: AdminEnv | null },
): { kind: "edit"; dataset: Finding["dataset"]; row: { key: Finding["key"]; keyId: string }; origin: "anomaly_fix" } | null {
  if (!writable || started !== active || !canFix(finding, started) || finding.keyId === null) return null
  return { kind: "edit", dataset: finding.dataset, row: { key: finding.key, keyId: finding.keyId }, origin: "anomaly_fix" }
}

const num = (value: JsonValue | undefined): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null)
const strings = (value: JsonValue | undefined): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [])
const str = (value: JsonValue | undefined): string => (typeof value === "string" ? value : "")
const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString("en-GB")} ${n === 1 ? one : many}`
const listed = (items: string[]) => (items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`)

function outlierCopy(finding: Finding, where: string) {
  const outliers = (Array.isArray(finding.detail.outliers) ? finding.detail.outliers : []).flatMap((item) =>
    item !== null && typeof item === "object" && !Array.isArray(item) ? [item] : [],
  )
  const first = outliers[0]
  const grade = str(first?.grade)
  const mark = num(first?.mark)
  const mean = num(first?.mean)
  const sessions = Array.isArray(first?.previous) ? first.previous.length : 0
  if (outliers.length !== 1 || mark === null || mean === null) {
    return { title: `${plural(outliers.length, "grade")} sit far from recent sessions`, body: `${where} has thresholds well away from the same component's last sessions, which usually means a slip while reading the source.` }
  }
  const gap = Math.round(Math.abs(mark - mean))
  return {
    title: `Grade ${grade} sits ${plural(gap, "mark")} ${mark > mean ? "above" : "below"} recent sessions`,
    body: `${where} sets ${grade} at ${mark}. The same component averaged ${mean} across its last ${sessions} sessions, which usually means a slip while reading the source.`,
  }
}

function gradesCopy(detail: JsonObject) {
  const outOfOrder = strings(detail.outOfOrder)
  const aboveMax = strings(detail.aboveMax)
  const missing = strings(detail.missingGrades)
  const max = num(detail.maxMark)
  const parts = [
    outOfOrder.length > 0 ? `${listed(outOfOrder)} ${outOfOrder.length === 1 ? "sits" : "sit"} above the grade before.` : "",
    aboveMax.length > 0 ? `${listed(aboveMax)} ${aboveMax.length === 1 ? "is" : "are"} above the maximum mark${max === null ? "" : ` of ${max}`}.` : "",
    missing.length > 0 ? `${listed(missing)} ${missing.length === 1 ? "has" : "have"} no threshold, so results in those grades show as estimated.` : "",
  ].filter(Boolean)
  const title =
    outOfOrder.length > 0
      ? "Grades are out of order"
      : aboveMax.length > 0
        ? "A threshold is above the maximum mark"
        : missing.length === 1
          ? `${missing[0]} threshold is blank`
          : `${plural(missing.length, "threshold")} are blank`
  return { title, body: parts.join(" ") || "The thresholds for this component don't add up." }
}

function zoneCopy(detail: JsonObject) {
  const raw = detail.dates
  const dates = raw !== null && typeof raw === "object" && !Array.isArray(raw) ? Object.entries(raw).flatMap(([zone, day]) => (typeof day === "string" ? [[zone, day] as const] : [])) : []
  const tally = new Map<string, number>()
  for (const [, day] of dates) tally.set(day, (tally.get(day) ?? 0) + 1)
  const usual = [...tally.entries()].sort((a, b) => b[1] - a[1])[0]?.[0]
  const odd = dates.filter(([, day]) => day !== usual)
  const body = `Most zones sit this paper on ${usual ?? "one day"}${odd.length > 0 ? `; ${odd.map(([zone, day]) => `zone ${zone} on ${day}`).join(", ")}` : ""}. Cambridge sometimes shifts a zone, so this may be expected.`
  if (odd.length !== 1 || usual === undefined) return { title: "Zones sit this paper on different dates", body }
  const [zone, day] = odd[0]
  const days = Math.round((Date.parse(day) - Date.parse(usual)) / 86_400_000)
  if (!Number.isFinite(days) || days === 0) return { title: "Zones sit this paper on different dates", body }
  return { title: `Zone ${zone} is ${plural(Math.abs(days), "day")} ${days > 0 ? "later" : "earlier"} than the other zones`, body }
}

/** What a finding says, in words a person reads without knowing the rule. */
export function findingCopy(finding: Finding): { title: string; body: string } {
  const { detail } = finding
  const where = whereText(finding)
  switch (finding.rule) {
    case "boundary_outlier":
      return outlierCopy(finding, where)
    case "boundary_grades":
      return gradesCopy(detail)
    case "dataset_empty":
      return { title: `No ${DATASET_LABEL[finding.dataset].toLowerCase()} loaded`, body: "This dataset is empty here, so anything that reads it has nothing to show until rows are published." }
    case "corpus_object":
      return str(detail.result) === "mismatch"
        ? { title: "A stored file doesn't match its record", body: "The file in storage has different contents from the one recorded for it." }
        : { title: "A stored file is missing", body: "The record points to a file that isn't in storage any more." }
    case "scheme_total": {
      const total = num(detail.totalMarks)
      const max = num(detail.maximumMark)
      return { title: "Scheme total does not match the paper", body: total === null || max === null ? "The scheme's marks don't add up to the paper's total." : `The scheme adds up to ${plural(total, "mark")}, but the paper is out of ${max}.` }
    }
    case "source_broken":
      return { title: "Source link no longer opens", body: "The row still loads, but the official source it cites can't be reached." }
    case "scheme_missing":
      return { title: "Paper has no mark scheme", body: "This paper is listed, but no mark scheme is loaded for it, so its answers can't be marked." }
    case "paper_file_missing":
      return { title: "Paper file is missing", body: "This paper is listed, but no file is stored for it." }
    case "corpus_unlinked":
      return { title: "A stored file isn't linked to a paper", body: "This file is stored, but no paper points to it." }
    case "row_unverified":
      return { title: "Row isn't verified yet", body: "Nobody has checked these thresholds against the official source yet." }
    case "zone_dates":
      return zoneCopy(detail)
    case "session_missing": {
      const have = num(detail.have) ?? 0
      const expected = num(detail.expected)
      return {
        title: `${str(finding.key.subjectCode)} ${str(finding.key.session)} isn't loaded`,
        body: expected === null ? "This session has fewer rows than expected." : `${have.toLocaleString("en-GB")} of ${plural(expected, "expected row")} are loaded for this session.`,
      }
    }
  }
}

/** Which rows a finding is about. */
export function whereText(finding: Finding): string {
  if (finding.rule === "dataset_empty") return "Whole dataset"
  if (finding.rule === "session_missing") return `${str(finding.key.subjectCode)} · ${str(finding.key.session)}`
  return keyLabel(finding.key)
}

/** A source opens only as a plain https address with no sign-in in it. */
export function sourceLink(url: string | null): string | null {
  if (url === null) return null
  try {
    const parsed = new URL(url)
    return parsed.protocol === "https:" && parsed.username === "" && parsed.password === "" ? parsed.href : null
  } catch {
    return null
  }
}

/** The contract's limit: trimmed, not blank, at most 2000 characters. */
export function reasonProblem(reason: string): string | null {
  const text = reason.trim()
  if (text === "") return "Say why this is expected."
  if (text.length > REASON_MAX_CHARS) return `Keep the reason to ${REASON_MAX_CHARS.toLocaleString("en-GB")} characters or fewer.`
  return null
}

export function ackBody(finding: Finding, reason: string): AckBody {
  return { rule: finding.rule, dataset: finding.dataset, key: finding.key, findingSha256: finding.findingSha256, reason: reason.trim() }
}

/** Open high-severity findings in a summary; zero when the server doesn't say. */
export const highOpen = (summary: { openAnomalies?: Record<AnomalySeverity, number> } | undefined): number => summary?.openAnomalies?.high ?? 0
