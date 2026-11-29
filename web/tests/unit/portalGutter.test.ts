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

  it("themes the page scrollbar: track equals the canvas, thumb is a token mix, both themes via the tokens", () => {
    const css = read("index.css")
    expect(css).toMatch(
      /\nhtml\s*\{\s*scrollbar-color:\s*color-mix\([^;]*var\(--md-on-surface-variant\)[^;]*\)\s+var\(--md-surface\)/,
    )
    expect(css).toMatch(
      /html:where\(:has\(\[data-portal-shell\]\)\)\s*\{[^}]*scrollbar-color:\s*color-mix\([^;]*var\(--md-on-surface-variant\)[^;]*\)\s+var\(--md-surface-container\)/,
    )
    // The tokens flip with `:root[data-theme="dark"]`, so no theme-specific scrollbar rule is needed.
    expect(css).toMatch(/:root\[data-theme="dark"\]\s*\{[^}]*--md-surface:/)
  })

  it("keeps scroll regions off the page track: no inherited track colour, and .lm-scroll hands its webkit styling back with scrollbar-color: auto", () => {
    const css = read("index.css")
    // Without these the page's scrollbar-color inherits into the rail and drops its webkit styling (arrows, wrong track).
    expect(css).toMatch(/:where\(body, body \*\)\s*\{\s*scrollbar-color:\s*color-mix\([^;]*\)\s+transparent;/)
    expect(css).toMatch(/\n\.lm-scroll\s*\{\s*scrollbar-color:\s*auto;/)
  })
})
