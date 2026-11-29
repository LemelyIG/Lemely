/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react"
import { CaretDown, Check } from "@phosphor-icons/react"

export interface ThemedOption { value: string; label: string }

/** Index of the next option whose label starts with `text`, searching after `from` first; -1 if none. */
export function typeaheadIndex(options: ThemedOption[], text: string, from: number): number {
  const t = text.toLowerCase()
  const n = options.length
  const step = text.length === 1 ? 1 : 0
  for (let k = 0; k < n; k++) {
    const i = (from + step + k) % n
    if (options[i]?.label.toLowerCase().startsWith(t)) return i
  }
  return -1
}

/**
 * A themed single-select listbox for the scan sheets. Never a native `<select>`: the list opens
 * in flow under the trigger (no portal, so a bottom sheet cannot clip it), keys follow the ARIA
 * listbox pattern, and every edge is logical so it mirrors under `dir="rtl"`.
 */
export function ThemedSelect({ label, value, options, onChange, disabled = false, defaultOpen = false }: {
  label: string
  value: string
  options: ThemedOption[]
  onChange: (value: string) => void
  disabled?: boolean
  defaultOpen?: boolean
}) {
  const uid = useId()
  const listId = `${uid}-list`
  const labelId = `${uid}-label`
  const [open, setOpen] = useState(defaultOpen)
  const selected = Math.max(0, options.findIndex((o) => o.value === value))
  const [active, setActive] = useState(selected)
  const trigger = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLUListElement>(null)
  // Safari/Firefox give a null relatedTarget when the trigger is clicked, so the list's blur closes
  // it first and the click would reopen it. The press-time state decides what the click does.
  const wasOpen = useRef<boolean | null>(null)
  const typed = useRef({ text: "", at: 0 })
  const current = options.find((o) => o.value === value)

  useEffect(() => {
    if (open) list.current?.focus({ preventScroll: true })
  }, [open])
  useEffect(() => {
    if (open) document.getElementById(`${uid}-o${active}`)?.scrollIntoView?.({ block: "nearest" })
  }, [open, active, uid])

  function show() {
    setActive(selected)
    setOpen(true)
  }
  function close(refocus: boolean) {
    setOpen(false)
    if (refocus) trigger.current?.focus()
  }
  function pick(i: number) {
    const o = options[i]
    if (o) onChange(o.value)
    close(true)
  }
  function onTriggerKey(e: KeyboardEvent) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault()
      show()
    }
  }
  function onListKey(e: KeyboardEvent) {
    const last = options.length - 1
    if (e.key.length === 1 && e.key !== " " && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const now = Date.now()
      const text = now - typed.current.at > 700 ? e.key : typed.current.text + e.key
      typed.current = { text, at: now }
      const hit = typeaheadIndex(options, text, active)
      if (hit >= 0) setActive(hit)
      return
    }
    switch (e.key) {
      case "ArrowDown": e.preventDefault(); setActive((a) => Math.min(last, a + 1)); break
      case "ArrowUp": e.preventDefault(); setActive((a) => Math.max(0, a - 1)); break
      case "Home": e.preventDefault(); setActive(0); break
      case "End": e.preventDefault(); setActive(last); break
      case "Enter":
      case " ": e.preventDefault(); pick(active); break
      case "Escape": e.preventDefault(); e.stopPropagation(); close(true); break
      case "Tab": close(false); break
    }
  }

  return (
    <div className="grid min-w-0 gap-1.5">
      <span id={labelId} className="text-label text-on-surface">{label}</span>
      <button
        ref={trigger}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-labelledby={`${labelId} ${uid}-v`}
        onPointerDown={() => { wasOpen.current = open }}
        onClick={() => {
          const was = wasOpen.current ?? open
          wasOpen.current = null
          if (was) close(false)
          else show()
        }}
        onKeyDown={onTriggerKey}
        className="flex min-h-11 w-full items-center justify-between gap-2 rounded-md border border-outline-variant bg-surface-container-lowest ps-3 pe-3 text-start text-md font-semibold text-on-surface transition-colors duration-150 hover:border-outline disabled:opacity-50"
      >
        <span id={`${uid}-v`} className="min-w-0 truncate">{current?.label ?? ""}</span>
        <CaretDown aria-hidden className={`size-4 flex-none text-on-surface-variant transition-transform duration-150 ${open ? "rotate-180" : ""}`} />
      </button>
      {open ? (
        <ul
          ref={list}
          id={listId}
          role="listbox"
          tabIndex={-1}
          aria-labelledby={labelId}
          aria-activedescendant={`${uid}-o${active}`}
          onKeyDown={onListKey}
          onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null) && e.relatedTarget !== trigger.current) setOpen(false) }}
          className="max-h-48 overflow-y-auto rounded-md border border-outline-variant bg-surface-container-lowest p-1 shadow-panel outline-none"
        >
          {options.map((o, i) => (
            <li
              key={o.value}
              id={`${uid}-o${i}`}
              role="option"
              tabIndex={-1}
              aria-selected={o.value === value}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault()
                  pick(i)
                }
              }}
              onPointerEnter={() => setActive(i)}
              onClick={() => pick(i)}
              className={`flex min-h-11 cursor-pointer items-center justify-between gap-2 rounded-row ps-3 pe-3 text-md ${i === active ? "bg-primary-container text-primary" : "text-on-surface"} ${o.value === value ? "font-bold" : "font-medium"}`}
            >
              <span className="min-w-0 truncate">{o.label}</span>
              {o.value === value ? <Check aria-hidden weight="bold" className="size-4 flex-none" /> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}
