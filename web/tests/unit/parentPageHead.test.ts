import { readFileSync } from "node:fs"
import { describe, expect, it } from "vitest"

const head = readFileSync("src/portals/parent/screens/shared/ParentPageHead.tsx", "utf8")
const overview = readFileSync("src/portals/parent/screens/ChildOverview.tsx", "utf8")

describe("ParentPageHead", () => {
  it("renders the child switcher in the head", () => {
    expect(head).toContain('from "@/portals/parent/ChildSwitcher"')
    expect(head).toContain("<ChildSwitcher")
  })
  it("keeps the shared head: no back button", () => {
    expect(head).not.toMatch(/ArrowLeft|CaretLeft|back/i)
  })
  it("wraps, so a wide trailing control drops to its own row instead of crushing the title", () => {
    expect(head).toContain("flex flex-wrap items-center")
    expect(head).toContain("flex-[1_1_8rem]")
  })
  it("the child overview head carries it too", () => {
    expect(overview).toContain("<ChildSwitcher")
  })
})

describe("audit script", () => {
  const audit = readFileSync("scripts/audit.mjs", "utf8")
  it("waits for the current Topics heading", () => {
    expect(audit).toContain('waitForText(page, "Topics to work on")')
    expect(audit).not.toContain("What to work on next")
  })
})
