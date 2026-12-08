/* Hallmark · pre-emit critique: P5 H4 E4 S5 R5 V4 */
import type { ReactNode } from "react"
import { Link, NavLink } from "react-router-dom"
import { isAdminHost } from "@/lib/adminEnv"
import { useAuth } from "@/lib/auth/AuthContext"
import { portalPathForRole } from "@/lib/auth/RequireAuth"
import { BrandLockup } from "@/components/ui/brand-lockup"
import { Breadcrumbs } from "@/components/ui/breadcrumbs"
import { ScreenFrame } from "@/components/ui/screen-outlet"
import { SkipLink, MAIN_CONTENT_ID } from "@/components/ui/skip-link"
import { cn } from "@/lib/utils"
import { EnvPill } from "@/components/ui/env-pill"
import { DangerBar } from "@/portals/admin/environment/DangerBar"

/*
 * P4.10 · The frame both settings screens sit in.
 *
 * ── Why a frame exists at all ──────────────────────────────────────────────
 *
 * `/settings/devices` and `/settings/notifications` are top-level routes,
 * outside every portal subtree, and that is correct: the device limit applies
 * per account regardless of role, and the at-risk-alert preference belongs to
 * teachers and parents, so neither screen can live inside one portal without
 * putting itself out of reach of roles it applies to (see `routes.tsx`).
 *
 * The cost of that decision was never paid until now. Being outside every
 * portal meant being outside every portal's *chrome*: no mark, no navigation,
 * no breadcrumb, no skip link, no texture. Four entry points lead here — the
 * teacher sidebar, the parent header, the student profile screen and the
 * student notifications inbox — and every one of them dropped the reader onto
 * a bare white column with a `←` character for a back link and no indication
 * of which product they were still in.
 *
 * So the two screens now share a frame, for the same reason `AuthFrame` exists
 * for the two signed-out screens (P4.7): three copies of a frame is how three
 * screens end up with three different ideas of where the logo goes.
 *
 * ── Role-aware, because the reader is any role ─────────────────────────────
 *
 * The mark links to the reader's own portal, and the trail names it, because
 * this lane's whole premise is that all five roles arrive here. A hardcoded
 * "Back to your dashboard" would be the same shape of defect as the four
 * screens P3.10 found hardcoding a greeting.
 *
 * ── The lane nav replaces the reciprocal links ─────────────────────────────
 *
 * Each screen used to carry a plain text link to the other, added in P5.9
 * chunk D so that one nav entry per portal could reach both. That worked and
 * read as an afterthought: two links in a row, one of which was the page you
 * were already on nowhere, with no indication that these two screens are one
 * section. A route-linked segmented nav says both things at once — what else
 * is in here, and where you are.
 *
 * `NavLink` rather than the kit's `Tabs`: `Tabs` owns `aria-selected` panels
 * within a single page, and these are two routes. Using it here would claim a
 * tabpanel relationship that the router does not implement, which is worse for
 * a screen reader than plain navigation links with `aria-current`.
 */

export interface SettingsFrameProps {
  /** Page title, rendered as the `<h1>`. */
  title: string
  /** One-line statement of what the page is for, under the title. */
  intro: string
  children: ReactNode
}

/** One entry in a settings pill nav. `end` is passed straight to `NavLink`;
 * omit it for a route with no sub-routes of its own to distinguish from —
 * see `SettingsNav`'s own doc for why it isn't simply always `true`. */
export interface SettingsNavItem {
  to: string
  label: string
  end?: boolean
}

/**
 * The pill sub-nav shared by the top-level `SettingsFrame` lane and
 * `PortalSettingsLayout` (the in-portal `/teacher/settings/*` and
 * `/student/settings/*` mounts). Extracted rather than duplicated so the two
 * lanes' settings nav can never drift into two different ideas of what an
 * active pill looks like — see the module header for why a shared frame
 * exists at all.
 *
 * `aria-label` rather than a visible heading: the nav's items name the
 * section between them, and a "Settings sections" heading above a row of
 * links is chrome nobody reads.
 */
export function SettingsNav({ items }: { items: readonly SettingsNavItem[] }) {
  return (
    <nav aria-label="Settings" className="flex flex-wrap gap-1">
      {items.map((item) => (
        <NavLink
          key={item.to}
          to={item.to}
          className={({ isActive }) =>
            cn(
              "rounded-md px-3 py-1.5 text-body-sm transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              // §6.1's 44px floor; these pills measured 32px. They are flex
              // items of the `<nav>` above, so they blockify and need their
              // own centring with the min.
              "pointer-coarse:flex pointer-coarse:items-center pointer-coarse:min-h-11",
              isActive
                ? "bg-surface-container-low font-medium text-on-surface"
                : "text-on-surface-variant hover:bg-surface-container-low hover:text-on-surface",
            )
          }
          // `aria-current="page"` is what tells a screen reader which of
          // the items you are on. The weight-and-fill treatment is the
          // sighted half of the same fact, never the whole of it.
          end={item.end}
        >
          {item.label}
        </NavLink>
      ))}
    </nav>
  )
}

/** The four screens in this lane, in the order they appear in the nav.
 * Profile leads because it is the identity screen a reader expects first;
 * `end: true` on every entry keeps the old top-level behaviour unchanged —
 * none of these four routes has a sub-route to distinguish itself from. */
const SETTINGS_NAV = [
  { to: "/settings/profile", label: "Profile", end: true },
  { to: "/settings/devices", label: "Account and devices", end: true },
  { to: "/settings/notifications", label: "Notifications", end: true },
  // Packet A7. `end: true` for the same reason as its three siblings: none
  // of these four routes has a sub-route to distinguish itself from.
  { to: "/settings/install", label: "Install Lemely", end: true },
] as const satisfies readonly SettingsNavItem[]

/**
 * A human name for the portal a role goes back to.
 *
 * Kept beside `portalPathForRole`'s own mapping rather than derived from the
 * path: "/teacher" serves three roles, and a school admin reading "Back to
 * teacher" would reasonably wonder whose dashboard they were being sent to.
 */
function portalLabelForRole(role: string): string {
  if (role === "student") return "Your dashboard"
  if (role === "parent") return "Your children"
  if (role === "platform_admin") return "Admin console"
  return "Your classes"
}

export function SettingsFrame({ title, intro, children }: SettingsFrameProps) {
  const { session } = useAuth()
  const home = session ? portalPathForRole(session.role) : "/login"
  const homeLabel = session ? portalLabelForRole(session.role) : "Sign in"
  const showEnvironment = session?.role === "platform_admin" && isAdminHost()

  return (
    <div className="flex min-h-dvh flex-col bg-surface">
      <SkipLink />

      <header
        className={cn(
          "lm-standalone-top border-b border-outline-variant bg-surface-container-lowest",
          showEnvironment && "sticky top-0 z-nav",
        )}
      >
        {showEnvironment ? <DangerBar /> : null}
        <div className="mx-auto flex w-full max-w-200 items-center gap-4 px-4 py-4 md:px-8">
          <Link
            to={home}
            className="flex items-center gap-2.5 rounded-md pointer-coarse:min-h-11 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
          >
            <BrandLockup as="span" className="contents" />
          </Link>
          {showEnvironment ? <EnvPill className="ms-auto" /> : null}
        </div>
      </header>

      <main
        id={MAIN_CONTENT_ID}
        tabIndex={-1}
        className="mx-auto flex w-full max-w-200 flex-1 flex-col gap-8 px-4 py-8 focus:outline-none md:px-8 md:py-10"
      >
        <div className="flex flex-col gap-4">
          <Breadcrumbs items={[{ label: homeLabel, to: home }, { label: title }]} />

          {/*
           * Above the title, not below it, and the capture round is what
           * settled the order. Sitting between the intro and the first
           * section, the active pill read as a filter for the section
           * underneath it, and it repeated the `<h1>` verbatim a hundred
           * pixels away, which reads as a mistake rather than as navigation.
           * Breadcrumb, then section nav, then page title is the order every
           * reader already knows, and in it the repetition stops registering
           * as one: the nav says where you are among the two, the title names
           * the page you landed on.
           */}
          <SettingsNav items={SETTINGS_NAV} />

          <div className="flex flex-col gap-2">
            <h1 className="text-display-md text-on-surface">{title}</h1>
            <p className="max-w-[65ch] text-body-md text-on-surface-variant">{intro}</p>
          </div>
        </div>

        <ScreenFrame>{children}</ScreenFrame>
      </main>
    </div>
  )
}
