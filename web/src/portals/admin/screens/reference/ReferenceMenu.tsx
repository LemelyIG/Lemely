/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react"
import { CaretDown } from "@phosphor-icons/react"
import { Tick } from "@/portals/teacher/screens/review/Tick"
import { cn } from "@/lib/utils"

export interface MenuItem {
  id: string
  label: string
  detail?: string
  /** A choice among the others; left out, the item is an action. */
  checked?: boolean
  onSelect: () => void
}

interface ReferenceMenuProps {
  /** What the menu is for, read with the trigger and over the list. */
  label: string
  /** The trigger's own words; `label` when there are none. */
  value?: string
  icon?: ReactNode
  /** Tints the trigger: this menu is narrowing what is on screen. */
  active?: boolean
  /** The trigger shows its icon alone; its words stay for screen readers and the tooltip. */
  iconOnly?: boolean
  disabled?: boolean
  busy?: boolean
  /** Groups, with a rule between them. */
  groups: readonly (readonly MenuItem[])[]
  /**
   * Names for the groups, in order. Each group is its own set of choices, so
   * checking one item never unchecks an item of another group.
   */
  groupLabels?: readonly string[]
  className?: string
}

const EDGE = 8

export function ReferenceMenu({ label, value, icon, active = false, iconOnly = false, disabled, busy, groups, groupLabels, className }: ReferenceMenuProps) {
  const [open, setOpen] = useState(false)
  const wrap = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)
  const id = useId()
  const items = () => [...(menu.current?.querySelectorAll<HTMLElement>("[data-item]") ?? [])]

  useEffect(() => {
    if (!open) return
    const onDown = (event: PointerEvent) => {
      if (!wrap.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener("pointerdown", onDown)
    return () => document.removeEventListener("pointerdown", onDown)
  }, [open])

  // Opens under the trigger's start edge, then slides back inside the viewport.
  useLayoutEffect(() => {
    const list = menu.current
    if (!open || list === null) return
    const { left, right } = list.getBoundingClientRect()
    const over = Math.max(0, right + EDGE - document.documentElement.clientWidth)
    const under = Math.max(0, EDGE - left)
    if (over > 0 || under > 0) list.style.transform = `translateX(${under - Math.min(over, left - EDGE)}px)`
    const chosen = list.querySelector<HTMLElement>('[aria-checked="true"]')
    ;(chosen ?? list.querySelector<HTMLElement>("[data-item]"))?.focus()
  }, [open])

  const close = () => {
    setOpen(false)
    trigger.current?.focus()
  }

  const onMenuKey = (event: KeyboardEvent) => {
    if (event.key === "Tab") return setOpen(false)
    if (event.key === "Escape") {
      event.stopPropagation()
      return close()
    }
    const all = items()
    const at = all.indexOf(document.activeElement as HTMLElement)
    const next = { ArrowDown: (at + 1) % all.length, ArrowUp: (at - 1 + all.length) % all.length, Home: 0, End: all.length - 1 }[event.key]
    if (next === undefined) return
    event.preventDefault()
    all[next]?.focus()
  }

  const shown = groups.flatMap((group, index) => (group.length > 0 ? [{ items: group, name: groupLabels?.[index] }] : []))
  return (
    <div ref={wrap} className={cn("relative flex flex-none", className)}>
      <button
        ref={trigger}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={value === undefined ? (iconOnly ? label : undefined) : `${label}: ${value}`}
        title={iconOnly ? (value === undefined ? label : `${label}: ${value}`) : undefined}
        aria-busy={busy || undefined}
        disabled={disabled || busy}
        data-on={active}
        onClick={() => setOpen((was) => !was)}
        onKeyDown={(event) => {
          if (event.key !== "ArrowDown") return
          event.preventDefault()
          setOpen(true)
        }}
        className={cn(
          "lm-ref-control inline-flex min-h-[34px] max-w-56 items-center gap-2 rounded-chip text-dense font-semibold text-on-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-55 pointer-coarse:min-h-11",
          iconOnly ? "min-w-[34px] justify-center px-0 pointer-coarse:min-w-11" : "px-3",
        )}
      >
        {icon}
        {iconOnly ? null : (
          <>
            <span className="truncate">{value ?? label}</span>
            <CaretDown size={12} aria-hidden className="flex-none" />
          </>
        )}
      </button>
      {open ? (
        <div
          ref={menu}
          id={id}
          role="menu"
          aria-label={label}
          onKeyDown={onMenuKey}
          className="lm-ref-menu absolute start-0 top-[calc(100%+6px)] z-dropdown max-h-80 w-max min-w-48 max-w-[min(20rem,calc(100vw-1rem))] overflow-y-auto rounded-button p-1.5"
        >
          {shown.map(({ items: group, name }, index) => (
            <div
              key={group[0].id}
              // Separate groups are separate sets of choices to a screen reader too.
              role={shown.length > 1 ? "group" : "none"}
              aria-label={shown.length > 1 ? name : undefined}
              className={index > 0 ? "mt-1.5 border-t border-outline-variant pt-1.5" : undefined}
            >
              {group.map((item) => (
                <button
                  key={item.id}
                  data-item
                  type="button"
                  tabIndex={-1}
                  role={item.checked === undefined ? "menuitem" : "menuitemradio"}
                  aria-checked={item.checked}
                  onClick={() => {
                    close()
                    item.onSelect()
                  }}
                  className="flex min-h-9 w-full items-center gap-2.5 rounded-row px-2.5 py-1.5 text-start text-dense-lg font-semibold text-on-surface transition-colors hover:bg-primary-container hover:text-on-primary-container focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary aria-checked:bg-primary-container aria-checked:text-on-primary-container motion-reduce:transition-none pointer-coarse:min-h-11"
                >
                  <span className="min-w-0 flex-1">
                    {item.label}
                    {item.detail ? <span className="block text-dense-sm font-normal opacity-80">{item.detail}</span> : null}
                  </span>
                  {item.checked ? <Tick size={16} /> : null}
                </button>
              ))}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  )
}
