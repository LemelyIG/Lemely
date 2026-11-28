/*
 * L11 · the Emails settings screen's decisions. Right-away rows exist only
 * for alerts the backend actually sends to a parent: today that is
 * `atRiskAlert` (see "Needs user decision" 3 in the L11 plan before adding
 * `gradeReady` or `announcement`).
 */
import { ApiError } from "@/lib/api"
import type { NotificationPreferences, NotificationPrefKey } from "@/lib/notificationPrefs"
import { settingsSaveFailureMessage } from "@/lib/settingsOutcome"

export const WEEKLY_SUB = "Sundays · grade, topics, papers"

export const RIGHT_AWAY: readonly { key: NotificationPrefKey; label: string; sub: string }[] = [
  { key: "atRiskAlert", label: "Something to look at", sub: "Marks falling or no work in a while" },
]

export interface WeeklyRow {
  key: string
  childId: string
  subjectCode: string
  label: string
  sub: string
  checked: boolean
}

export interface WeeklyGroup {
  childId: string
  childName: string
  heading: string
  rows: WeeklyRow[]
}

export interface RightAwayRow {
  key: NotificationPrefKey
  label: string
  sub: string
  checked: boolean
}

export interface EmailsView {
  weekly: WeeklyGroup[] | null
  rightAway: RightAwayRow[]
}

export function emailsView(prefs: NotificationPreferences): EmailsView {
  let weekly: WeeklyGroup[] | null = null
  if (prefs.weeklySummaries !== null) {
    const groups = new Map<string, WeeklyGroup>()
    for (const s of prefs.weeklySummaries) {
      const group = groups.get(s.childId) ?? {
        childId: s.childId,
        childName: s.childName,
        heading: `Weekly summary · ${s.childName}`,
        rows: [],
      }
      group.rows.push({
        key: `${s.childId}::${s.subjectCode}`,
        childId: s.childId,
        subjectCode: s.subjectCode,
        label: s.subjectName,
        sub: WEEKLY_SUB,
        checked: s.enabled,
      })
      groups.set(s.childId, group)
    }
    weekly = [...groups.values()]
  }
  const rightAway = RIGHT_AWAY.flatMap((r) => {
    const value = prefs[r.key]
    return value === null ? [] : [{ ...r, checked: value }]
  })
  return { weekly, rightAway }
}

export function rowChecked(row: { key: string; checked: boolean }, pending: ReadonlyMap<string, boolean>): boolean {
  return pending.get(row.key) ?? row.checked
}

/**
 * A weekly switch was saved for a child who is not linked to this account. The
 * sentence is the same whatever ended the link, and names the child because
 * their rows are about to leave the screen.
 */
export function weeklyChildUnlinkedNotice(childName: string): string {
  return `${childName} isn't linked to your account, so their weekly emails aren't listed here.`
}

/** Where a failed save is said: on its own row, or on the page when the row is about to go. */
export interface SaveFailure {
  /** The sentence under the switch that failed. */
  row: string | null
  /** The sentence at the top of the screen, which outlives a reload of the rows. */
  notice: string | null
}

/**
 * A weekly save names a child, and the only 404 that route gives is "this child
 * is not linked to you" (one answer for every reason). The child's rows are
 * stale and a reload drops them, so the sentence goes on the page. Every other
 * failure, and any failure of a switch that names no child, stays on its row
 * with the settings screens' own wording.
 */
export function saveFailure(error: unknown, weeklyChildName: string | null): SaveFailure {
  if (weeklyChildName !== null && error instanceof ApiError && error.status === 404) {
    return { row: null, notice: weeklyChildUnlinkedNotice(weeklyChildName) }
  }
  return { row: settingsSaveFailureMessage(error), notice: null }
}
