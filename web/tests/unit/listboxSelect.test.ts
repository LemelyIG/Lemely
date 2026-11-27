import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { ListboxSelect } from "@/components/ui/listbox-select"

const OPTIONS = [
  { value: "a", label: "Amira" },
  { value: "o", label: "Omar" },
  { value: "z", label: "Zainab" },
]
const render = (defaultOpen: boolean) =>
  renderToStaticMarkup(
    createElement(ListboxSelect, { label: "Choose which child to view", options: OPTIONS, value: "o", onChange: () => {}, defaultOpen, triggerClassName: "pill", children: "Omar" }),
  )

describe("ListboxSelect markup", () => {
  it("closed: a named combobox button, no list in the page", () => {
    const out = render(false)
    expect(out).toContain('<button type="button" role="combobox" aria-label="Choose which child to view" aria-haspopup="listbox" aria-expanded="false"')
    expect(out).not.toContain('role="listbox"')
    expect(out).not.toContain("aria-activedescendant")
  })
  it("open: a labelled listbox of 44px options, the chosen one selected and active", () => {
    const out = render(true)
    expect(out).toContain('aria-expanded="true"')
    expect(out).toMatch(/<ul id="[^"]+" role="listbox" aria-label="Choose which child to view"/)
    expect(out.match(/role="option"/g)).toHaveLength(3)
    expect(out.match(/min-h-11/g)).toHaveLength(3)
    expect(out.match(/aria-selected="true"/g)).toHaveLength(1)
    // The active option (the chosen one on open) is the one the trigger points at.
    const active = out.match(/aria-activedescendant="([^"]+)"/)?.[1]
    expect(active).toBeTruthy()
    expect(out).toMatch(new RegExp(`<li id="${active}" role="option" aria-selected="true"`))
    expect(out).toContain("Zainab")
  })
  it("uses logical edges only, so it mirrors under RTL", () => {
    const out = render(true)
    expect(out).toContain("end-0")
    expect(out).not.toMatch(/\b(?:left|right)-\d|text-(?:left|right)/)
  })
  it("M2: aria-controls points at the list only while it exists", () => {
    expect(render(false)).not.toContain("aria-controls")
    const open = render(true)
    const id = open.match(/<ul id="([^"]+)"/)?.[1]
    expect(id).toBeTruthy()
    expect(open).toContain(`aria-controls="${id}"`)
  })
  it("M3: each option label truncates at its own end (dir=auto)", () => {
    const labels = render(true).match(/<span dir="auto"[^>]*>/g) ?? []
    expect(labels).toHaveLength(3)
  })
  it("M-new1: the label is not stretched (flex-1), so under dir=auto it stays beside its initial; the check takes the far edge", () => {
    const out = render(true)
    for (const tag of out.match(/<span dir="auto"[^>]*>/g) ?? []) expect(tag).not.toContain("flex-1")
    expect(out).toMatch(/<svg[^>]*class="[^"]*\bms-auto\b/)
  })
})
