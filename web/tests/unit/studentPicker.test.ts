import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { LinkLineView } from "@/components/scan/LinkLine"
import { StudentPickerList } from "@/components/scan/StudentPicker"
import {
  activeRow,
  choiceFor,
  filterOptions,
  listboxKey,
  noResultCopy,
  orderOptions,
  pickerRows,
  showSearch,
} from "@/lib/marking/studentPickerModel"
import { linkLine } from "@/lib/marking/viewModel"
import type { StudentOption } from "@/lib/markingTypes"

const noop = (): void => undefined
const opt = (name: string, suggested = false, className = "10B"): StudentOption => ({
  studentId: `id-${name.toLowerCase().replace(/\s+/g, "-")}`, displayName: name, className, suggested,
})
const FOUR = [opt("Omar Yusuf"), opt("Yusuf Ali"), opt("Amira Hassan", true), opt("Ahmed Saleh", true)]
const MANY = Array.from({ length: 9 }, (_, i) => opt(`Student ${String.fromCharCode(65 + i)}`))

function list(options: StudentOption[], over: Partial<Parameters<typeof StudentPickerList>[0]> = {}): string {
  return renderToStaticMarkup(
    createElement(StudentPickerList, { options, query: "", active: 0, selectedId: null, onQuery: noop, onActive: noop, onChoose: noop, onClose: noop, ...over }),
  )
}

describe("picker options", () => {
  it("puts suggested students first in the matcher's order, then the rest by name", () => {
    expect(orderOptions(FOUR).map((o) => o.displayName)).toEqual(["Amira Hassan", "Ahmed Saleh", "Omar Yusuf", "Yusuf Ali"])
  })
  it("filters by name, ignoring case and surrounding spaces", () => {
    expect(filterOptions(FOUR, "  AMIR ").map((o) => o.displayName)).toEqual(["Amira Hassan"])
    expect(filterOptions(FOUR, "yusuf").map((o) => o.displayName)).toEqual(["Omar Yusuf", "Yusuf Ali"])
    expect(filterOptions(FOUR, "")).toHaveLength(4)
  })
  it("shows a search field only when there are more than eight students", () => {
    expect(showSearch(MANY.slice(0, 8))).toBe(false)
    expect(showSearch(MANY)).toBe(true)
  })
  it("always ends with Not in this list, even when the search finds no one", () => {
    expect(pickerRows(FOUR, "").at(-1)).toEqual({ kind: "none" })
    expect(pickerRows(FOUR, "zzz")).toEqual([{ kind: "none" }])
  })
  it("sends a student's id, and null for Not in this list", () => {
    const ordered = orderOptions(FOUR)
    const rows = pickerRows(ordered, "")
    expect(choiceFor(rows[0])).toEqual(ordered[0])
    expect(choiceFor(rows.at(-1)!)).toBeNull()
  })
  it("says no one matched, with the query", () => {
    expect(noResultCopy("zzz")).toBe("No one called “zzz” in your classes.")
  })
})

describe("listbox keys", () => {
  it("moves the active row with the arrow keys and stops at the ends", () => {
    expect(listboxKey("ArrowDown", 0, 3)).toEqual({ active: 1 })
    expect(listboxKey("ArrowDown", 2, 3)).toEqual({ active: 2 })
    expect(listboxKey("ArrowUp", 2, 3)).toEqual({ active: 1 })
    expect(listboxKey("ArrowUp", 0, 3)).toEqual({ active: 0 })
    expect(listboxKey("Home", 2, 3)).toEqual({ active: 0 })
    expect(listboxKey("End", 0, 3)).toEqual({ active: 2 })
  })
  it("chooses on Enter and closes on Escape", () => {
    expect(listboxKey("Enter", 1, 3)).toEqual({ active: 1, choose: true })
    expect(listboxKey("Escape", 1, 3)).toEqual({ active: 1, close: true })
  })
  it("leaves every other key to the field", () => {
    expect(listboxKey("a", 1, 3)).toBeNull()
  })
})

describe("StudentPickerList", () => {
  it("is a listbox of options, with suggested students first and tagged Best guess", () => {
    const html = list(orderOptions(FOUR))
    expect(html).toContain('role="listbox"')
    expect(html.match(/role="option"/g)).toHaveLength(5)
    expect(html.match(/Best guess/g)).toHaveLength(2)
    expect(html.indexOf("Amira Hassan")).toBeLessThan(html.indexOf("Omar Yusuf"))
  })
  it("ends with Not in this list", () => {
    const html = list(orderOptions(FOUR))
    expect(html.indexOf("Not in this list")).toBeGreaterThan(html.indexOf("Yusuf Ali"))
  })
  it("has no search field for a small class, and one for a big class", () => {
    expect(list(FOUR)).not.toContain('type="search"')
    expect(list(MANY)).toContain('type="search"')
  })
  it("shows the students and Not in this list for a class of one or two, with no search", () => {
    const html = list([opt("Amira Hassan")])
    expect(html).toContain("Amira Hassan")
    expect(html).toContain("Not in this list")
    expect(html).not.toContain('type="search"')
  })
  it("says no one matched when the search finds no one, and still offers Not in this list", () => {
    const html = list(MANY, { query: "zzz" })
    expect(html).toContain("No one called “zzz” in your classes.")
    expect(html).toContain("Not in this list")
  })
  it("marks the active row for keyboard users and the chosen student", () => {
    const html = list(orderOptions(FOUR), { active: 1, selectedId: "id-ahmed-saleh" })
    expect(html).toMatch(/aria-activedescendant="[^"]+"/)
    expect(html).toMatch(/aria-selected="true"[^>]*>(?:(?!<\/li>).)*Ahmed Saleh/)
  })
  it("pins Not in this list to the foot of a long list so it is always in reach", () => {
    const last = [...list(orderOptions(MANY)).matchAll(/<li[^>]*role="option"[^>]*>/g)].at(-1)?.[0] ?? ""
    expect(last).toContain("sticky")
    expect(last).toContain("bottom-0")
    expect(last).toContain("bg-[var(--picker-bg,var(--color-surface))]")
    const first = [...list(orderOptions(MANY)).matchAll(/<li[^>]*role="option"[^>]*>/g)][0]?.[0] ?? ""
    expect(first).not.toContain("sticky")
  })
  it("replaces the browser's own search clear with a themed one that shows only once there is a query", () => {
    const empty = list(MANY)
    expect(empty).toContain("webkit-search-cancel-button")
    expect(empty).not.toContain('aria-label="Clear search"')
    const typed = list(MANY, { query: "am" })
    expect(typed).toMatch(/<button[^>]*aria-label="Clear search"/)
    expect(typed).toContain("webkit-search-cancel-button")
  })
  it("is never a native select", () => {
    expect(list(MANY)).not.toContain("<select")
    expect(list(FOUR)).not.toContain("<select")
  })
})

describe("LinkLineView", () => {
  it("shows Marked as with a change button", () => {
    const html = renderToStaticMarkup(createElement(LinkLineView, { line: linkLine({ state: "auto", student: { studentId: "s1", displayName: "Amira Hassan" } })!, onAction: noop }))
    expect(html).toContain("Marked as Amira Hassan")
    expect(html).toMatch(/<button[^>]*>change<\/button>/)
  })
  it("shows the hint under a weak match", () => {
    const html = renderToStaticMarkup(createElement(LinkLineView, { line: linkLine({ state: "weak", student: null })!, onAction: noop }))
    expect(html).toContain("Who is this paper for?")
    expect(html).toContain("Our best guess is first.")
  })
  it("announces a problem as an alert and a normal line politely", () => {
    const bad = renderToStaticMarkup(createElement(LinkLineView, { line: linkLine({ state: "confirmed", student: null }, { kind: "save_failed" })!, onAction: noop }))
    expect(bad).toContain('role="alert"')
    expect(bad).toContain("We couldn’t save that. Try again.")
  })
})

describe("activeRow", () => {
  const ROSTER = [opt("Amira Hassan"), opt("Omar Yusuf")]

  it("starts on the chosen student once the roster has arrived, not on the first row", () => {
    expect(activeRow(null, [], "id-omar-yusuf")).toBe(0)
    expect(activeRow(null, ROSTER, "id-omar-yusuf")).toBe(1)
  })

  it("starts on the first row when nobody is chosen or the chosen student is not listed", () => {
    expect(activeRow(null, ROSTER, null)).toBe(0)
    expect(activeRow(null, ROSTER, "id-gone")).toBe(0)
  })

  it("keeps the row the teacher moved to, or the search reset to", () => {
    expect(activeRow(0, ROSTER, "id-omar-yusuf")).toBe(0)
    expect(activeRow(2, ROSTER, "id-omar-yusuf")).toBe(2)
  })
})
