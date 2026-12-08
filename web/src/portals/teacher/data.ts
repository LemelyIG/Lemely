/*
 * Teacher portal config — NOT mock data. What remains here after P3.8 chunk c
 * is real, hand-authored navigation/UI config that has nothing to do with the
 * Claude Design mock's stubbed numbers: `navItems` (the sidebar route list,
 * consumed by `portals/teacher/index.tsx`) and the `StatCard` interface
 * (consumed by `portals/teacher/components/StatCard.tsx`). Both are imported
 * by real screens today, not scaffolding for one this build hasn't reached.
 *
 * Every mock-data export that used to live here is gone. P3.7 chunk B moved
 * Overview/Classes onto real data and deleted the arrays only they consumed
 * (`recentClasses`, `classStats`/`mastery`/`distribution`/`bubble`/
 * `students`). Chunk c (T-09) deletes the last of them — `Difficulty`,
 * `difficulties`, `difficultyNote`, `predictedAvg`, `defaultTopics`,
 * `QuestionPool`, `pools`, `defaultPools`, `PreviewQuestion`, `preview`,
 * `estMinutes` — which `Quizzes.tsx` alone rendered before it was rebuilt
 * against `GET /teacher/quizzes` and the rest of the real quiz-builder API
 * (`useTeacherApi.ts`). **Correction to `BUILD/STATE.md`'s P3.8 plan**: it
 * says "data.ts should be gone by the end of chunk c" — that predates
 * anyone checking `navItems`/`StatCard`'s other two importers; deleting the
 * file now would break both. See the phase report.
 */

import { isTabRoot, titleLevelFor } from "@/components/shell/largeTitle"

/* ── Sidebar ─────────────────────────────────────────────────────────────── */

export interface NavItem {
  to: string
  label: string
  /** Which phosphor icon renders in the sidebar. */
  icon:
    | "overview"
    | "grading"
    | "review"
    | "classes"
    | "atRisk"
    | "schemes"
    | "quizzes"
    | "tutoring"
    | "announcements"
    | "notifications"
    | "settings"
    | "team"
    | "billing"
    | "deleted"
  /** Index route match (Overview lives at /teacher). */
  end?: boolean
  /** A live count rendered beside the label. `"unread-notifications"` is the
   * inbox's own count; `"review-queue"` (Task 9, C3d) is the open
   * review-queue depth (`useReviewQueueCount`), rendered only when > 0. */
  badge?: "unread-notifications" | "review-queue"
}

/*
 * P3.1 (DECISION D1.2, defaulted-approved on timeout): "Review" is new here.
 *
 * The confidence-review queue is the product's stated positioning — marking
 * that hands back what it is unsure about instead of guessing — and it is the
 * only mechanism that makes the accuracy numbers defensible. It nevertheless
 * had no persistent navigation of any kind. `/teacher/review` was reachable
 * only through conditional CTAs on two other screens, which means it was
 * reachable only when those screens decided there was something to review. A
 * teacher could not go and check whether the queue was empty; they could only
 * be told it was not.
 *
 * It sits directly after Papers because that is the order the work happens
 * in: mark the papers, then look at what marking flagged.
 */
export const navItems: NavItem[] = [
  { to: "/teacher", label: "Overview", icon: "overview", end: true },
  { to: "/teacher/papers", label: "Papers", icon: "grading" },
  { to: "/teacher/review", label: "Review", icon: "review", badge: "review-queue" },
  // `end: true`: without it this row also matched `/teacher/classes/:id`, so
  // opening a class from "Your classes" below highlighted both rows at once.
  { to: "/teacher/classes", label: "Classes", icon: "classes", end: true },
  { to: "/teacher/at-risk", label: "At-risk students", icon: "atRisk" },
  { to: "/teacher/schemes", label: "Mark schemes", icon: "schemes" },
  { to: "/teacher/quizzes", label: "AI quizzes", icon: "quizzes" },
  { to: "/teacher/tutoring", label: "Tutoring", icon: "tutoring" },
  { to: "/teacher/announcements", label: "Announcements", icon: "announcements" },
  // The inbox carries its unread count (push-delivery spec §6): at_risk_alert
  // is the one notification a teacher receives, and it is the one that asks
  // for action.
  {
    to: "/teacher/notifications",
    label: "Notifications",
    icon: "notifications",
    badge: "unread-notifications",
  },
  // Seats and assistants sit just above billing: seats are what the plan buys.
  { to: "/teacher/team", label: "Seats and assistants", icon: "team" },
  // Settings moves into the primary nav from the footer's plain link (P5.9
  // chunk D's placement is superseded here): a route under /teacher with a
  // real active state belongs beside the rest of this teacher's sections
  // rather than set apart as an account-level afterthought.
  { to: "/teacher/billing", label: "Plan and billing", icon: "billing" },
  { to: "/teacher/settings", label: "Settings", icon: "settings" },
  // R2/D4: the same full recovery surface the student portal gives its own
  // deletion flow, not a hidden safety net reachable only from a toast.
  { to: "/teacher/deleted", label: "Recently deleted", icon: "deleted" },
]

/* ── Breadcrumb trail (P3.1 / DECISION D1.5) ─────────────────────────────── */

export interface TrailCrumb {
  label: string
  /** Absent on the crumb for the current page: you do not link to where you are. */
  to?: string
}

/**
 * Resolve the breadcrumb trail for a teacher pathname.
 *
 * A pure function in the data module rather than logic inside the layout
 * component, for the reason the student portal's `resolveCrumb` records the
 * hard way: while it lived inside a React module no test could reach it, and a
 * route whose crumb silently fell through to a wrong-but-plausible default
 * ("Home") tripped no typecheck, no axe rule and no threshold. The teacher
 * trail has more branches than that one did, so it gets unit tests instead.
 *
 * Two rules the labels follow:
 *
 * 1. **No interpolated ids.** `/teacher/students/:studentId` resolves to "This
 *    student", not to the UUID and not to a fetched display name. A UUID is
 *    noise, and resolving the name would make navigation chrome depend on a
 *    request that can be pending or fail — the trail has to be right on first
 *    paint or it is not a wayfinding aid. The crumb's job here is the link
 *    *back* to the roster, which is correct without knowing the name.
 * 2. **Every intermediate crumb links somewhere real.** A crumb that renders
 *    as inert text is worse than no crumb, because it looks like a way back
 *    and is not. Where a level has no listing route of its own it is left out
 *    of the trail rather than rendered dead.
 */
export function resolveTrail(pathname: string): TrailCrumb[] {
  const root: TrailCrumb = { label: "Overview", to: "/teacher" }

  // Normalised once so a trailing slash cannot miss every arm below.
  const path = pathname.replace(/\/+$/, "") || "/teacher"

  if (path === "/teacher") return [{ label: "Overview" }]

  const find = (to: string) => navItems.find((item) => item.to === to)?.label

  // Flat sections: one hop from Overview, label taken from the nav list so the
  // trail and the sidebar can never disagree about what a section is called.
  const flat = find(path)
  if (flat) return [root, { label: flat }]

  // The upload screen is reached from the header button, not a nav row, so `find` misses it.
  if (path === "/teacher/upload") return [root, { label: "Mark papers" }]
  // One paper's marking board, opened from the upload list; "Mark papers" is the way back.
  if (/^\/teacher\/upload\/[^/]+$/.test(path)) {
    return [root, { label: "Mark papers", to: "/teacher/upload" }, { label: "This paper" }]
  }
  // The marking console is not a nav item (Papers is), so it is not a flat section above. It is reached from
  // the Papers screens, and a teacher leaving it is going back to them.
  if (path === "/teacher/grading") {
    return [root, { label: "Papers", to: "/teacher/papers" }, { label: "Mark papers" }]
  }

  const reviewItem = path.match(/^\/teacher\/review\/[^/]+$/)
  if (reviewItem) {
    return [root, { label: "Review", to: "/teacher/review" }, { label: "This item" }]
  }

  if (path === "/teacher/settings/devices") {
    return [
      root,
      { label: "Settings", to: "/teacher/settings" },
      { label: "Account and devices" },
    ]
  }

  if (path === "/teacher/settings/notifications") {
    return [root, { label: "Settings", to: "/teacher/settings" }, { label: "Notifications" }]
  }

  const billingChild = path.match(/^\/teacher\/billing\/(plans|history|receipts)$/)
  if (billingChild) {
    const label = { plans: "Plans", history: "Usage history", receipts: "Receipts" }[
      billingChild[1] as "plans" | "history" | "receipts"
    ]
    return [root, { label: "Plan and billing", to: "/teacher/billing" }, { label }]
  }

  // Tutoring (T-16 to T-18, T-21): one hop below the "Tutoring" section, which is a
  // nav item and so resolves above as a flat section.
  const tutoringTitles: Record<string, string> = {
    "/teacher/tutoring/profile": "Tutor profile",
    "/teacher/tutoring/availability": "Weekly availability",
    "/teacher/tutoring/preview": "Profile preview and reviews",
    "/teacher/tutoring/students": "My students",
  }
  const tutoringPage = tutoringTitles[path]
  if (tutoringPage) {
    return [root, { label: "Tutoring", to: "/teacher/tutoring" }, { label: tutoringPage }]
  }
  if (/^\/teacher\/tutoring\/sessions\/[^/]+$/.test(path)) {
    return [root, { label: "Tutoring", to: "/teacher/tutoring" }, { label: "This session" }]
  }
  if (/^\/teacher\/tutoring\/students\/[^/]+$/.test(path)) {
    return [
      root,
      { label: "Tutoring", to: "/teacher/tutoring" },
      { label: "My students", to: "/teacher/tutoring/students" },
      { label: "This student" },
    ]
  }

  const classAnalytics = path.match(/^\/teacher\/classes\/([^/]+)\/analytics$/)
  if (classAnalytics) {
    return [
      root,
      { label: "Classes", to: "/teacher/classes" },
      { label: "This class", to: `/teacher/classes/${classAnalytics[1]}` },
      { label: "Analytics" },
    ]
  }

  const classDetail = path.match(/^\/teacher\/classes\/[^/]+$/)
  if (classDetail) {
    return [root, { label: "Classes", to: "/teacher/classes" }, { label: "This class" }]
  }

  const classPapers = path.match(/^\/teacher\/classes\/([^/]+)\/papers$/)
  if (classPapers) {
    return [
      root,
      { label: "Classes", to: "/teacher/classes" },
      { label: "This class", to: `/teacher/classes/${classPapers[1]}` },
      { label: "Papers" },
    ]
  }

  // One marked exam. The exam screen hides its own back link below md (the app bar's back is the way
  // out on a phone), so the crumb before this one is where that back goes: the class's papers.
  const classExam = path.match(/^\/teacher\/classes\/([^/]+)\/papers\/[^/]+$/)
  if (classExam) {
    return [
      root,
      { label: "Classes", to: "/teacher/classes" },
      { label: "This class", to: `/teacher/classes/${classExam[1]}` },
      { label: "Papers", to: `/teacher/classes/${classExam[1]}/papers` },
      { label: "This exam" },
    ]
  }

  // Reached by drilling in from a class roster or the at-risk list, and until
  // P3.1 it rendered no route back to either. There is no students *listing*
  // route to point the middle crumb at, so the trail is two levels, not a
  // three-level one with a dead middle.
  const studentDetail = path.match(/^\/teacher\/students\/[^/]+$/)
  if (studentDetail) return [root, { label: "This student" }]

  const quizResults = path.match(
    /^\/teacher\/quizzes\/([^/]+)\/assignments\/[^/]+\/results$/,
  )
  if (quizResults) {
    return [
      root,
      { label: "AI quizzes", to: "/teacher/quizzes" },
      { label: "This quiz", to: `/teacher/quizzes/${quizResults[1]}` },
      { label: "Results" },
    ]
  }

  const quizBuilder = path.match(/^\/teacher\/quizzes\/[^/]+$/)
  if (quizBuilder) {
    return [root, { label: "AI quizzes", to: "/teacher/quizzes" }, { label: "This quiz" }]
  }

  // An unmatched teacher path is a route this function has not been taught.
  // Returning the root alone renders no trail at all (the layout hides a
  // one-crumb trail), which is the honest outcome: no claim about where you
  // are beats a confident wrong one.
  return [root]
}

/**
 * Whether the "Classes" nav row should read as active for the given pathname.
 *
 * `navItems`'s own `end: true` on this row means NavLink's default `isActive`
 * fires only on the exact `/teacher/classes` path, deliberately, so opening a
 * class from "Your classes" below highlights that class's own row instead of
 * this one. But "Your classes" (`ClassesNavSection`) is capped at 5, so a
 * class beyond the cap has no row of its own to highlight — and with `end:
 * true` this row does not pick it up either, leaving no active row anywhere
 * in the sidebar while a class screen is open. This function is that
 * fallback: true on the exact classes path, and also true on a class (or its
 * `/analytics` child) that is not among the ids currently rendered as rows,
 * so "Classes" itself carries the marker for a class the sidebar cannot show
 * individually. It stays false for a class that IS one of the visible rows,
 * so the two active markers never appear together.
 */
export function classesItemActive(pathname: string, visibleClassIds: string[]): boolean {
  const path = pathname.replace(/\/+$/, "") || pathname
  if (path === "/teacher/classes") return true
  const match = path.match(/^\/teacher\/classes\/([^/]+)(?:\/analytics)?$/)
  if (!match) return false
  return !visibleClassIds.includes(match[1])
}

/*
 * The Papers tab and row. `/teacher/papers` is where the nav item points, but a teacher with one class is sent
 * straight on to that class's papers (the one-class shortcut in `PapersHome`), and the marking console lives at
 * `/teacher/grading`. Those pages are the Papers section too, so Papers lights there; and because
 * `/teacher/classes/:id/papers` sits under the Classes prefix, Classes has to be held off it.
 */

const trimmed = (pathname: string) => pathname.replace(/\/+$/, "") || pathname

/**
 * Whether the teacher has exactly one class, the only case where `/teacher/papers` forwards on to a class's papers.
 * `undefined` (the class list still loading, or failed) is not one: a page then reads as a drill-in, which only
 * ever costs a back arrow, where wrongly reading as a tab root would strand the teacher with none.
 */
export function hasSingleClass(classes: readonly unknown[] | undefined): boolean {
  return classes?.length === 1
}

/**
 * The landing a Papers tap ends on for a teacher with one class: that class's papers listing. For a teacher with
 * several classes the same URL is a drill-in from the Papers class picker, so it is not a landing.
 */
export function isPapersLanding(pathname: string, singleClass: boolean): boolean {
  return singleClass && /^\/teacher\/classes\/[^/]+\/papers$/.test(trimmed(pathname))
}

/**
 * Pages that belong to the Papers tab: its own screens, a class's papers (the listing and the exams under it),
 * and the marking console. Lights the Papers tab and row.
 */
export function isPapersSection(pathname: string): boolean {
  const path = trimmed(pathname)
  return (
    path === "/teacher/grading" ||
    /^\/teacher\/papers(\/|$)/.test(path) ||
    /^\/teacher\/classes\/[^/]+\/papers(\/|$)/.test(path)
  )
}

/**
 * The Papers pages that are a tab's first stop, with the large title and no back arrow: the class papers listing
 * (where the one-class shortcut lands) and the marking console. An exam below the listing is a drill-in and
 * keeps its back arrow, so it is lit but not a root. `/teacher/papers` itself is a tab path already.
 *
 * Only for a teacher with one class: with several, both pages are reached from the Papers class picker, so they
 * keep their back arrow and a Papers re-tap pops to `/teacher/papers`. They still light the Papers tab.
 */
export function isPapersRoot(pathname: string, singleClass: boolean): boolean {
  return isPapersLanding(pathname, singleClass) || (singleClass && trimmed(pathname) === "/teacher/grading")
}

/**
 * Where the top bar's back arrow goes when there is no history to pop (a deep link): a Papers page belongs under
 * Papers, so it falls back to the picker rather than to Overview.
 */
export function teacherBackFallback(pagePath: string): string {
  return isPapersSection(pagePath) ? "/teacher/papers" : "/teacher"
}

/**
 * Whether the Classes tab reads as active: the listing and a class's own pages, but not that class's papers,
 * which belong to Papers. The tab sets `end` and takes its prefix match from here, since the router's own
 * prefix match cannot leave `/teacher/classes/:id/papers` out.
 */
export function isClassesSection(pathname: string): boolean {
  const path = trimmed(pathname)
  return (path === "/teacher/classes" || path.startsWith("/teacher/classes/")) && !isPapersSection(path)
}

/**
 * What a bottom tab adds to the router's own match: Papers also lights for a class's papers and the marking
 * console, and Classes is held off a class's papers. `undefined` leaves a tab to the router alone.
 */
export function teacherTabActive(tabId: string, pathname: string): boolean | undefined {
  if (tabId === "papers") return isPapersSection(pathname)
  if (tabId === "classes") return isClassesSection(pathname)
  return undefined
}

/**
 * The top bar's title level for a page: a tab root (large title, no back arrow) or a drill-in. A bottom tab's own
 * path is a root, and so are the Papers pages that stand in as that tab's first stop.
 */
export function teacherTitleLevel(
  pagePath: string,
  tabPaths: readonly string[],
  singleClass: boolean,
): "root" | "detail" {
  return titleLevelFor(
    resolveTrail(pagePath),
    isTabRoot(pagePath, tabPaths, (path) => isPapersRoot(path, singleClass)),
  )
}

/* ── Shared stat card ────────────────────────────────────────────────────── */

export interface StatCard {
  k: string
  v: string
  unit?: string
  foot?: string
  /** Semantic colour of the big number. */
  valueTone?: "t1" | "accent" | "err"
  /** Semantic colour of the footnote. */
  footTone?: "t2" | "ok" | "err"
}
