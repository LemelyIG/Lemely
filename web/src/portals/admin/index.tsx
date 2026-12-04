/* Hallmark · pre-emit critique: P4 H4 E4 S5 R4 V4 */
import type { RouteObject } from "react-router-dom"
import { lazy, Suspense, useState } from "react"
import { Link, useLocation } from "react-router-dom"
import {
  SquaresFour,
  Armchair,
  Buildings,
  ChalkboardTeacher,
  UsersThree,
  Gauge,
  ClipboardText,
  FlowArrow,
  GraduationCap,
  ChatText,
  Flag,
  Receipt,
  ListChecks,
  Books,
  ClockCounterClockwise,
  RocketLaunch,
  Robot,
  Gear,
  type Icon,
} from "@phosphor-icons/react"
import { useQueryClient } from "@tanstack/react-query"
import { Avatar } from "@/components/ui/avatar"
import { BrandLockup } from "@/components/ui/brand-lockup"
import { ErrorBoundary } from "@/components/ui/error-boundary"
import { portalErrorFallback } from "@/components/route-error"
import { NavDrawer, NavDrawerTrigger } from "@/components/ui/nav-drawer"
import { SidebarNav, type NavShellItem } from "@/components/ui/nav-shells"
import { OfflineBanner } from "@/components/ui/offline-banner"
import { VerifyEmailBanner } from "@/components/ui/verify-email-banner"
import { PhoneBannerSlot } from "@/components/ui/phone-banner-slot"
import { SkipLink, MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { RouteSkeleton } from "@/components/ui/route-skeleton"
import { ScreenOutlet } from "@/components/ui/screen-outlet"
import { PortalNotFound } from "@/portals/misc/NotFound"
import { Breadcrumbs } from "@/components/ui/breadcrumbs"
import { isAdminHost } from "@/lib/adminEnv"
import { useProfile } from "@/lib/hooks/useMeApi"
import { cn } from "@/lib/utils"
import { EnvPill } from "@/components/ui/env-pill"
import { AdminSignOut } from "./AdminSignOut"
import { DangerBar } from "./environment/DangerBar"
import {
  platformNavItems,
  resolveAdminTrail,
  schoolNavItems,
  type AdminLane,
  type AdminNavItem,
} from "./data"

/*
 * The two admin lanes (P4.7, D1.6: "fully build the required screens and
 * completely wire them"). One shell, two route subtrees, each guarded to a
 * single role in `routes.tsx`.
 *
 * `data-portal="teacher"` on the layout root is deliberate and is the one thing
 * in this file worth arguing about. DESIGN.md gives each portal an accent, and
 * the admin lanes are new. Minting a fifth accent for them would say these
 * screens are a different *product*; they are not. They are the staff side of
 * the same one, at a different altitude, and UI spec 4.10's own note for the
 * platform console is "utilitarian, function over polish, but consistent with
 * the system". Sharing the teacher palette is that consistency, and it is also
 * literally true for a school admin, who moves between `/school` and `/teacher`
 * inside one session.
 */

const SchoolDashboard = lazy(() =>
  import("./screens/SchoolDashboard").then((m) => ({ default: m.SchoolDashboard })),
)
const Seats = lazy(() => import("./screens/Seats").then((m) => ({ default: m.Seats })))
const Teachers = lazy(() => import("./screens/Teachers").then((m) => ({ default: m.Teachers })))
const Classes = lazy(() => import("./screens/Classes").then((m) => ({ default: m.Classes })))
const PlatformConsole = lazy(() =>
  import("./screens/PlatformConsole").then((m) => ({ default: m.PlatformConsole })),
)
const Activations = lazy(() =>
  import("./screens/Activations").then((m) => ({ default: m.Activations })),
)
// Lazy like every screen here: the index bundle sits close to its budget.
const ReferenceData = lazy(() =>
  import("./screens/reference/ReferenceData").then((m) => ({ default: m.ReferenceData })),
)
// Production writes and the confirmation kit load only on this screen.
const Releases = lazy(() =>
  import("./screens/releases/Releases").then((m) => ({ default: m.Releases })),
)
// Automations and their run reports load only on their own screen.
const Automations = lazy(() =>
  import("./screens/automations/Automations").then((m) => ({ default: m.Automations })),
)
const PipelineHealth = lazy(() =>
  import("./screens/PipelineHealth").then((m) => ({ default: m.PipelineHealth })),
)
const MarkingRetries = lazy(() =>
  import("./screens/MarkingRetries").then((m) => ({ default: m.MarkingRetries })),
)
const Waitlist = lazy(() => import("./screens/Waitlist").then((m) => ({ default: m.Waitlist })))
const MissingPages = lazy(() => import("./screens/MissingPages").then((m) => ({ default: m.MissingPages })))
const Schools = lazy(() => import("./screens/Schools").then((m) => ({ default: m.Schools })))
const TutorQueue = lazy(() =>
  import("./screens/tutoring/TutorQueue").then((m) => ({ default: m.TutorQueue })),
)
const TutorApplication = lazy(() =>
  import("./screens/tutoring/TutorApplication").then((m) => ({ default: m.TutorApplication })),
)
const Moderation = lazy(() =>
  import("./screens/tutoring/Moderation").then((m) => ({ default: m.Moderation })),
)
const TutoringReports = lazy(() =>
  import("./screens/tutoring/Reports").then((m) => ({ default: m.Reports })),
)
const TutoringReportDetail = lazy(() =>
  import("./screens/tutoring/ReportDetail").then((m) => ({ default: m.ReportDetail })),
)

const BillingLayout = lazy(() =>
  import("./screens/billing/BillingLayout").then((m) => ({ default: m.BillingLayout })),
)
const BillingCustomers = lazy(() =>
  import("./screens/billing/Customers").then((m) => ({ default: m.Customers })),
)
const BillingCustomerDetail = lazy(() =>
  import("./screens/billing/CustomerDetail").then((m) => ({ default: m.CustomerDetail })),
)
const BillingCatalogue = lazy(() =>
  import("./screens/billing/Catalogue").then((m) => ({ default: m.Catalogue })),
)
const BillingPayments = lazy(() =>
  import("./screens/billing/Payments").then((m) => ({ default: m.Payments })),
)
const BillingMargin = lazy(() =>
  import("./screens/billing/Margin").then((m) => ({ default: m.Margin })),
)
const BillingHealth = lazy(() =>
  import("./screens/billing/Health").then((m) => ({ default: m.Health })),
)

const NAV_ICON: Record<AdminNavItem["icon"], Icon> = {
  dashboard: SquaresFour,
  // A seat is a chair. The glyph is the literal object the quota counts, which
  // is clearer here than an abstract "capacity" meter would be.
  seats: Armchair,
  teachers: ChalkboardTeacher,
  classes: UsersThree,
  console: Gauge,
  activations: ClipboardText,
  pipeline: FlowArrow,
  tutors: GraduationCap,
  moderation: ChatText,
  reports: Flag,
  billing: Receipt,
  waitlist: ListChecks,
  reference: Books,
  // A run being wound back and tried again: the retry is the whole screen.
  marking: ClockCounterClockwise,
  releases: RocketLaunch,
  automations: Robot,
  missingPages: Gear,
}

/*
 * Packet B3 (Task 4): rows now render through the shared `SidebarNav`
 * primitive (`AdminNav` below) rather than this file's own copy of the
 * active-row/focus-ring/touch-floor styling — the third portal to carry that
 * exact recipe (student, teacher, admin) is what made it worth sharing.
 * `SidebarNav`'s `NavShellItem.icon` is a static `ReactNode`, so the
 * active-row fill-weight swap this component used to do per-render is no
 * longer expressed here; a flat icon reads the row's active state from the
 * accent margin, raised sheet and ink weight the shared component already
 * carries — three signals, not four.
 */

/**
 * Sidebar identity block. `GET /api/me/profile`, same as the teacher portal's.
 *
 * The role line matters more here than it does there. These two lanes look
 * alike and an administrator may hold an account on either, so the subtitle is
 * the one place the screen says which kind of administrator is signed in.
 */
function UserBlock() {
  const { data, isPending, isError } = useProfile()

  if (isPending || isError || !data) {
    return (
      <div className="flex items-center gap-2.5 px-0.5 text-body-sm text-on-surface-variant">
        {isPending ? "Loading…" : "Signed in"}
      </div>
    )
  }

  const name = data.displayName ?? data.email.split("@")[0]
  const roleLabel = data.role
    .split("_")
    .map((w) => w[0].toUpperCase() + w.slice(1))
    .join(" ")

  return (
    <div className="flex items-center gap-2.5">
      <Avatar name={name} src={data.avatarUrl ?? undefined} size="sm" />
      <div className="min-w-0">
        <div className="truncate text-body-sm font-medium text-on-surface">{name}</div>
        <div className="text-body-sm text-on-surface-variant">{roleLabel}</div>
      </div>
    </div>
  )
}

/**
 * Nav list, shared by the desktop aside and the mobile drawer.
 *
 * One list rendered twice, never two lists: navigation that exists at one width
 * and not another is the defect P3.1 fixed portal-wide, and a second copy is
 * how it comes back.
 */
function AdminNav({ lane }: { lane: AdminLane }) {
  const items = lane === "school" ? schoolNavItems : platformNavItems
  const shellItems: NavShellItem[] = items.flatMap((item, index) => {
    const Glyph = NAV_ICON[item.icon]
    const own: NavShellItem = {
      id: item.to,
      to: item.to,
      end: item.end,
      label: item.label,
      icon: <Glyph size={16} aria-hidden="true" />,
    }
    // Task 22 (D7.8): `/platform/schools` is registered on
    // `platformAdminRoute` below, in this same file. Its nav entry is
    // injected here instead of living in `platformNavItems` (`./data.ts`)
    // because that file sits outside this task's file allowlist while other
    // agents are editing the surfaces it describes. Placed right after the
    // dashboard entry — "look at the console, then go provision a school" is
    // the same "look, then provision" ordering `schoolNavItems` already uses
    // for its own lane (Dashboard, then Seats). `resolveAdminTrail` in
    // data.ts does not know this path either, so the mobile breadcrumb falls
    // back to its own documented behaviour for an unmatched path (the lane
    // root alone, no second crumb) rather than showing a wrong one — a
    // disclosed gap, not a silent one; see Task 22's report.
    if (lane === "platform" && index === 0) {
      return [
        own,
        {
          id: "/platform/schools",
          to: "/platform/schools",
          label: "Schools",
          icon: <Buildings size={16} aria-hidden="true" />,
        },
      ]
    }
    return [own]
  })

  return (
    <SidebarNav
      aria-label={lane === "school" ? "School admin sections" : "Platform admin sections"}
      items={shellItems}
    />
  )
}

/**
 * Account link, plus — for a school admin only — the way into the teacher
 * portal.
 *
 * That cross-link is not a convenience, it is the honest half of this surface.
 * A school admin holds the teacher API's roles for their own school, so
 * `/teacher` genuinely works for them: it is where marking review, class
 * analytics and school-wide announcements live, and none of those are rebuilt
 * here. Leaving it out would have quietly *removed* working capability in the
 * name of giving them a home screen.
 *
 * A platform admin gets no such link, because for them `/teacher` is guarded
 * shut and every panel behind it would be empty by design (see `./data.ts`).
 */
function SidebarFooter({ lane }: { lane: AdminLane }) {
  return (
    <div className="flex flex-col gap-3">
      {lane === "school" ? (
        /* P6.1: both of these were one long sentence inside a ~219px sidebar,
           so the clickable text always broke across two lines — the thing §6
           bans outright, and measured here at every width from 320 to 768. The
           label is now one line and the detail is a second line inside the same
           link, so the whole block stays one target and nothing that reads as
           part of the link is untappable. Shortening the sentence instead would
           have cost a school admin the only statement of what is behind a
           destination they have never visited. */
        <Link
          to="/teacher"
          className="flex flex-col justify-center gap-0.5 rounded-sm px-0.5 pointer-coarse:min-h-11 text-body-sm text-on-surface-variant transition-colors hover:text-on-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
        >
          <span className="whitespace-nowrap">Teaching tools &rarr;</span>
          <span className="text-body-sm text-on-surface-variant">
            Marking, review, announcements
          </span>
        </Link>
      ) : null}
      <Link
        to="/settings/devices"
        className="flex flex-col justify-center gap-0.5 rounded-sm px-0.5 pointer-coarse:min-h-11 text-body-sm text-on-surface-variant transition-colors hover:text-on-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
      >
        <span className="whitespace-nowrap">Your account &rarr;</span>
        <span className="text-body-sm text-on-surface-variant">Devices and notifications</span>
      </Link>
      <UserBlock />
      <AdminSignOut />
    </div>
  )
}

const LazyEnvSwitch = lazy(() =>
  import("./environment/EnvSwitch").then((m) => ({ default: m.EnvSwitch })),
)

function EnvSwitch() {
  return (
    <Suspense fallback={null}>
      <LazyEnvSwitch />
    </Suspense>
  )
}

/** The environment switch and its production warnings: the platform lane on the admin host, nowhere else. */
function hasEnvChrome(lane: AdminLane): boolean {
  return lane === "platform" && isAdminHost()
}

function Sidebar({ lane }: { lane: AdminLane }) {
  const envChrome = hasEnvChrome(lane)
  return (
    // A well, per DESIGN.md §3.1: `--paper-sunk`'s stated use is "sidebars,
    // table headers, code blocks, inset areas".
    <aside
      className={cn(
        "hidden sidebar:flex w-sidebar flex-none bg-surface-container-low border-e border-outline-variant px-4 py-[22px] flex-col gap-[26px] sticky top-0 h-screen",
        envChrome && "lm-admin-tint",
      )}
    >
      {/* The lane name sits under the wordmark rather than replacing it. An
          administrator needs to know which console they are in — the two
          look alike and the nav lists are short — but they are still in
          Lemely, and a sidebar that says only "Platform" reads like a
          different application. */}
      <BrandLockup className="px-2">
        <div className="text-eyebrow text-on-surface-variant">
          {lane === "school" ? "School admin" : "Platform admin"}
        </div>
      </BrandLockup>

      {envChrome ? <EnvSwitch /> : null}

      <div className="lm-scroll min-h-0 flex-1 overflow-y-auto">
        <AdminNav lane={lane} />
      </div>

      <div className="mt-auto border-t border-outline-variant pt-[14px]">
        <SidebarFooter lane={lane} />
      </div>
    </aside>
  )
}

/**
 * Mobile chrome (below `md`, where the aside does not exist): the menu trigger
 * and the breadcrumb trail on one sticky row.
 *
 * The bar is mobile-only because above `md` the sidebar carries the mark and
 * the menu button has nothing to open. The trail itself renders at every width.
 */
function AdminTopBar({ lane, onOpenNav }: { lane: AdminLane; onOpenNav: () => void }) {
  const location = useLocation()
  const trail = resolveAdminTrail(location.pathname, lane)

  return (
    <div className="lm-app-header lm-app-header-pt-2.5 lm-nav-chrome sticky top-0 z-nav flex min-h-14 items-center gap-3 border-b border-outline-variant bg-surface/80 px-page-mobile pb-2.5 backdrop-blur-nav md:px-page-desktop">
      <NavDrawerTrigger
        onClick={onOpenNav}
        label={lane === "school" ? "Open school admin navigation" : "Open platform navigation"}
        className="-ms-2 sidebar:hidden"
      />
      {/* One crumb means the trail is just the page's own name, which the page
          heading already says. Rendering nothing beats repeating the <h1>. */}
      {trail.length > 1 ? <Breadcrumbs items={trail} /> : null}
      {hasEnvChrome(lane) ? <EnvPill className="ms-auto sidebar:hidden" /> : null}
    </div>
  )
}

function AdminLayout({ lane }: { lane: AdminLane }) {
  const [navOpen, setNavOpen] = useState(false)
  // Only read here for `ErrorBoundary`'s `resetKey` below — `AdminTopBar`
  // calls `useLocation()` independently for its own breadcrumb trail.
  const location = useLocation()
  const queryClient = useQueryClient()
  const envChrome = hasEnvChrome(lane)
  const topBar = <AdminTopBar lane={lane} onOpenNav={() => setNavOpen(true)} />

  return (
    // `bg-surface`: the shell owns its own ground rather than depending on
    // `body`'s paint showing through.
    <div data-portal="teacher" className="flex min-h-dvh bg-surface">
      <SkipLink />
      <Sidebar lane={lane} />

      <NavDrawer
        open={navOpen}
        onClose={() => setNavOpen(false)}
        title="Lemely"
        footer={<SidebarFooter lane={lane} />}
      >
        {envChrome ? (
          <div className="flex flex-col gap-5">
            <EnvSwitch />
            <AdminNav lane={lane} />
          </div>
        ) : (
          <AdminNav lane={lane} />
        )}
      </NavDrawer>

      <div className={cn("flex-1 min-w-0 flex flex-col", envChrome && "lm-admin-tint lm-admin-frame")}>
        {envChrome ? (
          // One sticky block, so the bar and the top bar never cover each other.
          <div className="sticky top-0 z-nav flex flex-col">
            {topBar}
            <DangerBar className="sidebar:order-first" />
          </div>
        ) : (
          topBar
        )}
        {/* `<main>` is the content area only, not the whole column: the skip
            link's target must not contain the navigation it skips. */}
        <main
          id={MAIN_CONTENT_ID}
          tabIndex={-1}
          className="flex-1 min-w-0 overflow-x-hidden w-full max-w-app px-page-mobile py-6 md:px-page-tablet lg:px-page-desktop lg:py-8 focus:outline-none"
        >
          {/* PR 2 part C: offline recovery banner, above the Suspense/
              ErrorBoundary content it sits over — it renders nothing while
              online, so its own `mb-6` is the only spacing this adds. */}
          <OfflineBanner
            onRetry={() =>
              void queryClient.refetchQueries({
                type: "active",
                predicate: (query) => query.state.status === "error",
              })
            }
          />
          {/* Below the offline strip on purpose: connectivity is the transient,
              self-healing message and belongs on top, while this is a standing fact
              about the account. Renders nothing, and no margin either, unless the
              profile has resolved and says the address is unverified. */}
          <VerifyEmailBanner />
          {/* UD-11: renders nothing unless the profile says there is no phone number on file. */}
          <PhoneBannerSlot />
          <Suspense fallback={<RouteSkeleton />}>
            {/* PR 1B fulfils `routes.tsx`'s note ("Phase 4 places those as it
                rebuilds each surface") for both admin lanes: a render crash
                in one screen stays inside this content slot rather than
                taking the sidebar down with it or falling out to the
                top-level `errorElement`. Inside `Suspense` so a failed chunk
                load and a render throw both land in this boundary.
                `resetKey={location.pathname}` clears a caught error on
                navigation. */}
            <ErrorBoundary
              label="This page"
              resetKey={location.pathname}
              fallback={portalErrorFallback}
            >
              <ScreenOutlet />
            </ErrorBoundary>
          </Suspense>
        </main>
      </div>
    </div>
  )
}

/** K-01…K-04. Guarded to `school_admin` in `routes.tsx`. */
export const schoolAdminRoute: RouteObject = {
  path: "school",
  element: <AdminLayout lane="school" />,
  children: [
    // P6.5 · `handle.title` on every child. See `lib/meta/documentMeta.ts`.
    // Both admin lanes prefix their titles ("School ..." / "Platform ..."),
    // because a school_admin holds BOTH this portal and the teacher one and
    // would otherwise have two tabs reading "Classes" that are different
    // screens over different data.
    {
      index: true,
      element: <SchoolDashboard />,
      handle: { title: "School overview", skeleton: "card-grid" },
    },
    {
      path: "seats",
      element: <Seats />,
      handle: { title: "School seats", skeleton: "page-header" },
    },
    {
      path: "teachers",
      element: <Teachers />,
      handle: { title: "School teachers", skeleton: "list" },
    },
    {
      path: "classes",
      element: <Classes />,
      handle: { title: "School classes", skeleton: "card-grid" },
    },
    // Last, so it only matches what nothing above did. An unmatched path here
    // would otherwise fall to the top-level `*` and cost the reader the sidebar
    // (P4.10, `portals/misc/NotFound.tsx`).
    {
      path: "*",
      element: <PortalNotFound />,
      handle: { title: "Page not found", skeleton: "page-header" },
    },
  ],
}

/** X-01…X-03. Guarded to `platform_admin` in `routes.tsx`. */
export const platformAdminRoute: RouteObject = {
  path: "platform",
  element: <AdminLayout lane="platform" />,
  children: [
    {
      index: true,
      element: <PlatformConsole />,
      handle: { title: "Platform console", skeleton: "card-grid" },
    },
    // Task 22 (D7.8): the account graph's missing first link (spec §1.1) —
    // before this route existed, no production code path created a `School`
    // row or a `school_admin` account. Guarded by inheriting the same
    // `RequireAuth allowedRoles={PLATFORM_ADMIN_ROLES}` that `routes.tsx`
    // already wraps around `platformAdminRoute.element`: that wrap is around
    // the layout `<Outlet />` renders every child of this array into, so a
    // new entry here needs no guard of its own, and `web/tests/unit/
    // adminRoutes.test.ts` pins that this stays true in both directions
    // (platform_admin reaches it; the other four roles do not).
    {
      path: "schools",
      element: <Schools />,
      handle: { title: "Platform schools", skeleton: "page-header" },
    },
    // Billing (Paymob phase 08, spec §8). Inherits the platform_admin guard.
    {
      path: "billing",
      element: <BillingLayout />,
      handle: { title: "Platform billing", skeleton: "page-header" },
      children: [
        { index: true, element: <BillingCustomers />, handle: { title: "Billing customers", skeleton: "list" } },
        { path: "customers/:userId", element: <BillingCustomerDetail />, handle: { title: "Billing customer", skeleton: "page-header" } },
        { path: "payments", element: <BillingPayments />, handle: { title: "Billing payments", skeleton: "list" } },
        { path: "catalogue", element: <BillingCatalogue />, handle: { title: "Billing catalogue", skeleton: "page-header" } },
        { path: "margin", element: <BillingMargin />, handle: { title: "Billing money and margin", skeleton: "page-header" } },
        { path: "health", element: <BillingHealth />, handle: { title: "Billing health", skeleton: "page-header" } },
      ],
    },
    {
      path: "activations",
      element: <Activations />,
      handle: { title: "Platform activations", skeleton: "page-header" },
    },
    {
      path: "waitlist",
      element: <Waitlist />,
      handle: { title: "Platform waitlist", skeleton: "list" },
    },
    {
      path: "reference",
      element: <ReferenceData />,
      handle: { title: "Reference data", skeleton: "list" },
    },
    {
      path: "marking",
      element: <MarkingRetries />,
      handle: { title: "Platform marking", skeleton: "list" },
    },
    {
      path: "releases",
      element: <Releases />,
      handle: { title: "Releases", skeleton: "list" },
    },
    {
      path: "automations",
      element: <Automations />,
      handle: { title: "Automations", skeleton: "list" },
    },
    {
      path: "pipeline",
      element: <PipelineHealth />,
      handle: { title: "Pipeline health", skeleton: "page-header" },
    },
    { path: "missing-pages", element: <MissingPages />, handle: { title: "Platform missing pages", skeleton: "card-grid" } },
    // Tutoring marketplace (X-04..X-07). Guarded by the same `platformAdminRoute` wrap.
    {
      path: "tutors",
      element: <TutorQueue />,
      handle: { title: "Platform tutors", skeleton: "list" },
    },
    {
      path: "tutors/:tutorId",
      element: <TutorApplication />,
      handle: { title: "Platform tutor application", skeleton: "page-header" },
    },
    {
      path: "moderation",
      element: <Moderation />,
      handle: { title: "Platform moderation", skeleton: "list" },
    },
    {
      path: "reports",
      element: <TutoringReports />,
      handle: { title: "Platform reports", skeleton: "list" },
    },
    {
      path: "reports/:reportId",
      element: <TutoringReportDetail />,
      handle: { title: "Platform report", skeleton: "page-header" },
    },
    {
      path: "*",
      element: <PortalNotFound />,
      handle: { title: "Page not found", skeleton: "page-header" },
    },
  ],
}
