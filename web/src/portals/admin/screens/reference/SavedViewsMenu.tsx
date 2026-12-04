/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useState } from "react"
import { BookmarkSimple } from "@phosphor-icons/react"
import { ReferenceMenu } from "./ReferenceMenu"
import {
  filterLabel,
  hasFilters,
  matchingView,
  parseSavedViews,
  savedFilters,
  SAVED_VIEWS_KEY,
  withoutSavedView,
  withSavedView,
  type ReferenceFilters,
} from "./referenceModel"

function read(): ReferenceFilters[] {
  try {
    return parseSavedViews(localStorage.getItem(SAVED_VIEWS_KEY))
  } catch {
    return []
  }
}

const NONE: ReferenceFilters = { subject: null, session: null, status: null, source: null }

/** Filter sets kept in this browser, and nothing but the filters. */
export function SavedViewsMenu({ filters, onApply }: { filters: ReferenceFilters; onApply: (filters: ReferenceFilters) => void }) {
  const [views, setViews] = useState(read)
  const store = (next: ReferenceFilters[]) => {
    setViews(next)
    try {
      localStorage.setItem(SAVED_VIEWS_KEY, JSON.stringify(next))
    } catch {
      // Storage is off: the view lasts as long as this screen does.
    }
  }
  const filtered = hasFilters(filters)
  const saved = matchingView(views, filters)
  return (
    <ReferenceMenu
      label="Saved views"
      value={!filtered ? "All rows" : saved ? filterLabel(saved) : "Unsaved view"}
      icon={<BookmarkSimple size={15} aria-hidden className="flex-none" weight={saved ? "fill" : "regular"} />}
      groups={[
        [
          { id: "all", label: "All rows", checked: !filtered, onSelect: () => onApply(NONE) },
          ...views.map((view) => ({ id: filterLabel(view), label: filterLabel(view), checked: view === saved, onSelect: () => onApply(view) })),
        ],
        !filtered
          ? []
          : saved
            ? [{ id: "forget", label: "Forget this view", onSelect: () => store(withoutSavedView(views, saved)) }]
            : [{ id: "keep", label: "Save this view", detail: filterLabel(savedFilters(filters)), onSelect: () => store(withSavedView(views, filters)) }],
      ]}
    />
  )
}
