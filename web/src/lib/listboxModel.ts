/*
 * Keyboard model of the themed listbox (WAI-ARIA "select-only combobox"): focus stays on
 * the trigger and the active option is named through aria-activedescendant. Pure so it is
 * unit-tested without a DOM.
 *
 * One deliberate departure from the pattern: Tab closes without choosing. Choosing in
 * Lemely's pickers can navigate (the child switcher changes route), so merely tabbing past
 * an open list must not.
 */

export interface ListboxState {
  open: boolean
  active: number
}

export interface ListboxOutcome {
  state: ListboxState
  /** Index to commit, or null. */
  choose: number | null
  /** True when the key was consumed (the caller prevents default and stops propagation). */
  handled: boolean
}

export const closedListbox = (): ListboxState => ({ open: false, active: 0 })

/** Open on the selected option, or the first when nothing is selected. */
export function openListbox(selected: number, count: number): ListboxState {
  if (count <= 0) return closedListbox()
  return { open: true, active: selected >= 0 && selected < count ? selected : 0 }
}

export function listboxKey(
  state: ListboxState,
  key: string,
  { count, selected }: { count: number; selected: number },
): ListboxOutcome {
  const last = Math.max(count - 1, 0)
  const idle: ListboxOutcome = { state, choose: null, handled: false }
  if (!state.open) {
    switch (key) {
      case "ArrowDown":
      case "ArrowUp":
      case "Enter":
      case " ":
        return { state: openListbox(selected, count), choose: null, handled: count > 0 }
      case "Home":
        return { state: count > 0 ? { open: true, active: 0 } : state, choose: null, handled: count > 0 }
      case "End":
        return { state: count > 0 ? { open: true, active: last } : state, choose: null, handled: count > 0 }
      default:
        return idle
    }
  }
  const move = (active: number): ListboxOutcome => ({ state: { open: true, active }, choose: null, handled: true })
  switch (key) {
    case "ArrowDown":
      return move(Math.min(state.active + 1, last))
    case "ArrowUp":
      return move(Math.max(state.active - 1, 0))
    case "Home":
      return move(0)
    case "End":
      return move(last)
    case "Enter":
    case " ":
      return { state: closedListbox(), choose: count > 0 ? state.active : null, handled: true }
    case "Escape":
      return { state: closedListbox(), choose: null, handled: true }
    case "Tab":
      return { state: closedListbox(), choose: null, handled: false }
    default:
      return idle
  }
}
