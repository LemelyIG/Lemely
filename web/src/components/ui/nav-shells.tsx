import type { HTMLAttributes, MouseEvent, ReactNode } from "react"
import { Link, useMatch } from "react-router-dom"
import { useDialogExitClick } from "@/lib/nav/dialogExit"
import type { NavDirectionState } from "@/lib/nav/navDirectionState"
import { cn } from "@/lib/utils"

/*
 * C-13 · Navigation shells — `BottomNav` (student/teacher, mobile, icon+label
 * tab bar) and `SidebarNav` (student/teacher/admin, desktop, icon+label
 * vertical list).
 *
 * Packet B3 (Task 4) is the retrofit `nav-drawer.tsx`'s own comment used to
 * name as future work: `NavShellItem` now wires through react-router's
 * `Link` when it carries a `to` (route-wired, `viewTransition`, active
 * state from the router itself), and every portal actually mounts these
 * rather than a bespoke copy of the same markup — `BottomNav` as the
 * student/teacher tab bar below the `sidebar` breakpoint, `SidebarNav` as
 * part of all three desktop sidebars above it. `href`/`onClick` stay for the
 * one entry that is not a route (BottomNav's "More", which opens the
 * existing `NavDrawer`) — `to` wins when both could apply.
 *
 * Both variants expose the current location via `aria-current="page"` (not
 * color alone) and inherit the house focus-visible ring used by Button.
 */

/** The retrofit's three shared dimensions, read back by `index.css`'s
 * `--sidebar-width`/`--breakpoint-sidebar`/`--bottom-nav-height` tokens
 * (`design-tokens.test.ts` pins the two sides agree) and by
 * `vite/preMountShell.ts`'s `%LEMELY_SIDEBAR_WIDTH%`/
 * `%LEMELY_SIDEBAR_BREAKPOINT%` placeholders for the pre-mount shell. */
export const SIDEBAR_WIDTH = 252
export const SIDEBAR_BREAKPOINT = 820
export const BOTTOM_NAV_HEIGHT = 63

export interface NavShellItem {
  id: string
  label: string
  icon: ReactNode
  /** Native frame: the selected tab's icon (Phosphor `fill`); design A keeps `icon`. */
  activeIcon?: ReactNode
  /** A route destination — renders as a router-wired `Link`, active state
   * from the router itself. Wins over `href`/`onClick` when present. */
  to?: string
  /** Passed to the route match (`useMatch`); only meaningful with `to`. */
  end?: boolean
  href?: string
  onClick?: () => void
  /** The active state of an `href`/`onClick` item. A `to` item takes its state
   * from the router's own match, and `active` is ORed with it so a caller can
   * still force a `to` item lit for a case the router's prefix-match cannot
   * express (e.g. the teacher sidebar's "Classes" row, lit for an out-of-cap
   * class page but not for one of its own visible rows — see
   * `classesItemActive` in `portals/teacher/data.ts`). It can only light a
   * `to` item, never switch off a match the router already made. */
  active?: boolean
  /** What a lit row announces (default "page"). A section row sets "true" so the exact sub-row stays the only "page" in its nav. */
  ariaCurrent?: "page" | "true"
  /** A tab whose `to` only redirects (student Practice, Plan) names the page that stands in as its root: a re-tap
   * there scrolls to top rather than navigating, and the page gets the root title level. Optional, off by default. */
  isRoot?: (pathname: string) => boolean
  /** Small trailing marker — unread count, review-queue depth, etc. */
  badge?: string | number
  /** Rendered in the filled badge style (Abyss variant only): a count that
   * asks for action, such as the review-queue depth. */
  urgent?: boolean
  /** A button item that opens a dialog (BottomNav's "More"): announced with `aria-haspopup`
   * and `aria-expanded`. Ignored for `to` and `href` items. */
  popup?: { expanded: boolean }
  /** Wired by Task 11 (B6): prefetch the destination's chunk on hover/focus. */
  prefetch?: () => void
}

interface NavShellLinkOwnProps {
  item: NavShellItem
  className: (isActive: boolean) => string
  children: (isActive: boolean) => ReactNode
  /** Called when the link is clicked while it is already the active one (native tab re-tap). */
  onActiveClick?: (event: MouseEvent) => void
  /** Location state for the navigation (the tab bar tags its taps `navDirection: "tab"`). */
  navState?: NavDirectionState
}

export function NavShellLink({ item, className, children, onActiveClick, navState }: NavShellLinkOwnProps) {
  // Hooks run before the branch below; a non-route item matches nothing.
  const routeMatch = useMatch({ path: item.to ?? "/", end: item.to ? (item.end ?? false) : true })
  const isActiveNow = !!item.to && !!routeMatch
  const dialogExitClick = useDialogExitClick(item.to ?? "/", { viewTransition: true })
  if (item.to) {
    // One stable element type: swapping Link and NavLink as a row moved between matched and lit-only remounted
    // the anchor and dropped keyboard focus. aria-current is computed here (NavLink cannot state it off its own
    // match). A row lit through `item.active` without a route match (Practice on flashcards, parent Topics on
    // /weaknesses, the Settings dialog) is current too; `item.ariaCurrent` lets a section row say "true" so a
    // sub-row that matches exactly is the only "page" in the same nav.
    const lit = isActiveNow || !!item.active
    return (
      <Link
        to={item.to}
        viewTransition
        state={navState}
        onPointerEnter={item.prefetch}
        onTouchStart={item.prefetch}
        onFocus={item.prefetch}
        onClick={(event) => {
          if (lit) onActiveClick?.(event)
          dialogExitClick(event)
        }}
        aria-current={lit ? (item.ariaCurrent ?? "page") : undefined}
        className={className(lit)}
      >
        {children(lit)}
      </Link>
    )
  }

  const isActive = !!item.active
  const current = isActive ? ("page" as const) : undefined

  if (item.href) {
    return (
      <a href={item.href} onClick={item.onClick} aria-current={current} className={className(isActive)}>
        {children(isActive)}
      </a>
    )
  }

  return (
    <button
      type="button"
      onClick={item.onClick}
      aria-current={current}
      aria-haspopup={item.popup ? "dialog" : undefined}
      aria-expanded={item.popup ? item.popup.expanded : undefined}
      className={className(isActive)}
    >
      {children(isActive)}
    </button>
  )
}

export interface BottomNavProps extends HTMLAttributes<HTMLElement> {
  items: NavShellItem[]
  /** The `item.id` to render as a raised accent-circle emphasis tab (the
   * student portal's Scan tab) rather than an ordinary flat
   * icon+label cell. */
  emphasisId?: string
  /** Native frame: a tap on the tab that is already active (scroll to top, pop to root). */
  onActiveTap?: (item: NavShellItem, event: MouseEvent) => void
  className?: string
}

const TAB_NAV_STATE: NavDirectionState = { navDirection: "tab" }

/** Mobile student/teacher tab bar — fixed to the viewport bottom. */
export function BottomNav({ items, emphasisId, onActiveTap, className, ...props }: BottomNavProps) {
  return (
    <nav
      aria-label="Primary"
      className={cn(
        // P6.3: `z-nav`. The raw `z-30` put a *navigation* bar in the dropdown
        // band, above every menu and popover that would ever need to open over
        // it — the exact inversion the §7 scale exists to prevent.
        "lm-nav-chrome lm-native-tabbar lm-safe-bottom fixed inset-x-0 bottom-0 z-nav flex items-stretch border-t border-outline-variant bg-surface-container-lowest",
        className,
      )}
      {...props}
    >
      {items.map((item) => {
        const emphasis = item.id === emphasisId
        return (
          <NavShellLink
            key={item.id}
            item={item}
            navState={TAB_NAV_STATE}
            onActiveClick={onActiveTap ? (event) => onActiveTap(item, event) : undefined}
            className={(isActive) =>
              cn(
                "lm-press flex min-h-14 flex-1 flex-col items-center justify-center gap-1 py-2.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary active:scale-[0.98]",
                isActive && !emphasis ? "text-primary" : "text-on-surface-variant hover:text-on-surface-variant",
              )
            }
          >
            {(isActive) => (
              <>
                <span
                  data-emphasis={emphasis || undefined}
                  className={cn(
                    "lm-native-tab-icon relative flex items-center justify-center",
                    // Mock TAB6 `.scanc.soft`: a raised soft-Tide squircle, label visually hidden.
                    // The primary ring keeps its edge >= 3:1 in both themes (the Tide fill alone is ~2:1 on light, ~1.4:1 on dark).
                    emphasis &&
                      "-mt-5 h-14 w-14 rounded-tile bg-inverse-primary text-primary ring-1 ring-primary shadow-[0_10px_18px_-12px_color-mix(in_oklch,var(--md-shadow)_45%,transparent)]",
                  )}
                >
                  {isActive && item.activeIcon ? (
                    <>
                      <span className="native:hidden">{item.icon}</span>
                      <span className="hidden native:inline-flex">{item.activeIcon}</span>
                    </>
                  ) : (
                    item.icon
                  )}
                  {item.badge ? (
                    <span className="absolute -end-1.5 -top-1.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-error px-0.5 text-data-sm leading-none text-on-error">
                      {item.badge}
                    </span>
                  ) : null}
                </span>
                <span className={cn("lm-native-tab-label text-xs", isActive && "font-medium", emphasis && "sr-only")}>{item.label}</span>
              </>
            )}
          </NavShellLink>
        )
      })}
    </nav>
  )
}

export interface SidebarNavGroup {
  /** Omitted for a group that renders no eyebrow heading of its own. */
  label?: string
  items: NavShellItem[]
}

export interface SidebarNavProps extends HTMLAttributes<HTMLElement> {
  /** A single flat list — the common case (teacher/admin). */
  items?: NavShellItem[]
  /** Labelled sections — the student sidebar's "Student"/"Marking" split. */
  groups?: SidebarNavGroup[]
  /** `abyss` is the teacher shell's Material 3 row: chip radius, primary
   * container when current, a pill count. `default` is the student/admin row. */
  variant?: "default" | "abyss"
  className?: string
}

/** Desktop student/teacher/admin vertical nav list — a current-section
 * indicator, not a full sidebar shell (identity block, "Your classes", the
 * subject accordion all stay in each portal's own `Sidebar`). */
export function SidebarNav({ items, groups, variant = "default", className, ...props }: SidebarNavProps) {
  const sections: SidebarNavGroup[] = groups ?? [{ items: items ?? [] }]

  return (
    <nav
      aria-label="Primary"
      className={cn("flex flex-col", groups ? "gap-[22px]" : variant === "abyss" ? "gap-px" : "gap-0.5", className)}
      {...props}
    >
      {sections.map((section, index) => (
        // eslint-disable-next-line react/no-array-index-key -- a group has no
        // stable id of its own besides its (optional) label, which two
        // sections could share; index is stable across this array's own
        // re-renders since the caller passes a fixed literal, not a
        // reordering list.
        <div key={section.label ?? index} className="flex flex-col gap-0.5">
          {section.label ? (
            <div className={cn("text-eyebrow text-on-surface-variant pb-[7px]", variant === "abyss" ? "px-2.5" : "px-2")}>
              {section.label}
            </div>
          ) : null}
          {section.items.map((item) => (
            <NavShellLink
              key={item.id}
              item={item}
              className={(isActive) =>
                variant === "abyss"
                  ? cn(
                      "lm-press flex w-full items-center gap-2.5 rounded-chip px-2.5 py-2 pointer-coarse:min-h-11 text-start text-label transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
                      isActive
                        ? "bg-primary-container text-primary"
                        : "text-on-surface-variant hover:bg-surface-container hover:text-on-surface",
                    )
                  : cn(
                  // `pointer-coarse:min-h-11` is §6.1's touch floor: measured at 32px
                  // tall on every mobile width, and this is the control a student on
                  // a phone touches most. Safe as a min because the row already
                  // centres its content.
                  "lm-press flex w-full items-center gap-2.5 rounded-md px-9px py-2 pointer-coarse:min-h-11 text-start text-body-md transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary active:scale-[0.98]",
                  isActive
                    ? "bg-surface-container-low font-medium text-on-surface"
                    : "font-normal text-on-surface-variant hover:bg-surface-container-low",
                )
              }
            >
              {(isActive) => (
                <>
                  <span className="flex-none">{item.icon}</span>
                  <span className="flex-1">{item.label}</span>
                  {item.badge ? (
                    variant === "abyss" ? (
                      <span
                        className={cn(
                          "ms-auto inline-flex h-4.5 min-w-4.5 items-center justify-center rounded-pill px-1.5 pt-0.5 text-data-sm",
                          isActive || item.urgent
                            ? "bg-primary text-on-primary"
                            : "bg-surface-container-high text-on-surface",
                        )}
                      >
                        {item.badge}
                      </span>
                    ) : (
                      <span className="text-metadata text-on-surface-variant">{item.badge}</span>
                    )
                  ) : null}
                </>
              )}
            </NavShellLink>
          ))}
        </div>
      ))}
    </nav>
  )
}
