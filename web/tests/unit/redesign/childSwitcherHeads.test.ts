import { readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"

/*
 * Task 3 fix round: the child switcher lives in every child page's head, in every
 * state, and nowhere else (the shell bar and rail carry no copy, so it never jumps
 * between rail and head).
 */

type Kids = { children: { childId: string; displayName: string }[] }
const mocks = vi.hoisted(() => ({
  kids: { data: undefined, isPending: false } as { data?: Kids; isPending: boolean },
  overview: { status: "pending", fetchStatus: "fetching", data: undefined, error: null, refetch: () => {} } as Record<string, unknown>,
}))
vi.mock("@/lib/hooks/useParentApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/hooks/useParentApi")>()),
  useChildren: () => mocks.kids,
  useChildOverview: () => mocks.overview,
}))

import { ChildOverview } from "@/portals/parent/screens/ChildOverview"
import { ChildScope } from "@/portals/parent/screens/tutoring/ChildTutoring"
import { parentRoute } from "@/portals/parent"
import * as shellModel from "@/portals/parent/shellModel"

const SRC = join(fileURLToPath(new URL("../../../", import.meta.url)), "src")
const read = (p: string) => readFileSync(join(SRC, p), "utf8")
const KIDS = [
  { childId: "c1", displayName: "Amira" },
  { childId: "c2", displayName: "Omar" },
]
const count = (html: string, needle: string) => html.split(needle).length - 1

function renderAt(path: string, routePath: string, element: ReturnType<typeof createElement>): string {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      { initialEntries: [path] },
      createElement(Routes, null, createElement(Route, { path: routePath, element })),
    ),
  )
}

beforeEach(() => {
  mocks.kids = { data: { children: KIDS }, isPending: false }
})

describe("child overview switcher is outside the query state", () => {
  it("shows while the overview loads", () => {
    mocks.overview = { status: "pending", fetchStatus: "fetching", data: undefined, error: null, refetch: () => {} }
    const out = renderAt("/parent/children/c1", "/parent/children/:childId", createElement(ChildOverview))
    expect(count(out, "data-child-switcher")).toBe(1)
  })
  it("shows when the overview fails to load, so the other child is one tap away", () => {
    mocks.overview = { status: "error", fetchStatus: "idle", data: undefined, error: new Error("boom"), refetch: () => {} }
    const out = renderAt("/parent/children/c1", "/parent/children/:childId", createElement(ChildOverview))
    expect(out).toContain("We couldn")
    expect(count(out, "data-child-switcher")).toBe(1)
  })
  it("does not repeat the name next to the child's own h1: the pill is the switch affordance, the name stays for screen readers", () => {
    mocks.overview = { status: "pending", fetchStatus: "fetching", data: undefined, error: null, refetch: () => {} }
    const out = renderAt("/parent/children/c1", "/parent/children/:childId", createElement(ChildOverview))
    expect(out).toMatch(/<span class="sr-only">Amira<\/span>/)
    expect(out).toContain('role="combobox"')
  })
})

describe("tutoring routes carry the switcher in their head", () => {
  const scope = () =>
    renderAt(
      "/parent/children/c1/tutoring",
      "/parent/children/:childId/tutoring",
      createElement(ChildScope, { childId: "c1", srHeading: "Tutoring", children: () => createElement("p", null, "body") }),
    )
  it("exactly one when the child is linked", () => {
    const out = scope()
    expect(count(out, "data-child-switcher")).toBe(1)
    expect(out).toContain("body")
  })
  it("a placeholder holds the head while the list loads", () => {
    mocks.kids = { data: undefined, isPending: true }
    expect(scope()).toContain("data-child-head")
  })
  it("M9: when the children list fails there is no switcher, and the page offers Try again and a Your children way out", () => {
    mocks.kids = { status: "error", fetchStatus: "idle", data: undefined, isPending: false, error: new Error("boom"), refetch: () => {} } as unknown as typeof mocks.kids
    const out = scope()
    expect(count(out, "data-child-switcher")).toBe(0)
    expect(out).toContain("We couldn&#x27;t load your children")
    expect(out).toContain("Try again")
    expect(out).toContain("Your children")
    expect(out).not.toContain(">body<")
  })
  it("none for a child who is not linked", () => {
    const out = renderAt(
      "/parent/children/zzz/tutoring",
      "/parent/children/:childId/tutoring",
      createElement(ChildScope, { childId: "zzz", srHeading: "Tutoring", children: () => createElement("p", null, "body") }),
    )
    expect(count(out, "data-child-switcher")).toBe(0)
  })
})

describe("the shell carries no child switcher", () => {
  it("neither the rail nor the bar renders one, and the route predicate is gone", () => {
    const shell = read("portals/parent/shell.tsx")
    expect(shell).not.toContain("ChildSwitcher")
    expect(shell).not.toContain("headOwnsSwitcher")
    expect("headOwnsSwitcher" in shellModel).toBe(false)
  })
  it("the top bar no longer keys its title off a pill in the bar", () => {
    expect(read("components/shell/ShellTopBar.tsx")).not.toContain("data-child-switcher")
  })
})

describe("every child route is accounted for in the route table", () => {
  /**
   * Where each child route's head gets its switcher; a new child route must be added here or this test goes red.
   * `"none"` marks a route whose screen has no head: the paper result is develop's single `ChildPaperResult`
   * (shared body with the student page), reached from the subject page and carrying the shell's "Your children"
   * crumb; a switch there would only land on the other child's overview.
   */
  const HEAD: Record<string, string> = {
    "children/:childId": "portals/parent/screens/ChildOverview.tsx",
    "children/:childId/subjects/:code": "portals/parent/screens/SubjectDetail.tsx",
    "children/:childId/topics": "portals/parent/screens/Weaknesses.tsx",
    "children/:childId/weaknesses": "redirect",
    "children/:childId/tutoring": "portals/parent/screens/tutoring/ChildTutoring.tsx",
    "children/:childId/sessions/:bookingId": "portals/parent/screens/tutoring/ParentSessionDetail.tsx",
    "children/:childId/tutor-access": "portals/parent/screens/tutoring/ChildTutorAccess.tsx",
    "children/:childId/papers/:attemptId": "none",
    "children/:childId/billing": "portals/billing/ParentBilling.tsx",
    "children/:childId/billing/plans": "portals/billing/PlansScreen.tsx",
  }
  const childRoutes = (parentRoute.children ?? []).map((r) => r.path ?? "").filter((p) => p.startsWith("children/:childId"))
  it("the table lists exactly the mounted child routes", () => {
    expect([...childRoutes].sort()).toEqual(Object.keys(HEAD).sort())
  })
  it("each screen renders the switcher through ParentPageHead, ChildScope or its own head", () => {
    for (const [route, file] of Object.entries(HEAD)) {
      if (file === "redirect" || file === "none") continue
      const source = read(file.replace(/^\//, ""))
      const viaHead = /<ParentPageHead\b/.test(source) || /<ChildSwitcher\b/.test(source) || /<ChildScope\b/.test(source)
      expect(viaHead, `${route} (${file}) has no head switcher`).toBe(true)
    }
    const scope = read("portals/parent/screens/tutoring/ChildTutoring.tsx")
    expect(scope).toContain("<ChildSwitcher")
    expect(read("portals/parent/screens/shared/ParentPageHead.tsx")).toContain("<ChildSwitcher")
  })
})
