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

  it("adds no clearance of its own: the shell's <main> pads for the tab bar", () => {
    expect(PHONE_PAGE_HEIGHT).not.toMatch(/\bmb-/)
  })

  it("fills the viewport under the web <main> (bar + inset + 36px, below 48px of chrome) and under the native one", () => {
    expect(PHONE_PAGE_HEIGHT).toContain(
      "max-sidebar:min-h-[calc(100dvh-var(--bottom-nav-height)-env(safe-area-inset-bottom)-84px)]",
    )
    expect(PHONE_PAGE_HEIGHT).toContain("native:min-h-[calc(100dvh-128px-env(safe-area-inset-bottom))]")
  })

  it("keeps the native height off the web tab-bar token, which the native frame does not pad", () => {
    const native = PHONE_PAGE_HEIGHT.split(" ").find((c) => c.startsWith("native:min-h-")) ?? ""
    expect(native).not.toContain("--bottom-nav-height")
  })

  it("PagesReview's footer leaves the home-indicator inset to the shell's <main>", () => {
    const footer = read("PagesReview.tsx").match(/className="(grid gap-2 bg-surface[^"]*)"/)?.[1] ?? ""
    expect(footer).toContain("pb-")
    expect(footer).not.toContain("safe-area-inset-bottom")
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
