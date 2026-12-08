import { readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { describe, expect, it } from "vitest"

import { BOTTOM_NAV_HEIGHT, SIDEBAR_BREAKPOINT, SIDEBAR_WIDTH } from "@/components/ui/nav-shells"
import { stripComments } from "./support/jsxSource"

/*
 * Packet B3 (Task 4) · the shell primitives' retrofit. `nav-shells.tsx`'s own
 * header used to say the route wiring was future work ("stays in the kit
 * unused for now") — this pins that it no longer is: `NavShellItem` wires
 * through react-router's `Link`, and every portal's chrome actually mounts
 * `BottomNav`/`SidebarNav` rather than a bespoke copy.
 */

const SRC = fileURLToPath(new URL("../../src/", import.meta.url))

function read(relPath: string): string {
  return readFileSync(join(SRC, relPath), "utf8")
}

describe("sidebar/bottom-nav constants agree with index.css", () => {
  it("SIDEBAR_WIDTH is 252", () => {
    expect(SIDEBAR_WIDTH).toBe(252)
  })

  it("SIDEBAR_BREAKPOINT is 820", () => {
    expect(SIDEBAR_BREAKPOINT).toBe(820)
  })

  it("BOTTOM_NAV_HEIGHT is 63 (the bar as it renders: 62px of tab plus its 1px border)", () => {
    expect(BOTTOM_NAV_HEIGHT).toBe(63)
  })

  it("--bottom-nav-height in index.css is BOTTOM_NAV_HEIGHT", () => {
    expect(read("index.css")).toContain(`--bottom-nav-height: ${BOTTOM_NAV_HEIGHT}px;`)
  })
})

describe("<main> clears the tab bar below the sidebar width", () => {
  const css = read("index.css")

  it("pb-bottom-nav is an @utility, so the max-sidebar: variant on it is built", () => {
    // A plain `.pb-bottom-nav` class matched no variant: `<main>` kept 36px under a 63px bar.
    expect(css).toMatch(/@utility pb-bottom-nav \{/)
    expect(css).not.toMatch(/^\.pb-bottom-nav\s*\{/m)
  })

  it("it stacks the bar, the home-indicator inset and the 36px every other width keeps", () => {
    const block = /@utility pb-bottom-nav \{([^}]*)\}/.exec(css)?.[1] ?? ""
    expect(block).toContain("var(--bottom-nav-height)")
    expect(block).toContain("env(safe-area-inset-bottom)")
    expect(block).toContain("var(--spacing) * 9")
  })

  it("PortalShell's <main> applies it below the sidebar width", () => {
    expect(read("components/shell/PortalShell.tsx")).toContain("max-sidebar:pb-bottom-nav")
  })
})

describe("nav-shells.tsx wires NavShellItem through react-router", () => {
  const source = stripComments(read("components/ui/nav-shells.tsx"))

  it("imports the router Link (one stable element so focus survives an active-state change)", () => {
    expect(source).toMatch(/import\s*\{[^}]*\bLink\b[^}]*\}\s*from\s*"react-router-dom"/)
  })

  it("passes viewTransition on the router-wired link", () => {
    expect(source).toContain("viewTransition")
  })

  it("no longer describes the wiring as pending", () => {
    expect(read("components/ui/nav-shells.tsx")).not.toContain("stays in the kit unused")
  })
})

describe("every portal shell imports SidebarNav", () => {
  // Student and teacher render ShellSidebar through PortalShell (portal shell spec).
  const PORTALS = ["portals/admin/index.tsx"]

  it.each(PORTALS)("%s imports SidebarNav", (file) => {
    const source = read(file)
    expect(source).toMatch(/import\s*\{[^}]*\bSidebarNav\b[^}]*\}\s*from\s*"@\/components\/ui\/nav-shells"/)
  })
})

describe("student and teacher render the shared shell sidebar", () => {
  it("teacher/index.tsx imports from components/shell", () => {
    expect(read("portals/teacher/index.tsx")).toMatch(/from\s+"@\/components\/shell\//)
  })

  it("student/shell.tsx imports from components/shell", () =>
    expect(read("portals/student/shell.tsx")).toMatch(/from\s+"@\/components\/shell\//))

  it("ShellNavList renders its rows through nav-shells' NavShellLink", () => {
    const source = stripComments(read("components/shell/ShellNavList.tsx"))
    expect(source).toMatch(/import\s*\{[^}]*\bNavShellLink\b[^}]*\}\s*from\s*"@\/components\/ui\/nav-shells"/)
  })

  it("ShellSidebar is one nav landmark", () => {
    const source = stripComments(read("components/shell/ShellSidebar.tsx"))
    expect(source.match(/<nav\b/g)).toHaveLength(1)
    expect(source).toContain("aria-label={navLabel}")
  })
})

describe("student and teacher shells mount BottomNav with the five labels in order", () => {
  it("student/shell.tsx passes its five tabs (no More cell) to PortalShell in order", () => {
    const source = stripComments(read("portals/student/shell.tsx"))
    expect(source).toMatch(/<PortalShell\b/)
    expect(source).toMatch(/"Home"[\s\S]*"Practice"[\s\S]*"Scan a paper"[\s\S]*"Plan"[\s\S]*"Me"/)
  })

  it("PortalShell mounts BottomNav and appends More after the portal's tabs", () => {
    const source = stripComments(read("components/shell/PortalShell.tsx"))
    expect(source).toMatch(/import\s*\{[^}]*\bBottomNav\b[^}]*\}\s*from\s*"@\/components\/ui\/nav-shells"/)
    expect(source).toMatch(/\.\.\.bottomTabs[\s\S]*"More"/)
  })

  it("teacher/index.tsx passes its four tabs to PortalShell in order", () => {
    const source = stripComments(read("portals/teacher/index.tsx"))
    expect(source).toMatch(/<PortalShell\b/)
    expect(source).toMatch(/"Overview"[\s\S]*"Papers"[\s\S]*"Review"[\s\S]*"Classes"/)
  })

  it("teacher/index.tsx feeds the Papers section into the tabs, the title level and the sidebar row", () => {
    const source = stripComments(read("portals/teacher/index.tsx"))
    // Each tab takes its forced lit state from teacherTabActive, and the layout takes its level from teacherTitleLevel.
    expect(source).toMatch(/active:\s*teacherTabActive\(tab\.id,\s*location\.pathname\)/)
    expect(source).toMatch(
      /const level = teacherTitleLevel\(\s*pagePath,\s*TEACHER_BOTTOM_TABS\.map\(\(tab\) => tab\.to\),\s*singleClass,?\s*\)/,
    )
    // The root treatment follows the class list: exactly one class, read off the query TeacherLayout already holds.
    expect(source).toMatch(/const singleClass = hasSingleClass\(classesQuery\.data\?\.classes\)/)
    // A Papers tap on the landing scrolls; from the console, an exam or a multi-class listing it pops back.
    expect(source).toMatch(/isRoot:\s*tab\.id === "papers" \? \(path: string\) => isPapersLanding\(path, singleClass\) : undefined/)
    // With no history the back arrow falls back to Papers on a Papers page.
    expect(source).toMatch(/backFallback:\s*teacherBackFallback\(pagePath\)/)
    // The sidebar's Papers row lights for the same pages.
    expect(source).toMatch(/item\.to === "\/teacher\/papers"\s*\?\s*isPapersSection\(location\.pathname\)/)
  })
})
