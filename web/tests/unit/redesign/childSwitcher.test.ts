import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter, Route, Routes } from "react-router-dom"
import { beforeEach, describe, expect, it, vi } from "vitest"

type Kids = { children: { childId: string; displayName: string }[] }
const state = vi.hoisted(() => ({ value: { data: undefined, isPending: false } as { data?: Kids; isPending: boolean }, calls: 0 }))
vi.mock("@/lib/hooks/useParentApi", () => ({ useChildren: () => { state.calls += 1; return state.value } }))

import { ChildSwitcher } from "@/portals/parent/ChildSwitcher"

const KIDS = [
  { childId: "c1", displayName: "Amira" },
  { childId: "c2", displayName: "Omar" },
]

function html(path: string): string {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      { initialEntries: [path] },
      createElement(
        Routes,
        null,
        createElement(Route, { path: "/parent/children/:childId/*", element: createElement(ChildSwitcher) }),
        createElement(Route, { path: "*", element: createElement(ChildSwitcher) }),
      ),
    ),
  )
}

describe("ChildSwitcher states (P2, P4, single child, loading, error)", () => {
  beforeEach(() => {
    state.value = { data: { children: KIDS }, isPending: false }
  })
  it("P4: two children render a themed combobox button, never a native select", () => {
    const out = html("/parent/children/c1/topics")
    expect(out).toContain('role="combobox"')
    expect(out).toContain('aria-haspopup="listbox"')
    expect(out).toContain('aria-expanded="false"')
    expect(out).toContain('aria-label="Choose which child to view"')
    expect(out).not.toContain("<select")
    expect(out).toContain("Amira")
    // Closed: the options are not in the page yet.
    expect(out).not.toContain('role="listbox"')
  })
  it("the visible name is read as the combobox value, only the initial is hidden", () => {
    const out = html("/parent/children/c1/topics")
    expect(out).toMatch(/<span aria-hidden="true"[^>]*>A<\/span>/)
    expect(out).not.toMatch(/aria-hidden="true"[^>]*title="Amira"/)
  })
  it("nameless keeps the name for screen readers only and one child shows nothing", () => {
    const named = renderToStaticMarkup(
      createElement(
        MemoryRouter,
        { initialEntries: ["/parent/children/c1"] },
        createElement(Routes, null, createElement(Route, { path: "/parent/children/:childId", element: createElement(ChildSwitcher, { nameless: true }) })),
      ),
    )
    expect(named).toMatch(/<span class="sr-only">Amira<\/span>/)
    state.value = { data: { children: [KIDS[0]] }, isPending: false }
    const single = renderToStaticMarkup(
      createElement(
        MemoryRouter,
        { initialEntries: ["/parent/children/c1"] },
        createElement(Routes, null, createElement(Route, { path: "/parent/children/:childId", element: createElement(ChildSwitcher, { nameless: true }) })),
      ),
    )
    expect(single).toBe("")
  })
  it("P2: nothing off a child route, and the child list is not even requested (Emails has no QueryClient need)", () => {
    state.calls = 0
    expect(html("/parent")).toBe("")
    expect(state.calls).toBe(0)
  })
  it("one child shows a static name pill and no control", () => {
    state.value = { data: { children: [KIDS[0]] }, isPending: false }
    const out = html("/parent/children/c1")
    expect(out).toContain("Amira")
    expect(out).not.toContain("<select")
  })
  it("the single-child pill carries no control ring, so it does not read as a button", () => {
    state.value = { data: { children: [KIDS[0]] }, isPending: false }
    const out = html("/parent/children/c1")
    expect(out).not.toContain("inset_0_0_0_1.5px")
    expect(out).not.toContain("cursor-pointer")
  })
  it("two children keep the ring that marks the control", () => {
    expect(html("/parent/children/c1")).toContain("inset_0_0_0_1.5px")
  })
  it("loading holds space, hidden from assistive tech, with no control", () => {
    state.value = { data: undefined, isPending: true }
    const out = html("/parent/children/c1")
    expect(out).toContain('aria-hidden="true"')
    expect(out).not.toContain("<select")
    expect(out).not.toContain("Amira")
  })
  it("error or an unknown child renders nothing", () => {
    state.value = { data: undefined, isPending: false }
    expect(html("/parent/children/c1")).toBe("")
    state.value = { data: { children: KIDS }, isPending: false }
    expect(html("/parent/children/zzz")).toBe("")
  })
  it("M3: the name truncates at its own end in both directions (dir=auto), pill and label (options: listboxSelect.test.ts)", () => {
    const pill = html("/parent/children/c1/topics")
    expect(pill).toMatch(/<span dir="auto" class="min-w-0 truncate">Amira<\/span>/)
    state.value = { data: { children: [KIDS[0]] }, isPending: false }
    expect(html("/parent/children/c1")).toMatch(/<span dir="auto" class="min-w-0 truncate"[^>]*>Amira<\/span>/)
  })
})
