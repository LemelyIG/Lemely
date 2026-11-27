import { readFileSync } from "node:fs"
import { describe, expect, it } from "vitest"
import { headOwnsSwitcher } from "@/portals/parent/shellModel"

const head = readFileSync("src/portals/parent/screens/shared/ParentPageHead.tsx", "utf8")
const overview = readFileSync("src/portals/parent/screens/ChildOverview.tsx", "utf8")
const shell = readFileSync("src/portals/parent/shell.tsx", "utf8")

describe("ParentPageHead", () => {
  it("renders the child switcher in the head", () => {
    expect(head).toContain('from "@/portals/parent/ChildSwitcher"')
    expect(head).toContain("<ChildSwitcher")
  })
  it("keeps the shared head: no back button", () => {
    expect(head).not.toMatch(/ArrowLeft|CaretLeft|back/i)
  })
  it("the child overview head carries it too", () => {
    expect(overview).toContain("<ChildSwitcher")
  })
})

describe("the shell does not show a second switcher where the head has one", () => {
  const C = "11111111-1111-1111-1111-111111111111"
  it("head-owned routes are the overview, subjects and topics", () => {
    expect(headOwnsSwitcher(`/parent/children/${C}`)).toBe(true)
    expect(headOwnsSwitcher(`/parent/children/${C}/`)).toBe(true)
    expect(headOwnsSwitcher(`/parent/children/${C}/subjects/0625`)).toBe(true)
    expect(headOwnsSwitcher(`/parent/children/${C}/topics`)).toBe(true)
    expect(headOwnsSwitcher(`/parent/children/${C}/weaknesses`)).toBe(true)
  })
  it("routes with their own heads keep the shell switcher; non-child routes have none", () => {
    expect(headOwnsSwitcher(`/parent/children/${C}/tutoring`)).toBe(false)
    expect(headOwnsSwitcher(`/parent/children/${C}/tutor-access`)).toBe(false)
    expect(headOwnsSwitcher(`/parent/emails`)).toBe(false)
  })
  it("the shell consults it for both its rail and bar copies", () => {
    expect(shell).toContain("headOwnsSwitcher(path)")
  })
})

describe("audit script", () => {
  const audit = readFileSync("scripts/audit.mjs", "utf8")
  it("waits for the current Topics heading", () => {
    expect(audit).toContain('waitForText(page, "Topics to work on")')
    expect(audit).not.toContain("What to work on next")
  })
})
