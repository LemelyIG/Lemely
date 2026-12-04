import { describe, expect, it } from "vitest"
import { closedListbox, listboxKey, openListbox } from "@/lib/listboxModel"

/*
 * The keyboard contract of the themed listbox (WAI-ARIA select-only combobox):
 * focus stays on the trigger, the "active" option is announced through
 * aria-activedescendant. Pure, because unit tests here run in Node with no DOM.
 */

const three = { count: 3, selected: 1 }

describe("closed listbox", () => {
  it("ArrowDown, ArrowUp, Enter and Space open it on the chosen option", () => {
    for (const key of ["ArrowDown", "ArrowUp", "Enter", " "]) {
      const out = listboxKey(closedListbox(), key, three)
      expect(out.state).toEqual({ open: true, active: 1 })
      expect(out.handled).toBe(true)
      expect(out.choose).toBeNull()
    }
  })
  it("Home and End open it on the first and last option", () => {
    expect(listboxKey(closedListbox(), "Home", three).state).toEqual({ open: true, active: 0 })
    expect(listboxKey(closedListbox(), "End", three).state).toEqual({ open: true, active: 2 })
  })
  it("Escape and Tab do nothing while closed, so focus moves on normally", () => {
    for (const key of ["Escape", "Tab", "a"]) {
      const out = listboxKey(closedListbox(), key, three)
      expect(out.handled).toBe(false)
      expect(out.state.open).toBe(false)
    }
  })
})

describe("open listbox", () => {
  const open = (active: number) => ({ open: true, active })
  it("arrows move the active option and stop at the ends (no wrap)", () => {
    expect(listboxKey(open(0), "ArrowDown", three).state.active).toBe(1)
    expect(listboxKey(open(2), "ArrowDown", three).state.active).toBe(2)
    expect(listboxKey(open(2), "ArrowUp", three).state.active).toBe(1)
    expect(listboxKey(open(0), "ArrowUp", three).state.active).toBe(0)
  })
  it("Home and End jump to the first and last option", () => {
    expect(listboxKey(open(1), "Home", three).state.active).toBe(0)
    expect(listboxKey(open(1), "End", three).state.active).toBe(2)
  })
  it("Enter and Space choose the active option and close", () => {
    for (const key of ["Enter", " "]) {
      const out = listboxKey(open(2), key, three)
      expect(out.choose).toBe(2)
      expect(out.state.open).toBe(false)
      expect(out.handled).toBe(true)
    }
  })
  it("Escape closes without choosing and is handled (so a parent dialog stays open)", () => {
    const out = listboxKey(open(2), "Escape", three)
    expect(out.choose).toBeNull()
    expect(out.state.open).toBe(false)
    expect(out.handled).toBe(true)
  })
  it("Tab closes without choosing (choosing navigates) and lets focus move on", () => {
    const out = listboxKey(open(2), "Tab", three)
    expect(out.choose).toBeNull()
    expect(out.state.open).toBe(false)
    expect(out.handled).toBe(false)
  })
  it("an empty list never opens", () => {
    const out = listboxKey(closedListbox(), "ArrowDown", { count: 0, selected: -1 })
    expect(out.state.open).toBe(false)
  })
  it("opening starts on the selected option, or the first when none is selected", () => {
    expect(openListbox(2, 3)).toEqual({ open: true, active: 2 })
    expect(openListbox(-1, 3)).toEqual({ open: true, active: 0 })
  })
})
