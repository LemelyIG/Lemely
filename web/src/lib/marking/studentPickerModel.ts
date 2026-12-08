import type { StudentOption } from "@/lib/markingTypes"
import { PICKER_COPY } from "./linkCopy"

/** A search field appears when there are more students than this. */
export const SEARCH_ABOVE = 8

export type PickerRow = { kind: "student"; option: StudentOption } | { kind: "none" }

/** Suggested students first, in the matcher's order, then everyone else by name. */
export function orderOptions(options: readonly StudentOption[]): StudentOption[] {
  const suggested = options.filter((o) => o.suggested)
  const rest = options.filter((o) => !o.suggested).sort((a, b) => a.displayName.localeCompare(b.displayName))
  return [...suggested, ...rest]
}

/** Students whose name contains the query, ignoring case and surrounding spaces. */
export function filterOptions(options: readonly StudentOption[], query: string): StudentOption[] {
  const q = query.trim().toLowerCase()
  return q === "" ? [...options] : options.filter((o) => o.displayName.toLowerCase().includes(q))
}

export function showSearch(options: readonly StudentOption[]): boolean {
  return options.length > SEARCH_ABOVE
}

/** The rows shown for a query: the matching students, then "Not in this list", which is always last. */
export function pickerRows(options: readonly StudentOption[], query: string): PickerRow[] {
  return [...filterOptions(options, query).map((option): PickerRow => ({ kind: "student", option })), { kind: "none" }]
}

/** What choosing a row sends: the student, or null for "Not in this list". */
export function choiceFor(row: PickerRow): StudentOption | null {
  return row.kind === "student" ? row.option : null
}

export function noResultCopy(query: string): string {
  return PICKER_COPY.noResult(query.trim())
}

export interface ListKey {
  active: number
  choose?: boolean
  close?: boolean
}

/** What a key does in the list: move the active row, choose it, or close. Null leaves the key to the field. */
export function listboxKey(key: string, active: number, count: number): ListKey | null {
  const last = Math.max(0, count - 1)
  switch (key) {
    case "ArrowDown":
      return { active: Math.min(last, active + 1) }
    case "ArrowUp":
      return { active: Math.max(0, active - 1) }
    case "Home":
      return { active: 0 }
    case "End":
      return { active: last }
    case "Enter":
      return { active, choose: true }
    case "Escape":
      return { active, close: true }
    default:
      return null
  }
}

/**
 * The row the picker highlights. Until the teacher moves (arrow keys, hover, a search), it is the chosen student,
 * found in the roster as it stands now: the roster may arrive after the picker opens.
 */
export function activeRow(moved: number | null, options: readonly StudentOption[], selectedId: string | null | undefined): number {
  return moved ?? Math.max(0, options.findIndex((o) => o.studentId === selectedId))
}
