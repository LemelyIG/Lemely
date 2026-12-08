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

  it("styles every scrollbar, the page's included, with the webkit rules: slim outline thumb, no track, no buttons", () => {
    const css = read("index.css")
    expect(css).toMatch(/\n::-webkit-scrollbar\s*\{\s*width:\s*10px;\s*height:\s*10px;/)
    expect(css).toMatch(/\n::-webkit-scrollbar-thumb\s*\{\s*background:\s*var\(--md-outline\);/)
    expect(css).toMatch(/::-webkit-scrollbar-track,\s*::-webkit-scrollbar-corner\s*\{\s*background:\s*transparent;/)
    // Without this the page falls back to the classic bar with up and down arrow buttons.
    expect(css).toMatch(/\n::-webkit-scrollbar-button\s*\{\s*display:\s*none;/)
    expect(css).not.toMatch(/\.lm-scroll::-webkit-scrollbar/)
  })
  it("sets scrollbar-color only inside the Firefox @supports block (it would disable the webkit rules in Chromium)", () => {
    const css = read("index.css")
    const open = css.indexOf("@supports not selector(::-webkit-scrollbar) {")
    expect(open).toBeGreaterThan(-1)
    // The block ends where its braces balance.
    let depth = 0
    let end = open
    for (let i = css.indexOf("{", open); i < css.length; i++) {
      if (css[i] === "{") depth++
      if (css[i] === "}" && --depth === 0) {
        end = i
        break
      }
    }
    const block = css.slice(open, end)
    const outside = css.slice(0, open) + css.slice(end)
    expect(outside).not.toMatch(/(^|[;{\s])scrollbar-color\s*:/)
    expect(outside).not.toMatch(/(^|[;{\s])scrollbar-width\s*:/)
    expect(block).toMatch(/html\s*\{\s*scrollbar-color:\s*color-mix\([^;]*var\(--md-on-surface-variant\)[^;]*\)\s+var\(--md-surface\);/)
    expect(block).toMatch(/html:where\(:has\(\[data-portal-shell\]\)\)\s*\{\s*scrollbar-color:[^;]*var\(--md-surface-container\);/)
    expect(block).toMatch(/:where\(body, body \*\)\s*\{\s*scrollbar-color:[^;]*\s+transparent;/)
    // The tokens flip with `:root[data-theme="dark"]`, so no theme-specific scrollbar rule is needed.
    expect(css).toMatch(/:root\[data-theme="dark"\]\s*\{[^}]*--md-surface:/)
  })
})
