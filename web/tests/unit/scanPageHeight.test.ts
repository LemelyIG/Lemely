import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { PAGE_HEIGHT, PHONE_PAGE_HEIGHT } from "@/components/scan/styles"

const read = (name: string) => readFileSync(join(import.meta.dirname, "..", "..", "src", "components", "scan", name), "utf8")

describe("full-page scan screens keep clear of the tab bar", () => {
  it("subtracts the tab bar and the shell's own chrome on a phone", () => {
    expect(PHONE_PAGE_HEIGHT).toContain("var(--bottom-nav-height)")
    expect(PHONE_PAGE_HEIGHT).toContain("env(safe-area-inset-bottom)")
    expect(PAGE_HEIGHT).toContain(PHONE_PAGE_HEIGHT)
    expect(PAGE_HEIGHT).toContain("tablet:min-h-0")
  })

  it("keeps its own 40px of clearance under a page taller than the minimum, except in the native frame", () => {
    expect(PHONE_PAGE_HEIGHT).toContain("max-sidebar:mb-[calc(40px+env(safe-area-inset-bottom))]")
    expect(PHONE_PAGE_HEIGHT).toContain("native:mb-0")
  })

  it.each(["CheckPaper.tsx", "MarkingStates.tsx", "SharedFile.tsx"])("%s uses the shared height", (file) => {
    const src = read(file)
    expect(src).toContain("PAGE_HEIGHT")
    expect(src).not.toMatch(/className="[^"]*\bmin-h-dvh\b/)
  })

  it("PagesReview uses the phone height", () => {
    const src = read("PagesReview.tsx")
    expect(src).toContain("PHONE_PAGE_HEIGHT")
    expect(src).not.toMatch(/className="[^"]*\bmin-h-dvh\b/)
  })
})
