/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { Fragment, useEffect, useId, useMemo, useRef, useState, useSyncExternalStore, type KeyboardEvent, type ReactNode } from "react"
import { Check, LinkBreak, MagnifyingGlass, X } from "@phosphor-icons/react"
import { Popover } from "@/components/ui/popover"
import { SkeletonBlock } from "@/components/ui/skeleton"
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet"
import { useStudentOptions } from "@/lib/hooks/useMarkingApi"
import { LINK_COPY, PICKER_COPY } from "@/lib/marking/linkCopy"
import {
  activeRow,
  choiceFor,
  listboxKey,
  noResultCopy,
  orderOptions,
  pickerRows,
  showSearch,
} from "@/lib/marking/studentPickerModel"
import type { StudentOption } from "@/lib/markingTypes"
import { InlineAlert } from "./InlineAlert"

/** The picker is a bottom sheet below this width and an anchored popover from it. */
const NARROW = "(max-width: 767px)"

function subscribe(onChange: () => void): () => void {
  const media = window.matchMedia(NARROW)
  media.addEventListener("change", onChange)
  return () => media.removeEventListener("change", onChange)
}

function useNarrow(): boolean {
  return useSyncExternalStore(subscribe, () => window.matchMedia(NARROW).matches, () => false)
}

/**
 * The students to choose from, as a themed listbox (never a native select). Keys follow the ARIA
 * listbox pattern: arrows move, Enter chooses, Escape closes. A search field appears for a big class,
 * and "Not in this list" is always the last row.
 */
export function StudentPickerList({ options, query, active, selectedId, onQuery, onActive, onChoose, onClose, autoFocus = false }: {
  /** Already in display order: suggested students first. */
  options: StudentOption[]
  query: string
  active: number
  selectedId?: string | null
  onQuery: (query: string) => void
  onActive: (index: number) => void
  /** The chosen student, or null for "Not in this list". */
  onChoose: (option: StudentOption | null) => void
  onClose: () => void
  autoFocus?: boolean
}) {
  const uid = useId()
  const listId = `${uid}-list`
  const rows = pickerRows(options, query)
  const search = showSearch(options)
  const field = useRef<HTMLInputElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const current = Math.min(active, rows.length - 1)
  const activeId = `${uid}-o${current}`
  const noMatch = query.trim() !== "" && rows.length === 1
  const [more, setMore] = useState(false)

  useEffect(() => {
    const el = list.current
    if (!el) return
    const measure = () => setMore(el.scrollHeight - el.scrollTop - el.clientHeight > 4)
    measure()
    el.addEventListener("scroll", measure, { passive: true })
    const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure)
    resize?.observe(el)
    return () => {
      el.removeEventListener("scroll", measure)
      resize?.disconnect()
    }
  }, [rows.length])
  useEffect(() => {
    if (autoFocus) (search ? field.current : list.current)?.focus({ preventScroll: true })
  }, [autoFocus, search])
  useEffect(() => {
    document.getElementById(activeId)?.scrollIntoView?.({ block: "nearest" })
  }, [activeId])

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const inField = e.target === field.current
    if (inField && (e.key === "Home" || e.key === "End")) return
    if (!inField && e.key === " ") {
      e.preventDefault()
      const row = rows[current]
      if (row) onChoose(choiceFor(row))
      return
    }
    const key = listboxKey(e.key, current, rows.length)
    if (!key) return
    e.preventDefault()
    if (key.close) {
      e.stopPropagation()
      onClose()
    } else if (key.choose) {
      const row = rows[current]
      if (row) onChoose(choiceFor(row))
    } else onActive(key.active)
  }

  return (
    <div className="grid gap-2" onKeyDown={onKeyDown}>
      {search ? (
        <label className="relative block">
          <MagnifyingGlass aria-hidden className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-on-surface-variant" />
          <input
            ref={field}
            type="search"
            role="combobox"
            aria-label={PICKER_COPY.search}
            aria-expanded
            aria-controls={listId}
            aria-activedescendant={activeId}
            autoComplete="off"
            placeholder={PICKER_COPY.search}
            value={query}
            onChange={(e) => onQuery(e.target.value)}
            className="min-h-11 w-full rounded-md border border-outline-variant bg-surface-container-lowest ps-9 pe-11 text-md placeholder:text-on-surface-variant [&::-webkit-search-cancel-button]:hidden [&::-webkit-search-decoration]:hidden"
          />
          {query !== "" ? (
            <button
              type="button"
              aria-label={PICKER_COPY.clearSearch}
              className="absolute end-0 top-0 grid size-11 place-items-center rounded-md text-on-surface-variant transition-colors hover:text-on-surface"
              onKeyDown={(e) => e.stopPropagation()}
              onClick={() => {
                onQuery("")
                field.current?.focus({ preventScroll: true })
              }}
            >
              <X aria-hidden weight="bold" className="size-4" />
            </button>
          ) : null}
        </label>
      ) : null}
      {noMatch ? <p className="px-3 py-1 text-sm text-on-surface-variant">{noResultCopy(query)}</p> : null}
      <ul
        ref={list}
        id={listId}
        role="listbox"
        tabIndex={search ? -1 : 0}
        aria-label={PICKER_COPY.title}
        aria-activedescendant={activeId}
        className="grid max-h-[min(50dvh,22rem)] scroll-pb-12 gap-0.5 overflow-y-auto rounded-md px-1 pt-1 pb-0"
      >
        {rows.map((row, i) => {
          const selected = row.kind === "student" && row.option.studentId === selectedId
          const none = row.kind === "none"
          // "Not in this list" stays pinned to the foot of the list so it is always in reach, on a solid
          // surface with a fade above it while more students wait below. The fade is solid for its last third and runs
          // 1px into the row: ended flush and still translucent at the row's top edge, the caption above showed through as a sliver.
          const state = selected
            ? "bg-primary-container"
            : i === current
              ? "bg-surface-container"
              : none
                ? "bg-[var(--picker-bg,var(--color-surface))]"
                : ""
          const pinned = none
            ? "sticky bottom-0 z-sticky before:pointer-events-none before:absolute before:inset-x-0 before:-top-6 before:h-[25px] before:bg-linear-to-t before:from-[var(--picker-bg,var(--color-surface))] before:from-35% before:to-transparent before:opacity-0 before:transition-opacity before:duration-150 data-[more=true]:before:opacity-100"
                : ""
          return (
            <Fragment key={row.kind === "student" ? row.option.studentId : "none"}>
              {row.kind === "none" ? <li role="presentation" aria-hidden className="mx-3 my-1 h-px bg-outline-variant" /> : null}
              <li
                id={`${uid}-o${i}`}
                role="option"
                tabIndex={-1}
                aria-selected={selected}
                data-more={none ? more : undefined}
                onKeyDown={(e) => {
                  if (e.key !== "Enter" && e.key !== " ") return
                  e.preventDefault()
                  e.stopPropagation()
                  onChoose(choiceFor(row))
                }}
                onClick={() => onChoose(choiceFor(row))}
                onPointerMove={() => i !== current && onActive(i)}
                className={`flex min-h-11 cursor-pointer items-center gap-3 rounded-inner px-3 py-2 transition-colors duration-150 ${pinned} ${state}`}
              >
                {row.kind === "student" ? (
                  <>
                    <span className="min-w-0 flex-1">
                      <b className="block truncate text-md font-semibold">{row.option.displayName}</b>
                      <small className="block truncate text-dense-sm text-on-surface-variant">{row.option.className}</small>
                    </span>
                    {row.option.suggested ? (
                      <span className="flex-none rounded-chip px-2 py-0.5 text-dense-sm font-semibold text-primary ring-1 ring-inset ring-primary/40">{PICKER_COPY.bestGuess}</span>
                    ) : null}
                    {selected ? <Check aria-hidden weight="bold" className="size-4 flex-none text-primary" /> : null}
                  </>
                ) : (
                  <>
                    <LinkBreak aria-hidden className="size-4 flex-none text-on-surface-variant" />
                    <span className="min-w-0 flex-1 text-md font-semibold text-on-surface-variant">{PICKER_COPY.notInList}</span>
                  </>
                )}
              </li>
            </Fragment>
          )
        })}
      </ul>
    </div>
  )
}

/** Loads the roster and holds the search and the active row for one open picker. */
function StudentPickerBody({ paperId, selectedId, onChoose, onClose }: {
  paperId: string
  selectedId?: string | null
  onChoose: (option: StudentOption | null) => void
  onClose: () => void
}) {
  const roster = useStudentOptions(paperId, true)
  const ordered = useMemo(() => orderOptions(roster.data?.options ?? []), [roster.data])
  const [query, setQuery] = useState("")
  const [moved, setMoved] = useState<number | null>(null)
  const active = activeRow(moved, ordered, selectedId)

  if (roster.isPending) {
    return (
      <div aria-busy="true" className="grid gap-2">
        {[0, 1, 2].map((i) => <SkeletonBlock key={i} className="h-11" />)}
      </div>
    )
  }
  if (roster.isError) {
    return <InlineAlert action={{ label: LINK_COPY.tryAgain, onClick: () => void roster.refetch() }}>{PICKER_COPY.loadFailed}</InlineAlert>
  }
  return (
    <StudentPickerList
      options={ordered}
      query={query}
      active={active}
      selectedId={selectedId}
      autoFocus
      onQuery={(q) => {
        setQuery(q)
        setMoved(0)
      }}
      onActive={setMoved}
      onChoose={(option) => {
        onChoose(option)
        onClose()
      }}
      onClose={onClose}
    />
  )
}

export interface PickerTriggerProps {
  ref?: (node: HTMLButtonElement | null) => void
  id?: string
  onClick: () => void
  "aria-haspopup": "dialog"
  "aria-expanded": boolean
  "aria-controls"?: string
}

/**
 * Choose a paper's student. `trigger` draws the button that opens it. Below 768 px the picker is a bottom
 * sheet; from 768 px it is a popover anchored to the button (on a phone's native frame the popover is already
 * a sheet).
 */
export function StudentPicker({ paperId, selectedId, onChoose, trigger }: {
  paperId: string
  selectedId?: string | null
  onChoose: (option: StudentOption | null) => void
  trigger: (props: PickerTriggerProps) => ReactNode
}) {
  const narrow = useNarrow()
  const [open, setOpen] = useState(false)
  const opener = useRef<HTMLElement | null>(null)

  if (narrow) {
    return (
      <>
        {trigger({ onClick: () => setOpen(true), "aria-haspopup": "dialog", "aria-expanded": open })}
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetContent side="bottom" className="mx-auto grid max-h-[85dvh] gap-3 overflow-y-auto rounded-t-sheet px-4 pb-[calc(28px+env(safe-area-inset-bottom))] pt-2.5 sm:max-w-[520px]">
            <SheetTitle className="text-xl font-extrabold">{PICKER_COPY.title}</SheetTitle>
            <SheetDescription className="sr-only">Choose the student this paper belongs to.</SheetDescription>
            {open ? <StudentPickerBody paperId={paperId} selectedId={selectedId} onChoose={onChoose} onClose={() => setOpen(false)} /> : null}
          </SheetContent>
        </Sheet>
      </>
    )
  }
  return (
    <Popover
      label={LINK_COPY.chooseStudent}
      sheetTitle={PICKER_COPY.title}
      open={open}
      onOpenChange={setOpen}
      contentClassName="w-80 max-w-[calc(100vw-2rem)] [--picker-bg:var(--color-surface-container-lowest)]"
      renderTrigger={({ triggerProps }) =>
        trigger({
          ...triggerProps,
          ref: (node) => {
            opener.current = node
            triggerProps.ref(node)
          },
        })
      }
    >
      {open ? (
        <StudentPickerBody
          paperId={paperId}
          selectedId={selectedId}
          onChoose={onChoose}
          onClose={() => {
            setOpen(false)
            opener.current?.focus()
          }}
        />
      ) : null}
    </Popover>
  )
}
