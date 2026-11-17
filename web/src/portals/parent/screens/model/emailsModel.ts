/*
 * L11 · the Emails settings screen's decisions. Right-away rows exist only
 * for alerts the backend actually sends to a parent: today that is
 * `atRiskAlert` (see "Needs user decision" 3 in the L11 plan before adding
 * `gradeReady` or `announcement`).
 */
import type { NotificationPreferences, NotificationPrefKey } from "@/lib/notificationPrefs"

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
