import { matchPath, matchRoutes } from "react-router-dom"
import { describe, expect, it } from "vitest"

import { titleLevelFor } from "@/components/shell/largeTitle"
import { navGroups, crumbs, currentSubjectCode, resolveCrumb, resolveCrumbTrail } from "@/portals/student/data"
import { isStudentSubjectRoot } from "@/portals/student/shellNav"
import { ExamScreen } from "@/portals/teacher/papers/ExamScreen"
import { ClassExams } from "@/portals/teacher/papers/ClassExams"
import { MarkPapersConsole } from "@/portals/teacher/papers/MarkPapersConsole"
import { PapersHome } from "@/portals/teacher/papers/PapersHome"
import { ClassPapers } from "@/portals/teacher/screens/ClassPapers"
import {
  navItems,
  resolveTrail,
  classesItemActive,
  hasSingleClass,
  isClassesSection,
  isPapersLanding,
  isPapersRoot,
  isPapersSection,
  teacherBackFallback,
  teacherTabActive,
  teacherTitleLevel,
} from "@/portals/teacher/data"
import { studentRoute, STUDENT_BOTTOM_TABS } from "@/portals/student"
import { teacherRoute, TEACHER_BOTTOM_TABS } from "@/portals/teacher"
import { platformAdminRoute, schoolAdminRoute } from "@/portals/admin"
import { platformNavItems, resolveAdminTrail, schoolNavItems } from "@/portals/admin/data"
import { appRoutes, flattenRoutes } from "@/routes"

/*
 * P3.1 · the IA restructure (DECISION D1.1-5), pinned.
 *
 * These are navigation *facts*, and navigation facts are the ones that rot
 * silently. The student portal already learned this the expensive way twice:
 * `/student/plan` gained a `:subjectCode` segment and its breadcrumb fell
 * through to a bare "Home" for a whole phase, because a wrong-but-valid crumb
 * trips no typecheck, no axe rule and no threshold. The same is true of a nav
 * entry pointing at a route that no longer exists — React Router renders the
 * link happily and only a human clicking it finds out.
 *
 * So the cross-checks below are the point of this file: every nav destination
 * is asserted to be a route the router actually mounts, and every linked
 * breadcrumb likewise. A future phase that renames a route breaks a test here
 * rather than a link in production.
 */

/**
 * Route paths the student portal actually mounts, as absolute pathnames.
 * Flattened one level for nested children, matching `teacherRoutePaths`
 * below — the student `settings` route grew `devices`/`notifications`
 * children the same shape as the teacher portal's `classes/:classId` one.
 */
const studentRoutePaths = (studentRoute.children ?? []).flatMap((child) => {
  const base = child.index ? "/student" : `/student/${(child as { path: string }).path}`
  const nested = (child.children ?? []).map((grand) =>
    grand.index ? base : `/student/${(child as { path: string }).path}/${(grand as { path: string }).path}`,
  )
  return [base, ...nested]
})

/** Same for the teacher portal, flattened one level for nested children. */
const teacherRoutePaths = (teacherRoute.children ?? []).flatMap((child) => {
  const base = child.index ? "/teacher" : `/teacher/${(child as { path: string }).path}`
  const nested = (child.children ?? []).map((grand) =>
    grand.index ? base : `/teacher/${(child as { path: string }).path}/${(grand as { path: string }).path}`,
  )
  return [base, ...nested]
})

/**
 * Does a concrete pathname match a route pattern with `:params` in it?
 * Small on purpose — this is a test helper, not a router.
 */
function matchesSomeRoute(pathname: string, patterns: string[]): boolean {
  return patterns.some((pattern) => {
    const regex = new RegExp(
      `^${pattern.replace(/:[^/]+/g, "[^/]+").replace(/\//g, "\\/")}$`,
    )
    return regex.test(pathname)
  })
}

describe("student nav — D1.1 and D1.3", () => {
  const allItems = navGroups.flatMap((group) => group.items)

  it("no longer offers the internal 'Elsewhere' group to students", () => {
    expect(navGroups.map((group) => group.label)).not.toContain("Elsewhere")
  })

  /*
   * The three surfaces that group contained are internal or orphaned, and none
   * of them belongs in a student's sidebar. Asserted by destination rather
   * than by group label so that re-adding one of them under a different
   * heading still fails.
   */
  it.each(["/student/onboard", "/student/landing", "/student/directions"])(
    "does not link %s from anywhere in the nav",
    (path) => {
      expect(allItems.map((item) => item.to)).not.toContain(path)
    },
  )

  /*
   * D1.1's explicit condition: the *routes* survive, only the nav entries go.
   * Onboarding is redirected into and `/student/landing` redirects out to the
   * public marketing page (P4.9), so removing either would break a real path.
   */
  it.each(["/student/onboard", "/student/landing"])(
    "keeps %s mounted as a deep-linkable route",
    (path) => {
      expect(studentRoutePaths).toContain(path)
    },
  )

  /*
   * `/student/directions` is the exception to the rule above, and the change
   * is deliberate rather than incidental — MISSION §9.7 requires a test that
   * changes with the IA to say so.
   *
   * D1.1 kept the route while removing its nav entry, which left an internal
   * design gallery of three result-header treatments reachable by any
   * signed-in student, rendering mock data. DECISION **D4.8** asked whether it
   * should ship and defaulted to option A on 2026-08-14 after its 30-minute
   * timeout: move it to `web/dev-previews/`, which is exactly what Phase 2 did
   * with the component kit for the identical reason.
   *
   * Asserted in both directions, like `marketing.test.ts`: it is not in the
   * nav (above) and it is no longer a route either. A gallery that is only
   * *invisible* is one forgotten guard away from being found.
   */
  it("no longer mounts /student/directions as a product route (D4.8)", () => {
    expect(studentRoutePaths).not.toContain("/student/directions")
  })

  it("gives students an in-app path to their notifications (D1.3)", () => {
    expect(allItems.map((item) => item.to)).toContain("/student/notifications")
  })

  /*
   * The defect that made D1.3 worth testing rather than just doing: adding a
   * nav entry for a route with no entry in the `crumbs` map renders a
   * confident, wrong "Home" in the header, exactly as `/student/plan` once did.
   */
  it("resolves a real breadcrumb for every nav destination, never the bare default", () => {
    for (const item of allItems) {
      // `/student` is legitimately "Home"; everything else must differ from it.
      if (item.to === "/student") continue
      expect(resolveCrumb(item.to), `crumb for ${item.to}`).not.toBe("Home")
    }
  })

  it("points every nav entry at a route the router mounts", () => {
    for (const item of allItems) {
      expect(
        matchesSomeRoute(item.to, studentRoutePaths),
        `${item.to} is not a mounted student route`,
      ).toBe(true)
    }
  })

  it("has no crumb entry for a pathname no route can produce", () => {
    for (const path of Object.keys(crumbs)) {
      expect(
        matchesSomeRoute(path, studentRoutePaths),
        `crumbs has ${path}, which no route mounts`,
      ).toBe(true)
    }
  })
})

/*
 * P4.1 · the student header's breadcrumb became a real `<Breadcrumbs>` trail,
 * so the same facts the teacher's `resolveTrail` has been asserting since D1.5
 * now need asserting on the student side. Until this phase the student portal
 * rendered `resolveCrumb`'s flat string as inert text, which is why none of
 * this was checkable: an unlinked string cannot have a broken link in it.
 */
describe("resolveCrumbTrail — the student portal's back affordance", () => {
  it("renders a single crumb on the portal root, since the heading already says it", () => {
    expect(resolveCrumbTrail("/student")).toEqual([{ label: "Home" }])
  })

  it("never links the crumb for the page you are already on", () => {
    for (const item of navGroups.flatMap((group) => group.items)) {
      const trail = resolveCrumbTrail(item.to)
      expect(trail[trail.length - 1].to, `tail of the trail for ${item.to}`).toBeUndefined()
    }
  })

  /*
   * L4 mounted `/student/practice` as the Practice tab root, so "Practice"
   * is now a real destination and links there. Every other grouping label
   * ("Marking", "Flashcards", "Study plan") still has no route and stays
   * unlinked.
   */
  it("links Home, and Practice now that it is a mounted tab root", () => {
    const allowed: Record<string, string> = { Home: "/student", Practice: "/student/practice" }
    const paths = [
      "/student",
      "/student/correct",
      "/student/board",
      "/student/subject/0625",
      "/student/practice/0625",
      "/student/practice/set/abc-123",
      "/student/practice/papers",
      "/student/flashcards",
      "/student/flashcards/0625",
      "/student/flashcards/deck/abc",
      "/student/flashcards/review",
      "/student/plan/0625",
      "/student/plan/0625/session/abc-123",
      "/student/result/abc-123",
    ]
    for (const path of paths) {
      for (const crumb of resolveCrumbTrail(path)) {
        if (crumb.to !== undefined) {
          expect(allowed[crumb.label], `linked crumb "${crumb.label}" on ${path}`).toBe(crumb.to)
        }
      }
    }
  })

  it("the builder deep link reads as the Practice page, a tab root", () => {
    expect(resolveCrumbTrail("/student/practice/0625").map((c) => c.label)).toEqual(["Home", "Practice"])
    expect(resolveCrumbTrail("/student/practice/papers")).toEqual([
      { label: "Home", to: "/student" },
      { label: "Practice", to: "/student/practice" },
      { label: "Past papers" },
    ])
  })

  it("points every link it does emit at a route the router mounts", () => {
    const linked = [
      "/student",
      "/student/subject/0625",
      "/student/result/abc-123",
      "/student/plan/0625/session/abc-123",
      "/student/practice/set/abc-123",
    ].flatMap((path) => resolveCrumbTrail(path).flatMap((crumb) => (crumb.to ? [crumb.to] : [])))

    expect(linked.length).toBeGreaterThan(0)
    for (const to of linked) {
      expect(matchesSomeRoute(to, studentRoutePaths), `crumb link ${to}`).toBe(true)
    }
  })

  /*
   * The honesty rule the teacher trail already enforces, now enforced here
   * too. It was being broken: `/student/result/:paperId` rendered
   * "Home / Result <uuid>" on the product's flagship screen.
   */
  it("never leaks an opaque route id into a crumb label", () => {
    const cases: Array<[string, string]> = [
      ["/student/result/9f1c8b2e-0a44-4d33-8c21-77b0d5e6a1f2", "9f1c8b2e-0a44-4d33-8c21-77b0d5e6a1f2"],
      ["/student/plan/0625/session/abc-123", "abc-123"],
      ["/student/practice/set/abc-123", "abc-123"],
      ["/student/practice/result/abc-123", "abc-123"],
    ]
    for (const [path, id] of cases) {
      for (const crumb of resolveCrumbTrail(path)) {
        expect(crumb.label, `crumb on ${path}`).not.toContain(id)
      }
    }
  })

  /*
   * A syllabus code is deliberately NOT an opaque id: it is short, stable and
   * is what a student calls the subject. Pinned so a later "no parameters in
   * crumbs" sweep does not strip the one parameter that carries meaning.
   */
  it("keeps the syllabus code, which is a label rather than an id", () => {
    expect(resolveCrumbTrail("/student/subject/0625").map((c) => c.label)).toEqual([
      "Home",
      "0625",
    ])
  })
})

/*
 * Packet B3 (Task 4) · BottomNav's tab targets are the one place this task
 * introduces new navigation destinations (the CTA bar and edge-swipe reuse
 * existing routes), so they get the same "points at a mounted route" check
 * every other nav list in this file already gets.
 */
describe("BottomNav tabs — B3", () => {
  it("every student tab points at a mounted student route", () => {
    for (const tab of STUDENT_BOTTOM_TABS) {
      expect(
        matchesSomeRoute(tab.to, studentRoutePaths),
        `${tab.to} is not a mounted student route`,
      ).toBe(true)
    }
  })

  it("every teacher tab points at a mounted teacher route", () => {
    for (const tab of TEACHER_BOTTOM_TABS) {
      expect(
        matchesSomeRoute(tab.to, teacherRoutePaths),
        `${tab.to} is not a mounted teacher route`,
      ).toBe(true)
    }
  })
})

describe("teacher nav — D1.2", () => {
  it("gives the confidence-review queue a persistent nav entry", () => {
    expect(navItems.map((item) => item.to)).toContain("/teacher/review")
  })

  it("places Review directly after Papers, the order the work happens in", () => {
    const paths = navItems.map((item) => item.to)
    expect(paths.indexOf("/teacher/review")).toBe(paths.indexOf("/teacher/papers") + 1)
  })

  it("points every nav entry at a route the router mounts", () => {
    for (const item of navItems) {
      expect(
        matchesSomeRoute(item.to, teacherRoutePaths),
        `${item.to} is not a mounted teacher route`,
      ).toBe(true)
    }
  })
})

/*
 * P4.7. The same two properties this file already asserts for the teacher and
 * student portals, applied to the two admin lanes: every nav entry points at a
 * mounted route, and every trail tail agrees with the sidebar label it came
 * from.
 *
 * Extended here rather than given a file of its own, deliberately. The standing
 * rule from surface 9 is to widen the existing gate: a second navigation test
 * would pass while this one stayed blind to two whole portals, which is how the
 * gap it is closing opened in the first place.
 */
describe("admin nav — P4.7", () => {
  const LANES = [
    { lane: "school" as const, items: schoolNavItems, route: schoolAdminRoute, root: "/school" },
    {
      lane: "platform" as const,
      items: platformNavItems,
      route: platformAdminRoute,
      root: "/platform",
    },
  ]

  it.each(LANES)("$lane points every nav entry at a mounted route", ({ items, route, root }) => {
    const mounted = (route.children ?? []).map((child) =>
      child.index ? root : `${root}/${child.path}`,
    )
    for (const item of items) {
      expect(matchesSomeRoute(item.to, mounted), `${item.to} is not mounted`).toBe(true)
    }
  })

  it.each(LANES)("$lane's first entry is its own root, so the lane has a home", ({ items, root }) => {
    expect(items[0].to).toBe(root)
    expect(items[0].end).toBe(true)
  })

  it.each(LANES)("$lane renders no trail on its root", ({ lane, root }) => {
    expect(resolveAdminTrail(root, lane)).toHaveLength(1)
  })

  it.each(LANES)("$lane takes trail labels from its nav list", ({ lane, items }) => {
    for (const item of items.slice(1)) {
      const trail = resolveAdminTrail(item.to, lane)
      expect(trail[trail.length - 1].label, `trail tail for ${item.to}`).toBe(item.label)
    }
  })

  /*
   * The two lanes must not offer each other's screens. Their APIs are gated to
   * different roles, so a cross-lane nav entry is a link that 403s for the only
   * person who can see it — the shape D1.1 found on the student/teacher
   * cross-links and P3.1 removed.
   */
  it("keeps the two lanes' destinations disjoint", () => {
    const school = schoolNavItems.map((item) => item.to)
    const platform = platformNavItems.map((item) => item.to)
    expect(school.some((to) => platform.includes(to))).toBe(false)
    expect(school.every((to) => to.startsWith("/school"))).toBe(true)
    expect(platform.every((to) => to.startsWith("/platform"))).toBe(true)
  })
})

/*
 * The Classes nav row's active-state override. "Your classes" caps at 5
 * rows, and this is the fallback for the sixth-and-later class: with no row
 * of its own to highlight, the sidebar previously highlighted nothing at all
 * while that class's screen was open. The product owner's requirement is
 * equally explicit in the other direction — Classes must NOT read as active
 * while a *visible* class row is the current page, since that row already
 * carries the marker.
 */
describe("classesItemActive — the Classes row's fallback highlight", () => {
  const visibleIds = ["c1", "c2", "c3", "c4", "c5"]

  it("is active on the exact classes listing path", () => {
    expect(classesItemActive("/teacher/classes", visibleIds)).toBe(true)
  })

  it("is active for a class beyond the visible cap", () => {
    expect(classesItemActive("/teacher/classes/c9", visibleIds)).toBe(true)
  })

  it("is active for an out-of-cap class's analytics screen too", () => {
    expect(classesItemActive("/teacher/classes/c9/analytics", visibleIds)).toBe(true)
  })

  it("is NOT active for a class that IS one of the visible rows", () => {
    expect(classesItemActive("/teacher/classes/c1", visibleIds)).toBe(false)
    expect(classesItemActive("/teacher/classes/c1/analytics", visibleIds)).toBe(false)
  })

  it("is not active for an unrelated teacher route", () => {
    expect(classesItemActive("/teacher/papers", visibleIds)).toBe(false)
    expect(classesItemActive("/teacher", visibleIds)).toBe(false)
  })

  it("treats an empty visible list as everyone being out-of-cap", () => {
    expect(classesItemActive("/teacher/classes/c1", [])).toBe(true)
  })

  it("tolerates a trailing slash", () => {
    expect(classesItemActive("/teacher/classes/c9/", visibleIds)).toBe(true)
  })
})

/*
 * Owner decision 2026-11-24: a teacher with one class is sent straight from /teacher/papers to that class's
 * papers, and the marking console lives at /teacher/grading. Both are the Papers tab's own pages, so Papers lights
 * there and they read as a tab root (large title, no back arrow). `/teacher/classes/:id/papers` sits under the
 * Classes prefix, so Classes has to be held off it. The exam below the listing is a drill-in: lit, but not a root.
 */
describe("Papers tab lighting and root level", () => {
  /** What the tab bar lights: the router's own match (as NavShellLink computes it) ORed with the forced state. */
  const litTabs = (pathname: string) =>
    TEACHER_BOTTOM_TABS.filter(
      (tab) =>
        !!matchPath({ path: tab.to, end: tab.end ?? false }, pathname) || !!teacherTabActive(tab.id, pathname),
    ).map((tab) => tab.id)

  it.each([
    ["/teacher", ["overview"]],
    ["/teacher/papers", ["papers"]],
    ["/teacher/classes/c1/papers", ["papers"]],
    ["/teacher/classes/c1/papers/0625-11-mj-2024", ["papers"]],
    ["/teacher/grading", ["papers"]],
    ["/teacher/review", ["review"]],
    ["/teacher/classes", ["classes"]],
    ["/teacher/classes/c1", ["classes"]],
    ["/teacher/classes/c1/analytics", ["classes"]],
    ["/teacher/students/s9", []],
  ])("lights exactly %j on %s", (pathname, lit) => {
    expect(litTabs(pathname)).toEqual(lit)
  })

  it("keeps Classes off every Papers page", () => {
    for (const path of ["/teacher/classes/c1/papers", "/teacher/classes/c1/papers/k1", "/teacher/grading"]) {
      expect(litTabs(path), path).not.toContain("classes")
      expect(isClassesSection(path), path).toBe(false)
    }
  })

  it("knows the Papers section, with or without a trailing slash", () => {
    for (const path of [
      "/teacher/papers",
      "/teacher/grading",
      "/teacher/grading/",
      "/teacher/classes/c1/papers",
      "/teacher/classes/c1/papers/",
      "/teacher/classes/c1/papers/k1",
    ]) {
      expect(isPapersSection(path), path).toBe(true)
    }
    for (const path of ["/teacher", "/teacher/classes", "/teacher/classes/c1", "/teacher/classes/c1/analytics", "/teacher/review"]) {
      expect(isPapersSection(path), path).toBe(false)
    }
  })

  // Owner decision 2026-11-24, as the lead read it: the root treatment is the one-class shortcut's alone. A
  // teacher with several classes reaches the same URLs from the Papers class picker, so they keep a back arrow.
  const level = (pagePath: string, singleClass: boolean) =>
    teacherTitleLevel(
      pagePath,
      TEACHER_BOTTOM_TABS.map((tab) => tab.to),
      singleClass,
    )

  it("is a root on the one-class landing and the console, a detail on an exam", () => {
    expect(level("/teacher/classes/c1/papers", true)).toBe("root")
    expect(level("/teacher/classes/c1/papers/", true)).toBe("root")
    expect(level("/teacher/grading", true)).toBe("root")
    expect(level("/teacher/papers", true)).toBe("root")
    expect(level("/teacher/classes/c1/papers/k1", true)).toBe("detail")
    expect(level("/teacher/classes/c1", true)).toBe("detail")
    expect(level("/teacher/classes/c1/analytics", true)).toBe("detail")
  })

  it("is a detail on class papers and the console for a teacher with several classes, and still a root on /teacher/papers", () => {
    expect(level("/teacher/classes/c1/papers", false)).toBe("detail")
    expect(level("/teacher/classes/c1/papers/", false)).toBe("detail")
    expect(level("/teacher/grading", false)).toBe("detail")
    expect(level("/teacher/classes/c1/papers/k1", false)).toBe("detail")
    expect(level("/teacher/papers", false)).toBe("root")
  })

  it("reads one class only from a loaded list of exactly one", () => {
    expect(hasSingleClass([{ id: "c1" }])).toBe(true)
    expect(hasSingleClass([{ id: "c1" }, { id: "c2" }])).toBe(false)
    expect(hasSingleClass([])).toBe(false)
    // Loading or failed: a drill-in, so the teacher is never left without a way back.
    expect(hasSingleClass(undefined)).toBe(false)
  })

  it("names the roots, and only the landing is where a Papers tap counts as already home", () => {
    expect(isPapersRoot("/teacher/classes/c1/papers", true)).toBe(true)
    expect(isPapersRoot("/teacher/grading", true)).toBe(true)
    expect(isPapersRoot("/teacher/classes/c1/papers/k1", true)).toBe(false)
    expect(isPapersRoot("/teacher/classes/c1/papers", false)).toBe(false)
    expect(isPapersRoot("/teacher/grading", false)).toBe(false)
    // A tap on the lit Papers tab from the console must leave it, not scroll it, so the console is no tap root.
    expect(isPapersLanding("/teacher/classes/c1/papers", true)).toBe(true)
    expect(isPapersLanding("/teacher/grading", true)).toBe(false)
    expect(isPapersLanding("/teacher/classes/c1/papers/k1", true)).toBe(false)
    // With several classes a Papers re-tap on a class's papers pops to /teacher/papers instead of scrolling.
    expect(isPapersLanding("/teacher/classes/c1/papers", false)).toBe(false)
  })

  it("falls back to Papers, not Overview, when a Papers page has no history to go back to", () => {
    for (const path of ["/teacher/classes/c1/papers", "/teacher/classes/c1/papers/k1", "/teacher/grading"]) {
      expect(teacherBackFallback(path), path).toBe("/teacher/papers")
    }
    for (const path of ["/teacher/classes/c1", "/teacher/classes/c1/analytics", "/teacher/students/s9"]) {
      expect(teacherBackFallback(path), path).toBe("/teacher")
    }
  })
})

describe("resolveTrail — D1.5's back affordance", () => {
  it("renders no trail on the portal root (one crumb, and the heading says it)", () => {
    expect(resolveTrail("/teacher")).toHaveLength(1)
  })

  it("takes flat-section labels from navItems so trail and sidebar cannot disagree", () => {
    for (const item of navItems) {
      if (item.to === "/teacher") continue
      const trail = resolveTrail(item.to)
      expect(trail[trail.length - 1].label, `trail tail for ${item.to}`).toBe(item.label)
    }
  })

  it.each([
    ["/teacher/review/abc-123", ["Overview", "Review", "This item"]],
    ["/teacher/classes/c1", ["Overview", "Classes", "This class"]],
    ["/teacher/classes/c1/analytics", ["Overview", "Classes", "This class", "Analytics"]],
    ["/teacher/classes/c1/papers", ["Overview", "Classes", "This class", "Papers"]],
    ["/teacher/classes/c1/papers/k1", ["Overview", "Classes", "This class", "Papers", "This exam"]],
    // The marking console is not a nav item, so it must not fall through to the bare root: its header and
    // breadcrumb name the Papers section it is reached from.
    ["/teacher/grading", ["Overview", "Papers", "Mark papers"]],
    ["/teacher/students/s9", ["Overview", "This student"]],
    ["/teacher/quizzes/q1", ["Overview", "AI quizzes", "This quiz"]],
    [
      "/teacher/quizzes/q1/assignments/a1/results",
      ["Overview", "AI quizzes", "This quiz", "Results"],
    ],
  ])("builds the trail for %s", (path, labels) => {
    expect(resolveTrail(path).map((crumb) => crumb.label)).toEqual(labels)
  })

  /*
   * The honesty rule from the function's own docstring, enforced rather than
   * merely documented: no crumb may interpolate an id. A UUID in a breadcrumb
   * is noise, and a name would make navigation chrome depend on a request.
   */
  it("never leaks a route id into a crumb label", () => {
    const ids = ["abc-123", "c1", "s9", "q1", "a1", "k1"]
    const paths = [
      "/teacher/review/abc-123",
      "/teacher/classes/c1",
      "/teacher/classes/c1/analytics",
      "/teacher/classes/c1/papers",
      "/teacher/classes/c1/papers/k1",
      "/teacher/students/s9",
      "/teacher/quizzes/q1",
      "/teacher/quizzes/q1/assignments/a1/results",
    ]
    for (const path of paths) {
      for (const crumb of resolveTrail(path)) {
        for (const id of ids) {
          expect(crumb.label, `${path} leaked ${id}`).not.toContain(id)
        }
      }
    }
  })

  /*
   * The rule that makes the trail trustworthy: an intermediate crumb that
   * renders as inert text looks like a way back and is not. Every crumb except
   * the last must carry a destination, and that destination must be a real
   * mounted route.
   */
  it("gives every crumb but the last a destination that the router mounts", () => {
    const paths = [
      "/teacher/papers",
      "/teacher/grading",
      "/teacher/review",
      "/teacher/review/abc-123",
      "/teacher/classes/c1",
      "/teacher/classes/c1/analytics",
      "/teacher/classes/c1/papers",
      "/teacher/classes/c1/papers/k1",
      "/teacher/students/s9",
      "/teacher/quizzes/q1",
      "/teacher/quizzes/q1/assignments/a1/results",
      "/teacher/announcements",
    ]
    for (const path of paths) {
      const trail = resolveTrail(path)
      trail.slice(0, -1).forEach((crumb) => {
        expect(crumb.to, `${path}: intermediate crumb "${crumb.label}" is inert`).toBeDefined()
        expect(
          matchesSomeRoute(crumb.to!, teacherRoutePaths),
          `${path}: crumb points at ${crumb.to}, which no route mounts`,
        ).toBe(true)
      })
      expect(trail[trail.length - 1].to, `${path}: the current page is a link`).toBeUndefined()
    }
  })

  it("tolerates a trailing slash rather than falling through every arm", () => {
    expect(resolveTrail("/teacher/classes/c1/")).toEqual(resolveTrail("/teacher/classes/c1"))
  })

  /*
   * The exam screen has no header back link below md, so the app bar's back (the trail's second-to-last
   * crumb) is a phone teacher's only way out. It must lead to the class's papers, not to Overview, and
   * the screen must not be read as a root screen (which would show the root Create button).
   */
  it("gives an exam its own trail: Papers links back to the class's papers, and it is not a root screen", () => {
    const trail = resolveTrail("/teacher/classes/c1/papers/k1")
    expect(trail.map((crumb) => crumb.to)).toEqual([
      "/teacher",
      "/teacher/classes",
      "/teacher/classes/c1",
      "/teacher/classes/c1/papers",
      undefined,
    ])
    expect(titleLevelFor(trail, false)).toBe("detail")
    expect(resolveTrail("/teacher/classes/c1/papers/k1/")).toEqual(trail)
  })

  /*
   * An unknown path is a route this function has not been taught. It must
   * degrade to a single root crumb, which the layout renders as no trail at
   * all — no claim about where you are beats a confident wrong one.
   */
  it("degrades to no trail on a path it does not recognise", () => {
    expect(resolveTrail("/teacher/some/future/screen")).toHaveLength(1)
  })
})

/*
 * Which screen a papers URL mounts. `classes/:classId/papers/:examKey` is a top-level teacher child so the
 * exam is its own screen; if it moved below the `classes/:classId` layout (or lost its place ahead of it) the
 * class header and tabs would wrap the exam. Read from the route table with the router's own matcher, and the
 * screen is identified by the component the lazy route resolves to, so swapping the two elements goes red.
 */
describe("teacher route table: class papers", () => {
  type Lazy = { _payload: { _result: () => Promise<{ default: unknown }> } }
  const mounted = async (pathname: string) => {
    const matches = matchRoutes([teacherRoute], pathname)
    expect(matches, `${pathname} matches no teacher route`).not.toBeNull()
    const route = matches!.at(-1)!.route
    const element = route.element as unknown as { type: Lazy }
    return {
      chain: matches!.map((m) => m.route.path),
      screen: (await element.type._payload._result()).default,
    }
  }

  it("mounts the exam screen for a class's exam, outside the class layout", async () => {
    const { chain, screen } = await mounted("/teacher/classes/c1/papers/k1")
    expect(screen).toBe(ExamScreen)
    expect(chain).toEqual(["teacher", "classes/:classId/papers/:examKey"])
  })

  it("mounts the class's exam tiles, inside the class layout", async () => {
    const { chain, screen } = await mounted("/teacher/classes/c1/papers")
    expect(screen).toBe(ClassExams)
    expect(screen).not.toBe(ClassPapers)
    expect(chain).toEqual(["teacher", "classes/:classId", "papers"])
  })

  it("mounts the papers home, with the class tiles, at /teacher/papers", async () => {
    const { chain, screen } = await mounted("/teacher/papers")
    expect(screen).toBe(PapersHome)
    expect(chain).toEqual(["teacher", "papers"])
  })

  it("keeps the marking console at /teacher/grading, as MarkPapersConsole", async () => {
    const { chain, screen } = await mounted("/teacher/grading")
    expect(screen).toBe(MarkPapersConsole)
    expect(chain).toEqual(["teacher", "grading"])
  })

  it("titles the three papers routes", () => {
    const title = (pathname: string) =>
      (matchRoutes([teacherRoute], pathname)!.at(-1)!.route.handle as { title: string }).title
    expect(title("/teacher/papers")).toBe("Papers")
    expect(title("/teacher/grading")).toBe("Mark papers")
    expect(title("/teacher/classes/c1/papers")).toBe("Class papers")
  })
})

/*
 * Task 19 (spec §4.4) · the nine signup/verify/reset/join routes, asserted
 * in both directions the same way `marketing.test.ts` already asserts the
 * marketing lane. That file's own header explains why: a guard placed around
 * the wrong subtree passes typecheck, lint and every design gate silently,
 * and the only thing that catches it is a test that says out loud which
 * routes are public and which are not — reading the route table itself,
 * not trusting a comment about it. Three of the nine below are wrapped in
 * `LoginRoute`; six are deliberately not, and the "not wrapped" set is the
 * exception most likely to look like an oversight to a future reader and get
 * "fixed" into a bug, which is exactly why both directions are asserted for
 * every one of the nine rather than only the positive case.
 */
describe("the nine signup/verify/reset/join routes — Task 19", () => {
  const NEW_PATHS = [
    "/signup",
    "/signup/student",
    "/signup/teacher",
    "/verify-email",
    "/verify-email/:token",
    "/reset",
    "/reset/:token",
    "/join",
    "/join/:code",
  ]

  const WRAPPED = ["/signup", "/reset", "/reset/:token"]

  // The two G-03 routes, the two G-07 routes and the two G-08 routes. Named as
  // its own constant, not just "the rest of NEW_PATHS", so a reviewer can see
  // the exact set the exception applies to without cross-referencing WRAPPED.
  //
  // The two G-03 entries were in WRAPPED until the E2E journeys ran for the
  // first time and caught what that cost. A successful signup mints a session,
  // and `LoginRoute` reads it on the same commit the form's own
  // `navigate("/verify-email")` runs — the guard wins, so a new student landed
  // on `/student/onboard` and G-07 was unreachable by signing up at all. Every
  // unit gate passed the whole time, including the assertion right here that
  // said these two SHOULD be wrapped: the route table was well-formed and the
  // screen's navigate call was correct in isolation. Only mounting both against
  // a real session shows it.
  const UNWRAPPED = [
    "/signup/student",
    "/signup/teacher",
    "/verify-email",
    "/verify-email/:token",
    "/join",
    "/join/:code",
  ]

  /**
   * Walk a route element tree looking for a component by display name.
   *
   * A near-duplicate of `marketing.test.ts`'s own helper of the same name and
   * shape, kept local rather than imported across test files: this file's
   * subject is nav facts across every portal and this describe block's
   * subject is nine specific routes, and reaching into a sibling test file
   * for an eight-line helper would tie that file's freedom to change its own
   * helper to this block's needs. Works on `LoginRoute` even though it is not
   * exported from `routes.tsx` (only `appRoutes` is): the walk inspects
   * already-constructed React elements at runtime, keyed on the component
   * function's own `.name`, which does not depend on the binding being
   * exported from its module.
   */
  function containsComponent(node: unknown, name: string): boolean {
    if (!node || typeof node !== "object") return false
    if (Array.isArray(node)) return node.some((n) => containsComponent(n, name))
    const el = node as { type?: unknown; props?: { children?: unknown } }
    const type = el.type as { name?: string; displayName?: string } | undefined
    if (type && (type.name === name || type.displayName === name)) return true
    return containsComponent(el.props?.children, name)
  }

  it.each(NEW_PATHS)("registers %s at the top level", (path) => {
    expect(flattenRoutes(appRoutes).some((r) => r.path === path), `${path} is not mounted`).toBe(
      true,
    )
  })

  it("covers all nine, so this suite cannot pass by naming fewer than the spec does", () => {
    expect(WRAPPED.length + UNWRAPPED.length).toBe(NEW_PATHS.length)
    expect(new Set([...WRAPPED, ...UNWRAPPED])).toEqual(new Set(NEW_PATHS))
  })

  it.each(WRAPPED)(
    "wraps %s in LoginRoute, bouncing a signed-in visitor to their own portal",
    (path) => {
      const route = flattenRoutes(appRoutes).find((r) => r.path === path)
      expect(route, `${path} is not mounted`).toBeDefined()
      expect(containsComponent(route!.element, "LoginRoute"), `${path} is not wrapped`).toBe(true)
    },
  )

  /*
   * The inverse, and the assertion this describe block exists for. Wrapping
   * either pair back in `LoginRoute` would bounce a signed-in visitor away
   * before the screen ever rendered for them, which is precisely what Task 19
   * rules out: G-07 must stay reachable for the signed-in-but-unverified
   * account it is for, and G-08 must stay reachable for the signed-in student
   * redeeming a second class's code (D1.10's seat/school-linking case). Read
   * "does not contain LoginRoute" together with the two lines above it: with
   * no `LoginRoute` anywhere in the tree, there is nothing in this file that
   * would redirect a signed-in visitor away from either route, which is what
   * "reachable with a session" reduces to at the level a static route table
   * can prove — the two screens branch on the session internally to render a
   * different view (see `VerifyEmail.tsx`'s `SignedInPending`/`SignedOutPending`
   * split and `JoinWithCode.tsx`'s two-hook split), never to leave the route.
   */
  it.each(UNWRAPPED)(
    "does NOT wrap %s in LoginRoute, so it stays reachable with a signed-in session",
    (path) => {
      const route = flattenRoutes(appRoutes).find((r) => r.path === path)
      expect(route, `${path} is not mounted`).toBeDefined()
      expect(containsComponent(route!.element, "LoginRoute"), `${path} is wrapped`).toBe(false)
    },
  )

  // The other guard this file could have been wrapped in by mistake. None of
  // the nine is a portal screen, so `RequireAuth` — which refuses a
  // signed-OUT visitor rather than a signed-in one — must appear on none of
  // them, wrapped or not.
  it.each(NEW_PATHS)("does not put %s behind RequireAuth", (path) => {
    const route = flattenRoutes(appRoutes).find((r) => r.path === path)
    expect(route, `${path} is not mounted`).toBeDefined()
    expect(containsComponent(route!.element, "RequireAuth"), `${path} is behind RequireAuth`).toBe(
      false,
    )
  })
})

/*
 * L4 · the Practice tab. `matchesSomeRoute` above is deliberately loose (a
 * `:param` swallows any segment), so it cannot say WHICH route owns a path.
 * That matters here: `practice/papers` sits beside `practice/:subjectCode`, and
 * only the router's own ranking keeps "papers" from being read as a subject.
 * `matchRoutes` runs that ranking.
 */
describe("Practice tab — L4", () => {
  const owner = (pathname: string) => {
    const hit = matchRoutes([studentRoute], pathname)?.at(-1)?.route
    return { path: hit?.path, title: (hit?.handle as { title?: string } | undefined)?.title }
  }

  it("is a student bottom tab pointing at the mounted tab root", () => {
    const practice = STUDENT_BOTTOM_TABS.find((t) => t.label === "Practice")
    expect(practice?.to).toBe("/student/practice")
    expect(matchesSomeRoute("/student/practice", studentRoutePaths)).toBe(true)
  })

  it("mounts past papers and keeps the builder deep link", () => {
    expect(matchesSomeRoute("/student/practice/papers", studentRoutePaths)).toBe(true)
    expect(matchesSomeRoute("/student/practice/0625", studentRoutePaths)).toBe(true)
  })

  it("routes the hub, past papers and the builder deep link to their own owners", () => {
    expect(owner("/student/practice")).toEqual({ path: "practice", title: "Practice" })
    expect(owner("/student/practice/papers")).toEqual({ path: "practice/papers", title: "Past papers" })
    expect(owner("/student/practice/0625")).toEqual({ path: "practice/:subjectCode", title: "Practice" })
  })

  it("leaves the set, result and print routes to their own screens", () => {
    expect(owner("/student/practice/set/abc-123").path).toBe("practice/set/:assignmentId")
    expect(owner("/student/practice/result/abc-123").path).toBe("practice/result/:assignmentId")
    expect(owner("/student/practice/print/abc-123").path).toBe("practice/print/:assignmentId")
  })

  it("never reads 'papers' as a subject code for the sidebar", () => {
    expect(currentSubjectCode("/student/practice/papers")).toBeNull()
    expect(currentSubjectCode("/student/practice/0625")).toBe("0625")
  })

  it("treats past papers as a drill-in, not a tab root, so it keeps a back path", () => {
    expect(isStudentSubjectRoot("/student/practice/papers")).toBe(false)
    expect(isStudentSubjectRoot("/student/practice/0625")).toBe(true)
  })
})
