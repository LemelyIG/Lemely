import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"

const SRC = join(__dirname, "..", "..", "src")
const read = (p: string) => readFileSync(join(SRC, p), "utf8")

describe("scrollbar gutter canvas", () => {
  it("is keyed to the shell's own marker, not to every data-portal root", () => {
    const css = read("index.css")
    expect(css).toMatch(/html:where\(:has\(\[data-portal-shell\]\)\)\s*\{\s*background:\s*var\(--md-surface-container\)/)
    expect(css).not.toMatch(/html:where\(:has\(\[data-portal\]\)\)/)
  })
  it("marks only the surface-container shell root", () => {
    expect(read("components/shell/PortalShell.tsx")).toMatch(/data-portal-shell=""[^>]*bg-surface-container/)
  })
  it("leaves the bg-surface roots (teacher layout, auth frame) unmarked", () => {
    expect(read("portals/admin/index.tsx")).not.toMatch(/data-portal-shell/)
    expect(read("portals/auth/Login.tsx")).not.toMatch(/data-portal-shell/)
  })
})
