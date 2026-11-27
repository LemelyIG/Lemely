/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { CaretDown } from "@phosphor-icons/react"
import { useLocation, useNavigate, useParams } from "react-router-dom"
import { ListboxSelect } from "@/components/ui/listbox-select"
import { FOCUS_HEADING_STATE } from "@/lib/focusHeading"
import { useChildren } from "@/lib/hooks/useParentApi"
import { cn } from "@/lib/utils"
import { switchChildPath } from "./shellModel"

/* The ring is a control boundary, so it is held to 3:1 on the pill fill:
 * 70% on-surface-variant over the pill is 3.36:1 light and 5.13:1 dark
 * (outline-variant alone is 1.27:1 and 1.49:1). */
const PILL =
  "inline-flex min-h-11 min-w-0 max-w-full flex-1 cursor-pointer items-center gap-1.5 rounded-full bg-surface-container-lowest ps-1.5 pe-3 text-label text-on-surface shadow-[inset_0_0_0_1.5px_color-mix(in_srgb,var(--color-on-surface-variant)_70%,var(--color-surface-container-lowest))] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"

function Initial({ name }: { name: string }) {
  return (
    <span aria-hidden="true" className="grid size-8 flex-none place-items-center rounded-full bg-primary-container font-display text-label text-primary">
      {name.trim().charAt(0).toUpperCase()}
    </span>
  )
}

/**
 * The parent child switcher (mock pa.js `kid`): an initial and the child's name.
 * Only on a child route, and only in the page head (ParentPageHead, the overview, the
 * tutoring routes' ChildScope): the shell's rail and bar carry no copy, so it never
 * moves between rail and head. With one child it is a plain name label (no ring or
 * caret), not a control, so the parent always sees whose data this is; with two or
 * more the pill is a themed listbox picker (ListboxSelect), never the OS picker, that
 * keeps the old switcher's tails (switchChildPath). On a phone narrower than 414px the
 * pill is capped at 9rem and the name truncates; it is never hidden.
 *
 * `nameless` is for a page whose own h1 is already the child's name (the overview, the
 * tutoring heads): the pill drops to the initial and a caret, the name stays for screen
 * readers, and with one child there is nothing to switch so it renders nothing. While the
 * list loads a same-size placeholder holds the space so the head does not jump; on an
 * error or an unknown child it renders nothing and the trail still names the page.
 */
export function ChildSwitcher({ className, nameless = false }: { className?: string; nameless?: boolean }) {
  const { childId } = useParams<{ childId: string }>()
  // Off a child route (Emails, notifications) nothing renders and the child list is not even fetched.
  return childId ? <ChildSwitcherFor childId={childId} className={className} nameless={nameless} /> : null
}

function ChildSwitcherFor({ childId, className, nameless }: { childId: string; className?: string; nameless: boolean }) {
  const navigate = useNavigate()
  const location = useLocation()
  const { data, isPending } = useChildren()
  if (isPending) {
    return <span aria-hidden="true" className={cn("inline-block h-11 max-w-full rounded-full bg-surface-container motion-safe:animate-pulse", nameless ? "w-16" : "w-32", className)} />
  }
  const children = data?.children ?? []
  const current = children.find((c) => c.childId === childId)
  if (!current) return null
  if (children.length < 2) {
    if (nameless) return null
    // A label, not a control: no ring, no fill, no caret, so it never reads as a button.
    return (
      <span data-child-switcher="" className={cn("inline-flex min-h-11 max-w-full min-w-0 flex-none items-center gap-2 text-label text-on-surface max-phone:max-w-36", className)}>
        <Initial name={current.displayName} />
        <span dir="auto" className="min-w-0 truncate" title={current.displayName}>{current.displayName}</span>
      </span>
    )
  }
  return (
    <ListboxSelect
      data-child-switcher=""
      label="Choose which child to view"
      title={current.displayName}
      value={childId}
      onChange={(next) => navigate(switchChildPath(location.pathname, next), { state: FOCUS_HEADING_STATE })}
      options={children.map((child) => ({ value: child.childId, label: child.displayName, leading: <Initial name={child.displayName} /> }))}
      className={cn("min-w-0 max-w-full flex-none", !nameless && "max-phone:max-w-36", className)}
      triggerClassName={PILL}
    >
      <Initial name={current.displayName} />
      {/* The name is the combobox's value, so it is read; only the initial is decorative. Below 414px the whole pill is capped at 9rem so the page title keeps its room (390 left "Ph" of "Physics"), and a long name truncates. */}
      {nameless ? <span className="sr-only">{current.displayName}</span> : <span dir="auto" className="min-w-0 truncate">{current.displayName}</span>}
      <CaretDown size={12} weight="bold" aria-hidden="true" className="flex-none" />
    </ListboxSelect>
  )
}
