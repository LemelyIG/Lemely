import { describe, expect, it } from "vitest"
import fs from "node:fs"
import path from "node:path"

import { appRoutes, flattenRoutes } from "@/routes"
import { portalPathForRole } from "@/lib/auth/RequireAuth"
import { platformAdminRoute, schoolAdminRoute } from "@/portals/admin"
import { platformNavItems, resolveAdminTrail, schoolNavItems } from "@/portals/admin/data"

/*
 * P4.7 · the two admin lanes, and the role split that made them necessary.
 *
 * This file exists for one class of fact, and it is the class `marketing.test.ts`
 * was written for: **which role can reach which subtree**. A guard around the
 * wrong subtree passes typecheck, passes lint, passes the design hook, and
 * renders perfectly for whoever it happens to admit. Nothing else in this suite
 * can see it.
 *
 * The specific thing being pinned here is a role *removal*, which is rarer and
 * more fragile than an addition. `platform_admin` was in `TEACHER_ROLES` for the
 * whole build. It looked harmless: the API admits the role on every
 * `/api/teacher/*` route, so the guard was not wrong about permissions. It was
 * wrong about data. Every service behind those routes returns **empty** for a
 * platform admin on purpose ("no super-role bypass", D1.6/D1.10, stated in
 * `class_repo.py`, `review.py`, `teacher.py` and `at_risk_repo.py`), so the
 * console they landed in could only ever have been blank — and a permanently
 * blank console is indistinguishable on screen from a broken one.
 *
 * Putting them back would therefore not fail anything. It would just quietly
 * restore a dead end. Hence the assertion below that names the role and the
 * list, in both directions.
 */

/** Walk a route element tree looking for a component by display name.
 *
 * Same helper as `marketing.test.ts` and `notFoundFallback.test.ts`, and for
 * the same reason: guards are React elements, so this is the only honest way to
 * ask what gates a route without rendering it. */
function containsComponent(node: unknown, name: string): boolean {
  if (!node || typeof node !== "object") return false
  if (Array.isArray(node)) return node.some((n) => containsComponent(n, name))
  const el = node as { type?: unknown; props?: { children?: unknown } }
  const type = el.type as { name?: string; displayName?: string } | undefined
  if (type && (type.name === name || type.displayName === name)) return true
  return containsComponent(el.props?.children, name)
}

/** The `allowedRoles` a route's `RequireAuth` carries, or null if it has none. */
function allowedRolesOf(node: unknown): readonly string[] | null {
  if (!node || typeof node !== "object") return null
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = allowedRolesOf(child)
      if (found) return found
    }
    return null
  }
  const el = node as {
    type?: { name?: string; displayName?: string }
    props?: { allowedRoles?: readonly string[]; children?: unknown }
  }
  if (el.type?.name === "RequireAuth" || el.type?.displayName === "RequireAuth") {
    return el.props?.allowedRoles ?? null
  }
  return allowedRolesOf(el.props?.children)
}

const routesSource = fs.readFileSync(path.resolve(__dirname, "../../src/routes.tsx"), "utf8")
const topLevelRoutes = flattenRoutes(appRoutes)

describe("the admin lanes are mounted and guarded — P4.7", () => {
  it.each([
    ["school", ["school_admin"]],
    ["platform", ["platform_admin"]],
  ])("gates /%s to exactly %j", (portal, expected) => {
    const route = topLevelRoutes.find((r) => r.path === portal)
    expect(route, `/${portal} is not mounted`).toBeDefined()
    expect(containsComponent(route!.element, "RequireAuth")).toBe(true)
    expect(allowedRolesOf(route!.element)).toEqual(expected)
  })

  /*
   * The inverse of the above, and the assertion that would fail if someone
   * "simplified" the two lanes back into one guard admitting both roles. They
   * read different APIs gated to different roles; a shared guard would put each
   * role in front of screens whose every request 403s.
   */
  it("does not let either admin role into the other's lane", () => {
    const school = allowedRolesOf(topLevelRoutes.find((r) => r.path === "school")!.element)
    const platform = allowedRolesOf(topLevelRoutes.find((r) => r.path === "platform")!.element)
    expect(school).not.toContain("platform_admin")
    expect(platform).not.toContain("school_admin")
  })

  it("mounts both lanes at the top level, not inside another portal", () => {
    expect(topLevelRoutes.map((r) => r.path)).toEqual(
      expect.arrayContaining(["school", "platform"]),
    )
    expect(schoolAdminRoute.path).toBe("school")
    expect(platformAdminRoute.path).toBe("platform")
  })
})

/*
 * Task 22 (D7.8) — the Schools screen closes spec §1.1's missing first link,
 * so it matters more than usual here that the guard actually sits over it.
 * `/platform/schools` carries no `RequireAuth` of its own: it is a plain
 * child of `platformAdminRoute`, guarded only because `routes.tsx` wraps
 * `platformAdminRoute.element` — the `<AdminLayout>` every child renders
 * inside of, via `<Outlet />` — in `RequireAuth allowedRoles={
 * PLATFORM_ADMIN_ROLES}`. So the two things worth pinning are not "does
 * `/platform/schools` have a guard" (it has none to find) but "is the route
 * actually registered under the subtree that guard covers" and "does that
 * guard's role list still read exactly as expected" — which is exactly the
 * one-directional-assertion trap this file's own opening comment names: a
 * screen added to the wrong lane, or added unguarded at the top level, would
 * still typecheck, still lint, and still render perfectly for a
 * platform_admin. Only a test that also checks the other four roles catches it.
 */
describe("Task 22 · /platform/schools is registered under the guarded platform subtree", () => {
  it("registers a schools child route on platformAdminRoute, not schoolAdminRoute", () => {
    expect(
      platformAdminRoute.children?.some((route) => route.path === "schools"),
      "/platform/schools is not a child of platformAdminRoute",
    ).toBe(true)
    expect(
      schoolAdminRoute.children?.some((route) => route.path === "schools"),
      "a schools route leaked into schoolAdminRoute, the wrong lane",
    ).toBe(false)
  })

  it("reaches platform_admin", () => {
    const platform = allowedRolesOf(topLevelRoutes.find((r) => r.path === "platform")!.element)
    expect(platform).toContain("platform_admin")
  })

  it("does not reach the other four roles", () => {
    const platform = allowedRolesOf(topLevelRoutes.find((r) => r.path === "platform")!.element)
    for (const role of ["student", "parent", "teacher", "school_admin"]) {
      expect(platform, `platform_admin's guard must not admit ${role}`).not.toContain(role)
    }
  })
})

/*
 * T28 · the tutoring screens X-04..X-07 are children of the guarded platform
 * subtree and of no other lane: registered under `platformAdminRoute`, absent
 * from `schoolAdminRoute`, each with its own title, and reachable by exactly
 * the one role the subtree's guard admits.
 */
describe("T28 · the tutoring screens sit under the guarded platform subtree", () => {
  const PATHS = ["tutors", "tutors/:tutorId", "moderation", "reports", "reports/:reportId"]

  it.each(PATHS)("registers %s on platformAdminRoute", (child) => {
    expect(platformAdminRoute.children?.some((route) => route.path === child), `/platform/${child}`).toBe(true)
  })

  it.each(PATHS)("does not register %s on schoolAdminRoute", (child) => {
    expect(schoolAdminRoute.children?.some((route) => route.path === child), `/school/${child}`).toBe(false)
  })

  it("gives every platform child its own title", () => {
    const titles = (platformAdminRoute.children ?? []).map((route) => (route.handle as { title?: string } | undefined)?.title)
    expect(titles.every((title) => typeof title === "string" && title.length > 0)).toBe(true)
    expect(new Set(titles).size).toBe(titles.length)
  })

  it("reaches platform_admin and none of the other four roles", () => {
    const platform = allowedRolesOf(topLevelRoutes.find((r) => r.path === "platform")!.element)
    expect(platform).toEqual(["platform_admin"])
  })

  it("lists Tutors, Moderation and Reports in the platform navigation, and not in the school one", () => {
    expect(platformNavItems.map((item) => item.to)).toEqual(
      expect.arrayContaining(["/platform/tutors", "/platform/moderation", "/platform/reports"]),
    )
    expect(schoolNavItems.map((item) => item.to)).not.toContain("/platform/tutors")
  })

  it("trails a tutor application and a report back to their list", () => {
    expect(resolveAdminTrail("/platform/tutors/abc", "platform")).toEqual([
      { label: "Console", to: "/platform" },
      { label: "Tutors", to: "/platform/tutors" },
      { label: "Application" },
    ])
    expect(resolveAdminTrail("/platform/reports/abc", "platform").at(-1)).toEqual({ label: "Report" })
    expect(resolveAdminTrail("/platform/tutors", "platform")).toEqual([
      { label: "Console", to: "/platform" },
      { label: "Tutors" },
    ])
  })

  it("puts Billing in the platform navigation and trails its areas", () => {
    expect(platformNavItems.map((item) => item.to)).toContain("/platform/billing")
    expect(resolveAdminTrail("/platform/billing/catalogue", "platform")).toEqual([
      { label: "Console", to: "/platform" },
      { label: "Billing", to: "/platform/billing" },
      { label: "Catalogue" },
    ])
    expect(resolveAdminTrail("/platform/billing", "platform")).toEqual([
      { label: "Console", to: "/platform" },
      { label: "Billing" },
    ])
  })

  const SCREENS = [
    "TutorQueue.tsx",
    "TutorApplication.tsx",
    "Moderation.tsx",
    "Reports.tsx",
    "ReportDetail.tsx",
  ].map((file) => `src/portals/admin/screens/tutoring/${file}`)

  it.each(SCREENS)("%s renders no `error.message` and words failures through adminTutoring", (relative) => {
    const source = fs.readFileSync(path.resolve(__dirname, "../..", relative), "utf8")
    expect(source).not.toMatch(/\b(?:error|err)\.message\b/)
    expect(source).toMatch(/adminFailureMessage/)
  })
})

describe("Admin reference data · /platform/reference sits in the platform lane", () => {
  it("is a child of platformAdminRoute only, with its own title", () => {
    const route = platformAdminRoute.children?.find((child) => child.path === "reference")
    expect(route, "/platform/reference is not a child of platformAdminRoute").toBeTruthy()
    expect((route?.handle as { title?: string } | undefined)?.title).toBe("Reference data")
    expect(schoolAdminRoute.children?.some((child) => child.path === "reference")).toBe(false)
  })

  it("adds exactly one nav entry", () => {
    const entries = platformNavItems.filter((item) => item.to.startsWith("/platform/reference"))
    expect(entries).toEqual([{ to: "/platform/reference", label: "Reference data", icon: "reference" }])
    expect(schoolNavItems.some((item) => item.to.includes("reference"))).toBe(false)
  })

  it("is lazy, so the index bundle does not carry it", () => {
    const source = fs.readFileSync(path.resolve(__dirname, "../../src/portals/admin/index.tsx"), "utf8")
    expect(source).toMatch(/lazy\(\(\) =>\s*import\("\.\/screens\/reference\/ReferenceData"\)/)
    expect(source).not.toMatch(/^import[^\n]*screens\/reference/m)
  })
})

describe("Admin releases · /platform/releases sits in the platform lane (plan Task 12)", () => {
  it("is a child of platformAdminRoute only, with its own title", () => {
    const route = platformAdminRoute.children?.find((child) => child.path === "releases")
    expect(route, "/platform/releases is not a child of platformAdminRoute").toBeTruthy()
    expect((route?.handle as { title?: string } | undefined)?.title).toBe("Releases")
    expect(schoolAdminRoute.children?.some((child) => child.path === "releases")).toBe(false)
  })

  it("adds exactly one nav entry, right after Reference data", () => {
    const entries = platformNavItems.filter((item) => item.to.startsWith("/platform/releases"))
    expect(entries).toEqual([{ to: "/platform/releases", label: "Releases", icon: "releases" }])
    const order = platformNavItems.map((item) => item.to)
    expect(order.indexOf("/platform/releases")).toBe(order.indexOf("/platform/reference") + 1)
    expect(schoolNavItems.some((item) => item.to.includes("releases"))).toBe(false)
  })

  it("is lazy, so the index bundle does not carry it or the confirmation kit", () => {
    const source = fs.readFileSync(path.resolve(__dirname, "../../src/portals/admin/index.tsx"), "utf8")
    expect(source).toMatch(/lazy\(\(\) =>\s*import\("\.\/screens\/releases\/Releases"\)/)
    expect(source).not.toMatch(/^import[^\n]*(screens\/releases|\/confirm\/)/m)
  })
})

describe("Admin automations · /platform/automations sits in the platform lane (phase 4 Task 12)", () => {
  it("is a child of platformAdminRoute only, with its own title", () => {
    const route = platformAdminRoute.children?.find((child) => child.path === "automations")
    expect(route, "/platform/automations is not a child of platformAdminRoute").toBeTruthy()
    expect((route?.handle as { title?: string } | undefined)?.title).toBe("Automations")
    expect(schoolAdminRoute.children?.some((child) => child.path === "automations")).toBe(false)
  })

  it("adds exactly one nav entry, after Releases, and leaves Releases right after Reference data", () => {
    const entries = platformNavItems.filter((item) => item.to.startsWith("/platform/automations"))
    expect(entries).toEqual([{ to: "/platform/automations", label: "Automations", icon: "automations" }])
    const order = platformNavItems.map((item) => item.to)
    expect(order.indexOf("/platform/automations")).toBe(order.indexOf("/platform/releases") + 1)
    expect(order.indexOf("/platform/releases")).toBe(order.indexOf("/platform/reference") + 1)
    expect(schoolNavItems.some((item) => item.to.includes("automations"))).toBe(false)
  })

  it("is lazy, so the index bundle does not carry it", () => {
    const source = fs.readFileSync(path.resolve(__dirname, "../../src/portals/admin/index.tsx"), "utf8")
    expect(source).toMatch(/lazy\(\(\) =>\s*import\("\.\/screens\/automations\/Automations"\)/)
    expect(source).not.toMatch(/^import[^\n]*screens\/automations/m)
  })
})

describe("the teacher portal's role list — P4.7", () => {
  /*
   * Read off the mounted route rather than the source text, so a change to the
   * constant cannot pass by the array literal being renamed.
   */
  const teacherRoles = allowedRolesOf(topLevelRoutes.find((r) => r.path === "teacher")!.element)

  it("keeps school_admin, whose data the teacher API really does return", () => {
    expect(teacherRoles).toContain("school_admin")
  })

  it("no longer admits platform_admin, for whom every panel there is empty", () => {
    expect(teacherRoles).not.toContain("platform_admin")
  })

  it("still admits the teacher", () => {
    expect(teacherRoles).toContain("teacher")
  })
})

describe("every role has somewhere to land — P4.7", () => {
  it.each([
    ["student", "/student"],
    ["parent", "/parent"],
    ["teacher", "/teacher"],
    ["school_admin", "/school"],
    ["platform_admin", "/platform"],
  ])("sends %s to %s", (role, expected) => {
    expect(portalPathForRole(role)).toBe(expected)
  })

  /*
   * The property that actually matters, stated as itself rather than left
   * implied by the table above: the portal a role is sent to must be one the
   * guard on that portal admits. A mismatch is an infinite redirect — the
   * guard bounces them to the path that bounces them back — and it is exactly
   * what P3.9 found when a parent was being sent to `/teacher`.
   */
  it.each(["student", "parent", "teacher", "school_admin", "platform_admin"])(
    "sends %s to a portal whose own guard admits them",
    (role) => {
      const home = portalPathForRole(role).replace(/^\//, "")
      const route = topLevelRoutes.find((r) => r.path === home)
      expect(route, `${home} is not mounted`).toBeDefined()
      expect(allowedRolesOf(route!.element)).toContain(role)
    },
  )
})

describe("the settings lane still reaches every role — P4.7", () => {
  /*
   * `ALL_ROLES` is now assembled from four constants rather than three, and the
   * one it gained is the role most easily dropped: `platform_admin` no longer
   * appears in `TEACHER_ROLES`, so an `ALL_ROLES` still spread from the old
   * three would silently lock platform admins out of their own device list.
   * That would be invisible — the routes render, just not for them.
   */
  it.each(["/settings/devices", "/settings/notifications", "/settings/profile"])("admits all five roles on %s", (p) => {
    const route = topLevelRoutes.find((r) => r.path === p)
    expect(route).toBeDefined()
    const roles = allowedRolesOf(route!.element)
    expect(roles).toEqual(
      expect.arrayContaining([
        "student",
        "parent",
        "teacher",
        "school_admin",
        "platform_admin",
      ]),
    )
  })
})

describe("the admin screens never render a raw error message — P4.7", () => {
  /*
   * The defect every surface of this phase has found at least once. Asserted in
   * the source because the alternative is rendering seven screens in seven
   * failure states, and the failure is a *string* reaching the DOM rather than
   * anything visual.
   */
  const SCREENS = [
    "src/portals/admin/screens/SchoolDashboard.tsx",
    "src/portals/admin/screens/Seats.tsx",
    "src/portals/admin/screens/Teachers.tsx",
    "src/portals/admin/screens/Classes.tsx",
    "src/portals/admin/screens/PlatformConsole.tsx",
    "src/portals/admin/screens/Activations.tsx",
    "src/portals/admin/screens/PipelineHealth.tsx",
    // Task 22 (D7.8).
    "src/portals/admin/screens/Schools.tsx",
    "src/portals/admin/screens/reference/ReferenceData.tsx",
    // RowsTable opens files through openCorpusFile, which owns that failure copy.
    "src/portals/admin/screens/reference/openCorpusFile.ts",
    "src/portals/admin/screens/reference/ExportMenu.tsx",
    "src/portals/admin/screens/reference/ChangesetSheet.tsx",
  ]

  it.each(SCREENS)("%s renders no `error.message`", (relative) => {
    const source = fs.readFileSync(path.resolve(__dirname, "../..", relative), "utf8")
    expect(source).not.toMatch(/\berror\.message\b/)
    expect(source).not.toMatch(/\berr\.message\b/)
  })

  /*
   * And the positive half: a screen that renders no error at all would also
   * pass the assertion above. Every one of these reads a query, so every one
   * must have a failure path that goes through the outcome module.
   */
  it.each(SCREENS)("%s routes its failures through adminOutcome", (relative) => {
    const source = fs.readFileSync(path.resolve(__dirname, "../..", relative), "utf8")
    expect(source).toMatch(/from "@\/lib\/adminOutcome"/)
  })
})

describe("routes.tsx records why platform_admin left the teacher list — P4.7", () => {
  /*
   * A source assertion, which this suite normally avoids. It is here because
   * the removal is the kind of change a later reader would reverse as tidying:
   * the role holds the API's permissions, so re-adding it looks obviously
   * correct and breaks nothing a test could see. The comment is the only thing
   * that says why not, and a test is how a comment stops being optional.
   */
  it("keeps the no-super-role reasoning next to the constant", () => {
    expect(routesSource).toMatch(/no super-role/i)
    expect(routesSource).toMatch(/D1\.6\/D1\.10/)
  })
})
