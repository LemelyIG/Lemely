/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useId, useRef, useState, type HTMLAttributes, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from "react"
import { Check } from "@phosphor-icons/react"
import { closedListbox, listboxKey, openListbox, type ListboxState } from "@/lib/listboxModel"
import { cn } from "@/lib/utils"

/*
 * A themed single-choice picker that replaces the OS-native <select> picker, which cannot be
 * themed (the standing rule: dropdowns match the design). WAI-ARIA select-only combobox:
 *
 *   - the trigger is a real <button role="combobox"> named by `label`; its content is the
 *     current value, so a screen reader hears "<label>, <value>, collapsed";
 *   - focus never leaves the trigger; the active option is named by aria-activedescendant;
 *   - keys: ArrowDown/ArrowUp (open, then move, no wrap), Home/End, Enter/Space (open, then
 *     choose), Escape (close, focus stays), Tab (close without choosing; see listboxModel);
 *   - pointer: option click chooses, hover moves the active option, a press outside closes;
 *   - options are 44px tall, logical-only spacing, the list aligns to the trigger's end edge.
 *
 * Small lists only (a family's children, a handful of subjects): no scrolling engine, no
 * typeahead, no virtualisation. The popup sits in normal flow under the trigger, like Popover.
 */

export interface ListboxOption {
  value: string
  label: string
  /** Optional leading glyph, e.g. an initial. Decorative: the label names the option. */
  leading?: ReactNode
}

export interface ListboxSelectProps extends Omit<HTMLAttributes<HTMLSpanElement>, "onChange" | "children" | "className" | "title"> {
  /** The control's accessible name; also names the list. */
  label: string
  options: readonly ListboxOption[]
  value: string
  onChange: (value: string) => void
  /** The trigger's content (the visible value, a caret). The trigger button itself is styled by `triggerClassName`. */
  children: ReactNode
  triggerClassName?: string
  /** The wrapper that anchors the list. */
  className?: string
  /** Which edge of the trigger the list aligns to (logical, so it flips under RTL). */
  align?: "start" | "end"
  /** Open on first render. For previews and tests; users open it themselves. Extra attributes (data-*) land on the wrapper. */
  defaultOpen?: boolean
  title?: string
}

export function ListboxSelect({
  label,
  options,
  value,
  onChange,
  children,
  triggerClassName,
  className,
  align = "end",
  defaultOpen = false,
  title,
  ...rest
}: ListboxSelectProps) {
  const baseId = useId()
  const listId = `${baseId}-list`
  const optionId = (index: number) => `${baseId}-opt-${index}`
  const selected = options.findIndex((option) => option.value === value)
  const [state, setState] = useState<ListboxState>(() => (defaultOpen ? openListbox(selected, options.length) : closedListbox()))
  const rootRef = useRef<HTMLSpanElement>(null)

  useEffect(() => {
    if (!state.open) return
    function onPointerDown(event: PointerEvent) {
      if (!rootRef.current?.contains(event.target as Node)) setState(closedListbox())
    }
    document.addEventListener("pointerdown", onPointerDown)
    return () => document.removeEventListener("pointerdown", onPointerDown)
  }, [state.open])

  function choose(index: number) {
    const option = options[index]
    setState(closedListbox())
    if (option && option.value !== value) onChange(option.value)
  }

  function onKeyDown(event: ReactKeyboardEvent<HTMLElement>) {
    if (event.altKey || event.ctrlKey || event.metaKey) return
    const outcome = listboxKey(state, event.key, { count: options.length, selected })
    if (outcome.handled) {
      event.preventDefault()
      // Escape must not also close a dialog the picker sits in.
      if (event.key === "Escape") event.stopPropagation()
    }
    setState(outcome.state)
    if (outcome.choose !== null) choose(outcome.choose)
  }

  return (
    <span ref={rootRef} className={cn("relative inline-flex", className)} {...rest}>
      <button
        type="button"
        role="combobox"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={state.open}
        aria-controls={state.open ? listId : undefined}
        aria-activedescendant={state.open ? optionId(state.active) : undefined}
        title={title}
        onClick={() => setState(state.open ? closedListbox() : openListbox(selected, options.length))}
        onKeyDown={onKeyDown}
        onBlur={() => setState(closedListbox())}
        className={triggerClassName}
      >
        {children}
      </button>
      {state.open ? (
        <ul
          id={listId}
          role="listbox"
          aria-label={label}
          // Keeps focus on the trigger when the pointer presses an option.
          onMouseDown={(event) => event.preventDefault()}
          className={cn(
            "absolute top-full z-dropdown mt-2 m-0 flex w-max min-w-full max-w-[min(20rem,calc(100vw-2rem))] list-none flex-col gap-0.5 rounded-lg border border-outline-variant bg-surface-container-lowest p-1 shadow-[var(--shadow-float)]",
            "motion-safe:animate-[lm-in_var(--dur-fast)_var(--ease-spring)_both]",
            align === "start" ? "start-0" : "end-0",
          )}
        >
          {options.map((option, index) => {
            const isSelected = index === selected
            return (
              <li
                key={option.value}
                id={optionId(index)}
                role="option"
                aria-selected={isSelected}
                // Options are never focused in practice: the list's mousedown is prevented and the trigger keeps focus.
                // tabIndex and the key handler exist for the keyboard gate (a click handler needs both), not as a
                // second way to drive the list: an option that did take focus would blur the trigger, which closes the list.
                tabIndex={-1}
                onKeyDown={onKeyDown}
                onPointerEnter={() => setState({ open: true, active: index })}
                onClick={() => choose(index)}
                className={cn(
                  "flex min-h-11 cursor-pointer items-center gap-2.5 rounded-md px-2 text-start text-label text-on-surface",
                  index === state.active && "bg-surface-container",
                  isSelected && "font-semibold",
                )}
              >
                {option.leading}
                <span dir="auto" className="min-w-0 truncate">{option.label}</span>
                {isSelected ? <Check size={16} weight="bold" aria-hidden="true" className="ms-auto flex-none text-primary" /> : null}
              </li>
            )
          })}
        </ul>
      ) : null}
    </span>
  )
}
