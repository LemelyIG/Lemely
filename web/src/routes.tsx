import { lazy, Suspense } from "react"
import { RouteSkeleton } from "@/components/ui/route-skeleton"
import { RootOutlet } from "@/components/root-outlet"
import { ScreenFrame } from "@/components/ui/screen-outlet"
import type { RouteObject } from "react-router-dom"
import { Navigate, Outlet, useSearchParams } from "react-router-dom"
import { teacherRoute } from "@/portals/teacher"
import { studentRoute } from "@/portals/student"
import { parentRoute } from "@/portals/parent"
import { marketingRoute, dataHandlingRoute, pricingRoute, publicPageRoutes, waitlistConfirmRoute, MarketingLanding } from "@/portals/marketing"
import { platformAdminRoute, schoolAdminRoute } from "@/portals/admin"
import { isAdminHost } from "@/lib/adminEnv"
import { useAuth } from "@/lib/auth/AuthContext"
import { RequireAuth, portalPathForRole } from "@/lib/auth/RequireAuth"
import { DEFAULT_TITLE, DEFAULT_DESCRIPTION } from "@/lib/meta/documentMeta"
import type { PageMeta } from "@/lib/meta/documentMeta"
import { safeNextPath } from "@/lib/nextPath"
import { DRIFT_BUILD } from "@/lib/nav/exposeRouter"
import { driftStackedDialogsRoute } from "@/lib/nav/driftRoute"
import { AccessGate } from "@/portals/access/AccessGate"
import { ComingSoon } from "@/portals/access/ComingSoon"
/*
 * P3.1 (DECISION D1.4). Deliberately a static import, unlike every screen in
 * this file, which are all `React.lazy`.
 *
 * This component is the router's `errorElement`, so one of the two things it
 * exists to survive is a failed chunk load. A lazily-loaded error screen has
 * to fetch a chunk from the same origin that just failed to serve one, and
 * when that fetch fails too there is nothing left to render the failure with.
 * It is a small screen, and it is the one worth carrying in the entry bundle.
 */
import { NotFound } from "@/portals/misc/NotFound"
import { ScanInbox } from "@/portals/misc/ScanInbox"
/*
 * PR 2 part A2. Static for the identical reason `NotFound` above is: this is
 * the router's `errorElement`, so a lazy import of it would have to fetch a
 * chunk from the same origin a chunk-load failure has already shown cannot be
 * trusted — including the failure this exact screen exists to classify as
 * `new-version` and recover from.
 */
import { RouteErrorScreen } from "@/components/route-error"
/*
 * `/session-ended` (below) is where `RequireAuth` sends a dead session before
 * it has rendered a single portal chunk — the same reasoning, and the same
 * "static, not lazy" answer, as the two imports above.
 */
import { SessionEnded } from "@/portals/misc/SessionEnded"

/*
 * One role-based app. The Teacher (teal), Student (terracotta) and Parent
 * (muted rose) portals are route subtrees, each owning its own layout, nav and
 * screens. The active portal sets data-portal on its layout root so the token
 * layer swaps accent + neutrals (see index.css).
 *
 * Every portal subtree is gated by RequireAuth: no session -> /login; wrong
 * role for the portal -> the portal that does match. Root "/" and both login
 * routes resolve against the session too (see Root/LoginRoute below).
 */

// P6.1b: these four top-level screens sit outside any portal layout (no
// shared chrome to keep painted around them, unlike the three portals below,
// which each wrap their own Outlet in one Suspense boundary — see e.g.
// `portals/student/index.tsx`). With no shared wrapper to hang a single
// boundary off, each lazy element gets its own inline `<Suspense>` at the
// route definition instead of one boundary around the whole router tree —
// that keeps a slow-loading DeviceSettings chunk from blanking an
// already-rendered Login screen if a session is mid-navigation between them.
const Login = lazy(() => import("@/portals/auth/Login").then((m) => ({ default: m.Login })))
const EmailUnsubscribe = lazy(() =>
  import("@/portals/public/EmailUnsubscribe").then((m) => ({ default: m.EmailUnsubscribe })),
)
const DeviceSettings = lazy(() =>
  import("@/portals/settings/DeviceSettings").then((m) => ({ default: m.DeviceSettings })),
)
const NotificationSettings = lazy(() =>
  import("@/portals/settings/NotificationSettings").then((m) => ({
    default: m.NotificationSettings,
  })),
)
const ProfileSettings = lazy(() =>
  import("@/portals/settings/ProfileSettings").then((m) => ({ default: m.ProfileSettings })),
)
const InstallSettings = lazy(() =>
  import("@/portals/settings/InstallSettings").then((m) => ({ default: m.InstallSettings })),
)
const CheckoutReturn = lazy(() =>
  import("@/portals/billing/CheckoutReturn").then((m) => ({ default: m.CheckoutReturn })),
)
const BillingRedirect = lazy(() =>
  import("@/portals/billing/CheckoutReturn").then((m) => ({ default: m.BillingRedirect })),
)

/*
 * Task 19 (spec §4.4) · lazy consts for the five G-02/G-03/G-06/G-07/G-08
 * screens (SignupRoleSelect.tsx, SignupDetails.tsx, VerifyEmail.tsx,
 * PasswordReset.tsx, JoinWithCode.tsx), built and committed ahead of this
 * file and unreachable until something registers a route for them. Six
 * consts rather than five, because `/reset` and `/reset/:token` are two
 * screens exported from one module (`PasswordResetRequest`/
 * `PasswordResetConfirm`, Task 17's "two routes, two views each") while
 * `/signup/student` and `/signup/teacher` go the other way: one component,
 * `SignupDetails`, taking `role` as a prop the route supplies rather than
 * two files (see that component's own module docstring). Likewise
 * `VerifyEmail` and `JoinWithCode` each back two routes on their own,
 * reading the optional route param themselves.
 *
 * Same P6.1b reasoning as the four above, and the same consequence below:
 * each gets its own inline `<Suspense>` at its route definition rather than
 * a shared boundary, because there is still no portal layout here to hang
 * one off. A first-time visitor moving from `/signup` to `/signup/student`
 * on a slow connection should not have the role-select screen it already
 * painted go blank while the details screen's chunk loads in behind it.
 */
const SignupRoleSelect = lazy(() =>
  import("@/portals/auth/SignupRoleSelect").then((m) => ({ default: m.SignupRoleSelect })),
)
const SignupDetails = lazy(() =>
  import("@/portals/auth/SignupDetails").then((m) => ({ default: m.SignupDetails })),
)
// Parent-invites design (§4/§5), superseding D3.11's phone-OTP login this
// same change retires. Same P6.1b reasoning as its four siblings above.
const SignupParent = lazy(() =>
  import("@/portals/auth/SignupParent").then((m) => ({ default: m.SignupParent })),
)
const VerifyEmail = lazy(() =>
  import("@/portals/auth/VerifyEmail").then((m) => ({ default: m.VerifyEmail })),
)
const PasswordResetRequest = lazy(() =>
  import("@/portals/auth/PasswordReset").then((m) => ({ default: m.PasswordResetRequest })),
)
const PasswordResetConfirm = lazy(() =>
  import("@/portals/auth/PasswordReset").then((m) => ({ default: m.PasswordResetConfirm })),
)
const JoinWithCode = lazy(() =>
  import("@/portals/auth/JoinWithCode").then((m) => ({ default: m.JoinWithCode })),
)
// G-16 and G-17 (tutor marketplace, T22): public, indexable by the tutor's choice (row 17).
const TutorDirectory = lazy(() =>
  import("@/portals/marketing/tutors/TutorDirectory").then((m) => ({ default: m.TutorDirectory })),
)
const TutorPublicCard = lazy(() =>
  import("@/portals/marketing/tutors/TutorPublicCard").then((m) => ({ default: m.TutorPublicCard })),
)

const STUDENT_ROLES = ["student"] as const
const PARENT_ROLES = ["parent"] as const
/*
 * `parent` was in this list until P3.9 — every /api/teacher/* route is gated
 * teacher+school_admin, so a parent who signed in landed in a console where
 * every panel 403'd.
 *
 * P4.7 removed `platform_admin` for a related but distinct reason, and the
 * distinction is this surface's headline. The two admin roles were bundled
 * here as though they were alike. They are not:
 *
 * * `school_admin` genuinely holds this API's data. `require_role` admits them
 *   on every /api/teacher/* route, and the services then scope them to the
 *   schools they hold a membership for — so marking review, class analytics
 *   and school-wide announcements really do work for them. They stay, and
 *   `/school` is their home rather than their boundary.
 * * `platform_admin` holds none of it, by design. Every one of those same
 *   services returns **empty** for them: "no super-role bypass" (D1.6/D1.10),
 *   stated outright in `class_repo.py`, `review.py`, `teacher.py` and
 *   `at_risk_repo.py`. So this portal could only ever have shown them a
 *   console where every panel was correctly, permanently blank — which is
 *   indistinguishable on screen from a broken one.
 */
const TEACHER_ROLES = ["teacher", "school_admin"] as const
/* K-01…K-04. A school admin may reach both this and the teacher portal. */
const SCHOOL_ADMIN_ROLES = ["school_admin"] as const
/* X-01…X-03. The only subtree a platform admin can reach besides /settings. */
const PLATFORM_ADMIN_ROLES = ["platform_admin"] as const
/* G-11 is "All" in the UI spec, and the device limit is enforced per account
 * regardless of role, so its guard admits every role and only excludes callers
 * with no session at all. */
const ALL_ROLES = [
  ...STUDENT_ROLES,
  ...PARENT_ROLES,
  ...TEACHER_ROLES,
  ...PLATFORM_ADMIN_ROLES,
] as const

/*
 * P4.9 (surface 9). `/` used to send a signed-out visitor to `/login`, which
 * meant the product had **no public page at all** — the marketing page was
 * mounted inside the student portal behind `RequireAuth allowedRoles={
 * ["student"]}`, so the only reader who could reach it was a student who had
 * already signed up. See the header of `portals/marketing/index.tsx` for the
 * full account; it is that surface's headline finding.
 *
 * A signed-out visitor now gets the landing page. A signed-in one still goes
 * straight to their portal, which is the behaviour that was worth keeping:
 * for someone with a session, `/` is a bookmark to their dashboard, not an
 * advert for a product they already use.
 *
 * `MarketingLanding` is rendered rather than redirected to, so a first-time
 * visitor's first paint is the page itself and not a second navigation.
 *
 * The admin host has neither: here and in the two routes below it goes to
 * `/platform`, which signs a reader in inline (`RequireAuth`).
 */
function Root() {
  const { session } = useAuth()
  if (isAdminHost()) return <Navigate to="/platform" replace />
  if (!session) return <MarketingLanding />
  return <Navigate to={portalPathForRole(session.role)} replace />
}

function LoginRoute({ children }: { children: React.ReactNode }) {
  const { session } = useAuth()
  if (isAdminHost()) return <Navigate to="/platform" replace />
  if (session) return <Navigate to={portalPathForRole(session.role)} replace />
  return children
}

/**
 * Guards `/session-ended` against a reader who already has a live session
 * (adversarial review NIT, PR 2). Not `LoginRoute` reused verbatim: that one
 * always lands a signed-in visitor on their portal root, but `/session-ended`
 * can carry its own validated `?next=`, and a signed-in reader who followed
 * one here should land on what it names instead of being sent to the root
 * regardless — `next` was where they were headed before whatever routed them
 * through this screen.
 */
function SessionEndedRoute({ children }: { children: React.ReactNode }) {
  const { session } = useAuth()
  const [searchParams] = useSearchParams()
  if (isAdminHost()) return <Navigate to="/platform" replace />
  if (!session) return children
  const next = safeNextPath(searchParams.get("next"))
  return <Navigate to={next ?? portalPathForRole(session.role)} replace />
}

/**
 * `/settings/*` predates the in-portal `/teacher/settings/*` and
 * `/student/settings/*` sections this same change adds. Both now exist, so a
 * student or teacher following an old top-level link (a bookmark, a stale
 * link elsewhere in the product) is sent on to the portal-scoped screen
 * instead of rendering the frame-only version here — the two render the same
 * sections, and the portal one carries the portal's own chrome around them.
 *
 * Parent and the two admin roles have no portal-scoped Settings section of
 * their own (P4.10's `SettingsFrame` remains their only route to it), so this
 * is a no-op for them and they keep rendering the framed screen exactly as
 * they always have.
 *
 * `"install"` (A7 review fix HIGH 2) redirects only for `student`/`teacher`,
 * same as its three siblings — the two roles `InstallBanner` targets, and
 * the two roles `PortalSettingsLayout` now lists an install pill for.
 */
function SettingsLaneRedirect({
  segment,
  children,
}: {
  /** The path under a portal's own `settings` root: `""` for the profile
   * index, `"devices"`, `"notifications"`, or `"install"` for its siblings. */
  segment: "" | "devices" | "notifications" | "install"
  children: React.ReactNode
}) {
  const { session } = useAuth()
  const suffix = segment ? `/${segment}` : ""
  if (session?.role === "student") return <Navigate to={`/student/settings${suffix}`} replace />
  if (session?.role === "teacher") return <Navigate to={`/teacher/settings${suffix}`} replace />
  return children
}

/*
 * P3.1 (DECISION D1.4) · error handling at the route level.
 *
 * `errorElement` is set on each top-level route rather than once on a wrapper,
 * because react-router bubbles a thrown error to the nearest ancestor route
 * that declares one — and with no `errorElement` anywhere it falls back to its
 * own built-in screen: unstyled black-on-white, "Unexpected Application
 * Error!", a stack trace, no layout and no route back. That was the product's
 * real behaviour on any render error before this.
 *
 * This complements rather than replaces `ErrorBoundary` (C-14, Phase 2). The
 * two catch different things at different granularities: `ErrorBoundary` is
 * placed *inside* a screen so one broken widget degrades to a panel while the
 * rest of the page keeps working, and Phase 4 places those as it rebuilds each
 * surface. This is the backstop for everything that escapes them, including
 * errors thrown by a route's own element before any inner boundary mounts.
 *
 * PR 2 part A2: the element itself is now `RouteErrorScreen`
 * (`components/route-error.tsx`), not the bare `NotFound` this constant used
 * to hold directly. `NotFound` still answers the identical "no error, or a
 * real 404" reading it always did — `RouteErrorScreen` reaches it by way of
 * `classifyRouteError`'s `not-found` variant — but every *other* row of that
 * classification table (offline, a stale build, a dropped session, a rate
 * limit, the marking service down) now renders through the same
 * `errorElement` too, instead of the generic "something went wrong at our
 * end" every non-404 used to fall back to regardless of what actually failed.
 */
const errorElement = <RouteErrorScreen />

/*
 * The route table, exported as a plain value.
 *
 * P4.9 split this out of `App.tsx`, which built the router at module scope.
 * `createBrowserRouter` touches `document` on import, so any test that wanted
 * to make an assertion about the product's routing had to run in jsdom — and
 * `vitest.config.ts` runs the node environment on purpose ("a decision, not a
 * default"). The practical consequence was that routing facts could only be
 * checked by reading this file as *text*, which is how the marketing page
 * spent the whole build mounted behind a student-only auth guard with every
 * gate green (see `portals/marketing/index.tsx`).
 *
 * The array is the thing worth asserting on. `App.tsx` now does nothing but
 * hand it to the router.
 */
/*
 * P6.5 · page metadata for the top-level routes.
 *
 * `/`, `/login` and the `*` catch-all carried a `description` here directly
 * before Task 19; the routes spec §4.4 registers below join them the same
 * way. `/landing` and `/data` carry one too, spread in from route objects
 * `portals/marketing/index.tsx` defines, so they do not show up as a
 * `handle` literal in this file the way the rest do. Together this is the
 * entire list of routes a signed-out reader can reach in the product, and the
 * only ones that get a `description` (the module note in
 * `lib/meta/documentMeta.ts` explains why the authenticated screens do not).
 * Everything behind `RequireAuth` gets a title only.
 *
 * The descriptions describe the screen and claim nothing about the product
 * that the product does not do (§3.2 item 10) — and never that a mail was
 * sent. `deps.py` wires `MockEmailProvider` unconditionally, so no
 * deployment of this code as written delivers one; the retired parent phone
 * sign-in route's own comment used to record the identical finding on the
 * SMS side of that same mock-provider wiring, before the parent-invites
 * design (superseding D3.11) retired both that route and the phone-based
 * login it backed.
 */
const rootMeta: PageMeta = {
  title: DEFAULT_TITLE,
  description: DEFAULT_DESCRIPTION,
  skeleton: "standalone",
}

export const appRoutes: RouteObject[] = [
  /*
   * Packet B2a · one pathless layout route wrapping every top-level route
   * below, purely so `<ScrollRestoration>` has a data-router route to mount
   * inside (`RootOutlet`). Deliberately carries no `errorElement`: every
   * child route below keeps its own, so error bubbling is unchanged — this
   * wrapper never catches anything itself.
   */
  {
    element: <RootOutlet />,
    children: [
  // Drift builds only (a build-time constant, so a deployed build has no such route): the stacked-dialog page.
  ...(DRIFT_BUILD && driftStackedDialogsRoute ? [driftStackedDialogsRoute] : []),
  /*
   * Packet B2b · the second pathless layout route, grouping every top-level
   * route that is not one of the five portal subtrees below (which get
   * their own screen entrance from `ScreenOutlet` inside their own layout
   * instead — see `screen-outlet.tsx`'s module header for why there are two
   * exports rather than one). This is the auth/marketing/misc/settings lane:
   * none of it has a shared layout `Outlet` of its own to hang an entrance
   * off, so this route supplies one. No `errorElement` here either, for the
   * identical reason `RootOutlet`'s own wrapper carries none: every child
   * below keeps its own, so bubbling is unchanged.
   */
  {
    element: (
      <ScreenFrame>
        <Outlet />
      </ScreenFrame>
    ),
    children: [
  { path: "/", element: <Root />, errorElement, handle: rootMeta },
  /*
   * The public marketing lane. Deliberately NOT wrapped in `RequireAuth` — the
   * whole subtree is public, which is the point of it existing (P4.9).
   *
   * `/landing` is the stable path: existing links, `scripts/audit.mjs` and the
   * capture harness address it without depending on session state, and
   * `/student/landing` redirects here.
   */
  { ...marketingRoute, path: "/landing", errorElement },
  /*
   * P6.5 / D6.8. The data explainer is public for the same
   * reason the landing page is: the reader who most wants to know what happens
   * to a scan is the one deciding whether to upload a first one, and they do
   * not have an account yet.
   */
  { ...dataHandlingRoute, path: "/data", errorElement },
  { ...pricingRoute, path: "/pricing", errorElement },
  /*
   * Plan 05's billing emails link to `/billing`; send each role to its own billing page.
   */
  {
    path: "/billing",
    errorElement,
    handle: { title: "Plan and billing", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <RequireAuth allowedRoles={ALL_ROLES}>
        <Suspense fallback={<RouteSkeleton />}>
          <BillingRedirect />
        </Suspense>
      </RequireAuth>
    ),
  },
  /*
   * Where Paymob's hosted checkout returns the payer (spec §5.1 step 5). Any signed-in role:
   * students, teachers and parents all pay.
   */
  {
    path: "/billing/return/:paymentId",
    errorElement,
    handle: { title: "Payment status", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <RequireAuth allowedRoles={ALL_ROLES}>
        <Suspense fallback={<RouteSkeleton />}>
          <CheckoutReturn />
        </Suspense>
      </RequireAuth>
    ),
  },
  ...publicPageRoutes.map((route) => ({ ...route, errorElement })),
  /* The waitlist confirmation link: public like the landing, deliberately outside `AccessGate`. */
  { ...waitlistConfirmRoute, path: "/waitlist/confirm", errorElement },
  /*
   * L11: where the footer line of a parent's instant email lands. Public and outside every gate
   * (the reader may be signed out). It changes nothing on arrival; only its button POSTs. No
   * description: it is not a page to find, and the screen sets its own `noindex`.
   */
  {
    path: "/email/unsubscribe",
    errorElement,
    handle: { title: "Turn off emails", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <Suspense fallback={<RouteSkeleton />}>
        <EmailUnsubscribe />
      </Suspense>
    ),
  },
  /*
   * G-16 and G-17 (tutor marketplace, T22). Public, no `RequireAuth`. Both carry a
   * description, as every signed-out route does (`documentMeta.test.ts` pins which).
   * Both screens render their own `MarketingFrame` and set `<meta name="robots">`
   * themselves (row 17); `/tutors/*` is served by the edge worker, which sends the
   * matching `X-Robots-Tag`. The screens refuse any spelling of the address other
   * than the canonical one (`lib/tutoring/robotsMeta.ts`), so the router's
   * case-insensitive match cannot render a card the worker left unmarked.
   */
  {
    path: "/tutors",
    errorElement,
    handle: {
      title: "Tutor directory",
      description:
        "Browse tutors for Cambridge IGCSE subjects. Each card shows a tutor's name, headline, subjects, ways to meet, area and rating. Sign in to book.",
      skeleton: "page-header",
    } satisfies PageMeta,
    element: (
      <Suspense fallback={<RouteSkeleton />}>
        <TutorDirectory />
      </Suspense>
    ),
  },
  {
    path: "/tutors/:tutorId",
    errorElement,
    handle: {
      title: "Tutor card",
      description:
        "A tutor's name, headline, subjects, ways to meet, area and rating, with the choice to sign in and book a session.",
      skeleton: "page-header",
    } satisfies PageMeta,
    element: (
      <Suspense fallback={<RouteSkeleton />}>
        <TutorPublicCard />
      </Suspense>
    ),
  },
  {
    path: "/login",
    errorElement,
    handle: {
      title: "Sign in",
      description:
        "Sign in to Lemely to mark a past paper, review a class, or follow a child's progress.",
      skeleton: "standalone",
    } satisfies PageMeta,
    // The backend enforces restricted access and the form displays refusals inline.
    // element: <LoginRoute><AccessGate allowTeam><Suspense fallback={<RouteSkeleton />}><Login /></Suspense></AccessGate></LoginRoute>,
    element: <LoginRoute><Suspense fallback={<RouteSkeleton />}><Login /></Suspense></LoginRoute>,
  },
  /*
   * Pre-launch. Shown on gated signup and invite routes while access is restricted
   * (`AccessGate`), and navigated to when any API call is refused with 403 `access_restricted`
   * (`main.tsx`). Public and static: it needs no session and no config call.
   */
  {
    path: "/coming-soon",
    errorElement,
    handle: {
      title: "Coming soon",
      description: "The Lemely app is coming soon. Join the waitlist to hear when it opens.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: <ComingSoon />,
  },
  /*
   * PR 2 part A2 · `/session-ended`. `RequireAuth` sends a dead session here
   * (`lib/auth/RequireAuth.tsx`) instead of straight to `/login`, carrying
   * `?next=` so a successful sign-in returns the reader to what they were
   * doing. Not wrapped in `LoginRoute`: unlike the nine below, nothing here
   * mints a session, so there is no session-creating flow to protect a
   * signed-in visitor from re-entering by mistake.
   *
   * It is wrapped in `SessionEndedRoute`, though (adversarial review NIT) —
   * a *different* problem `LoginRoute` also exists for, just not the one its
   * own docstring is about. `RequireAuth` always clears a session before it
   * redirects here, so in the ordinary flow nobody with a live session ever
   * reaches this URL. A stale bookmark or a link followed after signing back
   * in some other way is the exception, and for that reader "Your session
   * ended" is simply false — they have one. `SessionEndedRoute` sends them on
   * instead of rendering the screen.
   */
  {
    path: "/session-ended",
    errorElement,
    handle: { title: "Your session ended", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <SessionEndedRoute>
        <SessionEnded />
      </SessionEndedRoute>
    ),
  },
  /*
   * ────────────────────────────────────────────────────────────────────────
   * Task 19 (spec §4.4) · the ten signup/verify/reset/join routes (`/signup/
   * parent` joined the other nine with the parent-invites design, superseding
   * D3.11's phone-based parent sign-in and the top-level route it used to sit
   * beside).
   *
   * Six of the ten (`/signup`, `/signup/student`, `/signup/teacher`,
   * `/signup/parent`, `/reset`, `/reset/:token`) are wrapped in `LoginRoute`
   * exactly like `/login` above: a signed-in visitor has an account already
   * and belongs back in their own portal rather than on a form for creating
   * one or recovering a password they can currently use.
   *
   * The other four (`/verify-email`, `/verify-email/:token`, `/join`,
   * `/join/:code`) are deliberately NOT wrapped — each carries its own
   * comment below saying why, because this is the exception in this block
   * most likely to look like an oversight to a future reader and get "fixed"
   * into a bug: wrapping either would make the screen unreachable for
   * exactly the signed-in account it is for.
   * ────────────────────────────────────────────────────────────────────────
   */
  // G-02. Role selection, the entry point for every self-service signup.
  {
    path: "/signup",
    errorElement,
    handle: {
      title: "Sign up",
      description:
        "Sign up for Lemely as a student or a teacher, and get started marking past papers.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <LoginRoute>
        <AccessGate failClosed allowTeam>
          <Suspense fallback={<RouteSkeleton />}>
            <SignupRoleSelect />
          </Suspense>
        </AccessGate>
      </LoginRoute>
    ),
  },
  /*
   * G-03's two variants are deliberately NOT wrapped in `LoginRoute`, and this
   * is the third exception in this file rather than an oversight.
   *
   * A successful signup mints a session — `AuthContext`'s `signup` sets it in
   * `onSuccess` — and the screen then routes to `/verify-email` itself, because
   * it is the only place that knows whether an invite code still has to be
   * redeemed first. Wrapping the route puts a guard in the tree that reads the
   * very session the form just created, and `LoginRoute` wins that race: it
   * renders `<Navigate to={portalPathForRole(...)}>` on the same commit, so the
   * screen's own `navigate("/verify-email")` is overridden before it is seen.
   *
   * The symptom was a new student landing on `/student/onboard` and G-07 being
   * unreachable on the happy path — a screen this product ships and, until the
   * E2E journeys ran for the first time, nobody could reach by signing up. Every
   * unit gate passed throughout: the route table is well-formed, the screen's
   * navigate call is correct in isolation, and the defect only exists once both
   * are mounted together with a real session.
   *
   * `/signup` above keeps its wrapper: role selection mints nothing, so bouncing
   * an already-signed-in visitor off it is right and cannot race anything.
   */
  // G-03, student variant. Two static paths rather than one route with a
  // `:role` segment (design spec §4.4's own choice) — see `SignupDetails.tsx`'s
  // module docstring for why that makes this the single source of truth for
  // which variant renders, not a `:role` param this file would have to parse.
  {
    path: "/signup/student",
    errorElement,
    handle: {
      title: "Student sign up",
      description:
        "Create a Lemely student account, upload a past paper, and see exactly what to study next.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <AccessGate failClosed allowTeam>
        <Suspense fallback={<RouteSkeleton />}>
          <SignupDetails role="student" />
        </Suspense>
      </AccessGate>
    ),
  },
  // G-03, teacher variant (D7.1, D7.2). The same `SignupDetails`, the other
  // `role`.
  {
    path: "/signup/teacher",
    errorElement,
    handle: {
      title: "Teacher sign up",
      description:
        "Create a Lemely teacher account and mark past papers faster, with partial credit worked out for you.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <AccessGate failClosed allowTeam>
        <Suspense fallback={<RouteSkeleton />}>
          <SignupDetails role="teacher" />
        </Suspense>
      </AccessGate>
    ),
  },
  /*
   * G-05 (parent-invites design, §4/§5), superseding D3.11's phone-based
   * login and the top-level route it used to occupy. Wrapped in `LoginRoute`
   * like `/signup/student`/`/signup/teacher` above, and for the identical
   * reason those two carry it (`SignupDetails.tsx`'s own module docstring):
   * a signed-in visitor has an account already, so a freshly-created session
   * racing this route's own `navigate()` is the exact defect that docstring
   * records, not a hypothetical one.
   *
   * `SignupParent.tsx` reads `?code=` itself, matching
   * `signupPathForInvite`'s `parent` branch (`useInvitesApi.ts`) exactly —
   * this file adds no `:code` segment, the same choice spec §4.4 made for
   * `/signup/student` and `/signup/teacher`.
   */
  {
    path: "/signup/parent",
    errorElement,
    handle: {
      title: "Parent sign up",
      description:
        "Create a Lemely parent account from an invite, and see how your child is doing.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <LoginRoute>
        <AccessGate failClosed allowTeam>
          <Suspense fallback={<RouteSkeleton />}>
            <SignupParent />
          </Suspense>
        </AccessGate>
      </LoginRoute>
    ),
  },
  /*
   * G-07, pending. NOT wrapped in `LoginRoute`, unlike every other route in
   * this block, and deliberately so: `VerifyEmail.tsx` itself is reachable
   * both signed out (`SignedOutPending`) and signed in (`SignedInPending`),
   * and a signed-in but unverified account is the ordinary case here, not an
   * edge one — it is exactly the account this screen exists for. Wrapping
   * this route would bounce that account straight back into its portal
   * before it ever saw a way to check its status or ask for the link again,
   * which is the "unreachable for the account that needs it" failure this
   * task exists to avoid. `VerifyEmail.tsx`'s own module docstring records
   * the identical reasoning from the component's side.
   */
  {
    path: "/verify-email",
    errorElement,
    handle: {
      title: "Verify your email",
      description:
        "Check whether a Lemely account's email address is verified, ask for a new link, or enter the code from the email.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <Suspense fallback={<RouteSkeleton />}>
        <VerifyEmail />
      </Suspense>
    ),
  },
  // G-07, confirm. Same exception, same component: `VerifyEmail.tsx` reads
  // `useParams().token` itself to choose which of its two states to render,
  // the same "one component, two RouteObjects" shape `/signup/student`/
  // `/signup/teacher` above already use. See the comment on `/verify-email`
  // for why neither of this pair is wrapped.
  {
    path: "/verify-email/:token",
    errorElement,
    handle: {
      title: "Confirm your email",
      description:
        "Confirm a Lemely account's email address from a verification link, then continue into the app.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <Suspense fallback={<RouteSkeleton />}>
        <VerifyEmail />
      </Suspense>
    ),
  },
  // G-06, request. Wrapped in `LoginRoute`: unlike verification, a password
  // reset has nothing for a signed-in visitor to do here, since they can
  // already sign in with the password they have. `AuthContext.tsx`'s own note
  // on `confirmPasswordReset` records that this route is never reachable with
  // a session in the first place, for exactly this reason.
  {
    path: "/reset",
    errorElement,
    handle: {
      title: "Reset your password",
      description: "Request a password reset for a Lemely account by email address.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <LoginRoute>
        <Suspense fallback={<RouteSkeleton />}>
          <PasswordResetRequest />
        </Suspense>
      </LoginRoute>
    ),
  },
  // G-06, set a new password. Same wrapping, same reasoning; the other half
  // of the "two routes, two views each" shape `PasswordReset.tsx`'s module
  // docstring describes.
  {
    path: "/reset/:token",
    errorElement,
    handle: {
      title: "Set a new password",
      description:
        "Set a new password for a Lemely account from a reset link. Every device gets signed out once the change takes effect.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <LoginRoute>
        <Suspense fallback={<RouteSkeleton />}>
          <PasswordResetConfirm />
        </Suspense>
      </LoginRoute>
    ),
  },
  /*
   * G-08, enter a code. NOT wrapped in `LoginRoute`, and for a different
   * reason than `/verify-email`'s: redeeming a class code while signed in is
   * not an edge case to tolerate but the ordinary path for D1.10's
   * seat/school-linking case, not only the fresh-signup one — a teacher can
   * hand a code to a student who already holds an account from a previous
   * class. `JoinWithCode.tsx`'s own module docstring carries the identical
   * reasoning; this comment exists so the same fact does not live only inside
   * the component that happens to get mounted here.
   */
  {
    path: "/join",
    errorElement,
    handle: {
      title: "Join with an invite code",
      description:
        "Enter an invite code from your school to see what it joins, before you redeem it or sign up to claim it.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <AccessGate failClosed>
        <Suspense fallback={<RouteSkeleton />}>
          <JoinWithCode />
        </Suspense>
      </AccessGate>
    ),
  },
  // G-08, deep-linked preview. Same exception as `/join` above, same
  // component: `JoinWithCode.tsx` exports one route-level wrapper that reads
  // the optional `:code` param itself and hands it to the screen as both a
  // `key` and an initial value (see that export's own docstring for why a
  // `key` rather than a plain prop).
  {
    path: "/join/:code",
    errorElement,
    handle: {
      title: "Preview your invite",
      description: "Preview the class an invite code joins, then redeem it or sign up to claim it.",
      skeleton: "standalone",
    } satisfies PageMeta,
    element: (
      <AccessGate failClosed>
        <Suspense fallback={<RouteSkeleton />}>
          <JoinWithCode />
        </Suspense>
      </AccessGate>
    ),
  },
  // G-11 (devices section). Top-level rather than inside a portal subtree: the
  // 3-device limit applies to every account, so all five roles reach the same
  // screen — the same reason `/api/me/devices` is role-agnostic (P5.7).
  //
  // Wrapped in `SettingsLaneRedirect`, inside `RequireAuth` rather than
  // outside it: a signed-out visitor still gets sent to `/login` first, and
  // only once there is a real session does it matter whether that session
  // belongs to a student or teacher with a portal-scoped Settings of their
  // own to be sent on to instead.
  {
    path: "/settings/devices",
    errorElement,
    handle: { title: "Your devices", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <RequireAuth allowedRoles={ALL_ROLES}>
        <SettingsLaneRedirect segment="devices">
          <Suspense fallback={<RouteSkeleton />}>
            <DeviceSettings />
          </Suspense>
        </SettingsLaneRedirect>
      </RequireAuth>
    ),
  },
  // G-12. Top-level for the same reason, and one it does not share: the
  // at-risk-alert preference belongs to the **teacher and the parent**
  // (`routers/me.py` gates it to those two roles), so mounting this inside the
  // student portal would have put a toggle out of reach of the only roles it
  // applies to.
  {
    path: "/settings/notifications",
    errorElement,
    // "Notification settings", not "Notifications": the student portal has a
    // screen at /student/notifications that IS the reader's inbox, and two tabs
    // reading the same word is the defect this whole file is closing.
    handle: { title: "Notification settings", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <RequireAuth allowedRoles={ALL_ROLES}>
        <SettingsLaneRedirect segment="notifications">
          <Suspense fallback={<RouteSkeleton />}>
            <NotificationSettings />
          </Suspense>
        </SettingsLaneRedirect>
      </RequireAuth>
    ),
  },
  // The third settings screen, added alongside the portal-scoped Settings
  // sections above. Top level for the same reason as its two siblings: parent
  // and the two admin roles have no portal Settings of their own to render
  // this inside, so `/settings/profile` stays their only route to it.
  {
    path: "/settings/profile",
    errorElement,
    handle: { title: "Profile settings", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <RequireAuth allowedRoles={ALL_ROLES}>
        <SettingsLaneRedirect segment="">
          <Suspense fallback={<RouteSkeleton />}>
            <ProfileSettings />
          </Suspense>
        </SettingsLaneRedirect>
      </RequireAuth>
    ),
  },
  // Packet A7, wrapped in `SettingsLaneRedirect` as of the A7 review fix
  // (HIGH 2): `PortalSettingsLayout` now lists an install pill, so
  // `/student/settings/install` and `/teacher/settings/install` exist too
  // (see `InstallSettings.tsx`'s own header for why this screen needs one).
  {
    path: "/settings/install",
    errorElement,
    handle: { title: "Install Lemely", skeleton: "standalone" } satisfies PageMeta,
    element: (
      <RequireAuth allowedRoles={ALL_ROLES}>
        <SettingsLaneRedirect segment="install">
          <Suspense fallback={<RouteSkeleton />}>
            <InstallSettings />
          </Suspense>
        </SettingsLaneRedirect>
      </RequireAuth>
    ),
  },
  // Role-aware landing for the Web Share Target (`sw/shareTarget.ts`'s
  // redirect) and the File Handling API route below — `ScanInbox` reads the
  // session itself and forwards to whichever portal's upload surface fits
  // the role. No `RequireAuth` here: its own destinations
  // (`scanInboxDestination.ts`) are themselves inside `RequireAuth`-wrapped
  // portal subtrees, so a signed-out reader still lands on `/login` by the
  // normal route rather than a second guard.
  {
    path: "/scan-inbox",
    errorElement,
    handle: { title: "Opening your scan", skeleton: "standalone" } satisfies PageMeta,
    element: <ScanInbox />,
  },
  // File Handling API (manifest's `file_handlers`, packet A6): the OS hands a
  // launched image/PDF to this path via `window.launchQueue`, which forwards
  // it into the same marking flow the Web Share Target (`/share-target`) and
  // the in-app "Camera"/"File" pickers already use. Routed through
  // `/scan-inbox` (not straight to `/student/correct`) so a teacher launching
  // a file lands on their own upload surface too — see that route above.
  {
    path: "/file-handler",
    errorElement,
    handle: { title: "Opening your scan", skeleton: "standalone" } satisfies PageMeta,
    element: <Navigate to="/scan-inbox" replace />,
  },
  /*
   * Catch-all, last so it only matches what nothing above did.
   *
   * It is deliberately NOT gated by `RequireAuth`. A mistyped URL from a
   * signed-out reader is a 404, not a login prompt: bouncing them to `/login`
   * to then land somewhere that still is not the page they asked for is two
   * wrong answers instead of one. `NotFound` reads the session itself and
   * offers sign-in or the reader's own dashboard accordingly.
   *
   * Note this also catches unmatched paths *within* a portal subtree
   * (`/student/nonsense`), because the portal routes above enumerate their
   * children and match none of them. Those land here rather than on a
   * portal-shaped 404, which is a known simplification: a 404 inside the
   * student portal loses the sidebar. Rebuilding it as a per-portal child
   * route is Phase 4 work, once each portal layout is its final shape.
   *
   * Placed inside this same `ScreenFrame` group, ahead of the five portal
   * routes below, rather than after them where it used to sit: react-router
   * ranks route matches by path specificity, not by declaration order (ties
   * aside, and every path here is distinct), so moving it does not change
   * which route wins for any URL — it only keeps every top-level,
   * non-portal route contiguous in one group.
   */
  {
    path: "*",
    element: <NotFound />,
    errorElement,
    // Public, because this is the route a stale external link lands on, and it
    // is the one page in the product whose description a scraper is likely to
    // read by accident. It says what the page is, not what the product is.
    handle: {
      title: "Page not found",
      description: "This Lemely page does not exist. The link may be out of date.",
      skeleton: "standalone",
    } satisfies PageMeta,
  },
    ],
  },
  {
    ...teacherRoute,
    errorElement,
    element: <RequireAuth allowedRoles={TEACHER_ROLES}>{teacherRoute.element}</RequireAuth>,
  },
  // P4.7 (D1.6). Two subtrees rather than one `/admin`, because they are two
  // different jobs held by two different roles with no overlapping screen
  // between them, and one guard per subtree is a guard a test can assert in
  // both directions (see `tests/unit/adminRoutes.test.ts`).
  {
    ...schoolAdminRoute,
    errorElement,
    element: (
      <RequireAuth allowedRoles={SCHOOL_ADMIN_ROLES}>{schoolAdminRoute.element}</RequireAuth>
    ),
  },
  {
    ...platformAdminRoute,
    errorElement,
    element: (
      <RequireAuth allowedRoles={PLATFORM_ADMIN_ROLES}>{platformAdminRoute.element}</RequireAuth>
    ),
  },
  {
    ...studentRoute,
    errorElement,
    element: <RequireAuth allowedRoles={STUDENT_ROLES}>{studentRoute.element}</RequireAuth>,
  },
  {
    ...parentRoute,
    errorElement,
    element: <RequireAuth allowedRoles={PARENT_ROLES}>{parentRoute.element}</RequireAuth>,
  },
    ],
  },
]

/**
 * Unwraps the pathless layout routes Packet B2a/B2b wrap `appRoutes` in
 * (`RootOutlet`, then `ScreenFrame`), returning the same flat list of
 * top-level routes route-lookup tests asserted against before those wrappers
 * existed — `/login`, `/settings/devices`, the `teacher` portal root, and so
 * on. A route that carries its own `path` is returned as-is, its `children`
 * left untouched: this only descends into a layout route with no `path` of
 * its own, never into a real route's own subtree.
 */
export function flattenRoutes(routes: RouteObject[]): RouteObject[] {
  return routes.flatMap((route) =>
    route.path === undefined && route.children ? flattenRoutes(route.children) : [route],
  )
}
