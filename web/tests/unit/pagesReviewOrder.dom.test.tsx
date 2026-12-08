// @vitest-environment jsdom
import "./support/dom-setup"
import { createElement as h, useReducer } from "react"
import { act, fireEvent, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { PagesReview } from "@/components/scan/PagesReview"
import { captureReducer, initialCapture, type CapturedPage, type CaptureState } from "@/lib/scan/captureModel"
import { installPageNumberReader, pageNumberReaderInstalled, useAutoOrder } from "@/lib/scan/pageNumbers"
import { HOLD_MS } from "@/lib/scan/usePageDrag"

/*
 * The order step in a real DOM: the list, its arrows, the sort note, the question about a page whose number
 * cannot be read, the first-time tip, and dragging a page. The state is the real capture reducer.
 */

const page = (id: string): CapturedPage => ({ id, url: `blob:${id}`, originalUrl: `blob:o${id}`, sourceWidth: 100, sourceHeight: 140, quad: null, issue: null, edge: null, crop: null })

function scanned(order: (number | "?")[], opts: { sort?: boolean; read?: boolean } = {}): CaptureState {
  let s = initialCapture
  order.forEach((n, i) => { s = captureReducer(s, { type: "captured", page: page(n === "?" ? `q${i}` : `p${n}`) }) })
  if (opts.read === false) return s
  s = captureReducer(s, { type: "numbers", read: Object.fromEntries(order.map((n, i) => [n === "?" ? `q${i}` : `p${n}`, n === "?" ? null : n])) })
  return opts.sort === false ? s : captureReducer(s, { type: "sort" })
}

const spies = () => ({ onBack: vi.fn(), onEdit: vi.fn(), onRemove: vi.fn(), onAddPage: vi.fn(), onNext: vi.fn() })

function Live({ init, spy = spies(), extra = {} }: { init: CaptureState; spy?: ReturnType<typeof spies>; extra?: Record<string, unknown> }) {
  const [capture, dispatch] = useReducer(captureReducer, init)
  return h(PagesReview, {
    capture, ...spy,
    onMove: (id: string, to: number) => dispatch({ type: "move", id, to }),
    onSort: () => dispatch({ type: "sort" }),
    onUnsort: () => dispatch({ type: "unsort" }),
    onPlace: (id: string, p: number) => dispatch({ type: "place", id, page: p }),
    ...extra,
  })
}
const list = (): HTMLElement => screen.getByRole("list", { name: "Pages in order" })
const order = (): string[] => within(list()).getAllByRole("listitem").flatMap((li) => li.getAttribute("data-page") ?? [])

afterEach(() => installPageNumberReader(null))

describe("Check the order: the list", () => {
  it("shows what Lemely sorted and how the page moved, with Undo and Sort again", async () => {
    const user = userEvent.setup()
    render(h(Live, { init: scanned([1, 2, 3, 4, 6, 7, 5]) }))
    expect(screen.getByText("Sorted by page number")).toBeTruthy()
    expect(screen.getByText("Page 5 moved up.")).toBeTruthy()
    expect(within(list()).getByText("Moved up from 7")).toBeTruthy()
    expect(order()).toEqual(["p1", "p2", "p3", "p4", "p5", "p6", "p7"])
    await user.click(screen.getByRole("button", { name: "Undo" }))
    expect(order()).toEqual(["p1", "p2", "p3", "p4", "p6", "p7", "p5"])
    expect(screen.getByText("Back to the order you scanned")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "Sort again" }))
    expect(order()).toEqual(["p1", "p2", "p3", "p4", "p5", "p6", "p7"])
  })

  it("moves a page with the arrows, announces it, and keeps focus on a working arrow", async () => {
    const user = userEvent.setup()
    render(h(Live, { init: scanned([1, 2, 3], { read: false }) }))
    expect(screen.queryByText("Sorted by page number")).toBeNull()
    expect(screen.getByText(/Drag a page, or use the arrows/)).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "Move page 3 earlier" }))
    expect(order()).toEqual(["p1", "p3", "p2"])
    expect(screen.getByRole("status").textContent).toBe("Page 3 moved up to place 2.")
    // Moved again to the first place: Move earlier goes dead there, so focus lands on Move later.
    await user.click(screen.getByRole("button", { name: "Move page 2 earlier" }))
    expect(order()).toEqual(["p3", "p1", "p2"])
    const focused = document.activeElement as HTMLElement
    expect(focused.getAttribute("aria-label")).toBe("Move page 1 later")
  })

  it("with no page number read it is a plain list: no sorting words, and no claim that the order was checked", async () => {
    const user = userEvent.setup()
    render(h(Live, { init: scanned([1, 2, 3], { read: false }) }))
    for (const words of [/Sorted by page number/, /Nothing is sorted/, /Sort again/, /Undo/, /In order/, /Number unclear/, /Which page is it/, /Printed number/, /Status/]) {
      expect(screen.queryByText(words)).toBeNull()
    }
    expect(screen.queryByRole("button", { name: /Sort again|Undo/ })).toBeNull()
    // What the student does is still said: a moved page reads "Moved by you".
    await user.click(screen.getByRole("button", { name: "Move page 3 earlier" }))
    expect(within(list()).getByText("Moved by you")).toBeTruthy()
    expect(within(list()).queryByText("In order")).toBeNull()
  })

  it("once numbers are read the same rows say In order", () => {
    render(h(Live, { init: scanned([1, 2, 3]) }))
    expect(within(list()).getAllByText("In order")).toHaveLength(3)
  })

  it("the first page cannot move earlier and the last cannot move later", () => {
    render(h(Live, { init: scanned([1, 2, 3], { read: false }) }))
    expect((screen.getByRole("button", { name: "Move page 1 earlier" }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole("button", { name: "Move page 3 later" }) as HTMLButtonElement).disabled).toBe(true)
    expect((screen.getByRole("button", { name: "Move page 2 later" }) as HTMLButtonElement).disabled).toBe(false)
  })

  it("asks which page an unreadable one is, places it, and says so", async () => {
    const user = userEvent.setup()
    render(h(Live, { init: scanned([1, 2, 4, "?"]) }))
    expect(screen.getByRole("alert").textContent).toContain("We couldn’t read the number on one page.")
    expect(within(list()).getByText("Number unclear")).toBeTruthy()
    const group = screen.getByRole("group", { name: "Which page is it?" })
    expect(within(group).getAllByRole("button")).toHaveLength(4)
    await user.click(within(group).getByRole("button", { name: "Page 3" }))
    expect(order()).toEqual(["p1", "p2", "q3", "p4"])
    expect(screen.queryByRole("group", { name: "Which page is it?" })).toBeNull()
    expect(screen.getByText("Placed as page 3.")).toBeTruthy()
    expect(within(list()).getByText("Moved by you")).toBeTruthy()
  })

  it("leaves a page's thumbnail as the way into Fix crop, and the bar's plus adds a page", async () => {
    const user = userEvent.setup()
    const spy = spies()
    render(h(Live, { init: scanned([1, 2], { read: false }), spy }))
    await user.click(screen.getByRole("button", { name: "Fix crop, page 2" }))
    expect(spy.onEdit).toHaveBeenCalledWith("p2")
    await user.click(screen.getByRole("button", { name: "Add another page" }))
    expect(spy.onAddPage).toHaveBeenCalledTimes(1)
  })

  it("leaves room for the pages still to come, and counts them", () => {
    render(h(Live, { init: scanned([1, 2, 3], { read: false }), extra: { expectedPages: 10 } }))
    expect(screen.getByText("3 of 10 pages")).toBeTruthy()
    expect(screen.getByText("7 pages to go.")).toBeTruthy()
    expect(screen.getAllByText("Not added yet")).toHaveLength(2)
    expect(screen.getByRole("button", { name: /Add page/ })).toBeTruthy()
  })

  it("turns every control off while a send is under way", () => {
    render(h(Live, { init: scanned([1, 2, 4, "?"]), extra: { pending: true, expectedPages: 8 } }))
    const live = screen.getAllByRole("button").filter((b) => !(b as HTMLButtonElement).disabled)
    expect(live).toEqual([])
  })
})

describe("Check the order: the first-time tip", () => {
  it("explains the order step in three steps once a reader sorts, and folds away on Got it", async () => {
    installPageNumberReader(async () => ({}))
    const user = userEvent.setup()
    const done = vi.fn()
    render(h(Live, { init: scanned([1, 2], { read: false }), extra: { tip: { role: "student", onDone: done } } }))
    expect(screen.getByRole("heading", { name: "Adding pages? Here’s how it works." })).toBeTruthy()
    expect(screen.getByText("We put your pages in order by page number.")).toBeTruthy()
    await user.click(screen.getByRole("button", { name: "Got it" }))
    expect(done).toHaveBeenCalledTimes(1)
  })

  it("promises no sorting when nothing sorts", () => {
    render(h(Live, { init: scanned([1, 2], { read: false }), extra: { tip: { role: "teacher", onDone: vi.fn() } } }))
    expect(screen.queryByText(/in order by page number/)).toBeNull()
    expect(screen.getByText("Wrong? Drag a page, or use the arrows.")).toBeTruthy()
  })
})

describe("Check the order: dragging", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    // A layout-free DOM scrolls nothing and has no scrollBy: the list's edge scrolling has somewhere to call.
    HTMLElement.prototype.scrollBy = vi.fn()
  })
  afterEach(() => vi.useRealTimers())

  /** The list in a layout-free DOM: each row is 80px tall and `elementFromPoint` answers by y. */
  function layout(): void {
    const rows = screen.getAllByRole("listitem").filter((li) => li.hasAttribute("data-slot"))
    rows.forEach((row, i) => {
      row.getBoundingClientRect = () => ({ x: 0, y: i * 80, left: 0, top: i * 80, right: 300, bottom: i * 80 + 80, width: 300, height: 80, toJSON: () => ({}) })
    })
    document.elementFromPoint = (_x: number, y: number) => rows[Math.max(0, Math.min(rows.length - 1, Math.floor(y / 80)))]
  }

  it("a mouse drags a page by its grip to the row it is dropped on", () => {
    const onMove = vi.fn()
    render(h(PagesReview, { capture: scanned([1, 2, 3, 4], { read: false }), ...spies(), onMove, onSort: vi.fn(), onUnsort: vi.fn(), onPlace: vi.fn() }))
    layout()
    const row = screen.getByRole("list", { name: "Pages in order" }).querySelector('[data-page="p1"]') as HTMLElement
    const grip = row.querySelector("[data-grip]") as HTMLElement
    fireEvent.pointerDown(grip, { pointerId: 1, pointerType: "mouse", button: 0, clientX: 10, clientY: 40 })
    fireEvent.pointerMove(row, { pointerId: 1, pointerType: "mouse", clientX: 10, clientY: 140 })
    fireEvent.pointerMove(row, { pointerId: 1, pointerType: "mouse", clientX: 10, clientY: 250 })
    fireEvent.pointerUp(row, { pointerId: 1, pointerType: "mouse", clientX: 10, clientY: 250 })
    expect(onMove).toHaveBeenCalledWith("p1", 3)
  })

  it("a mouse that presses anywhere but the grip drags nothing", () => {
    const onMove = vi.fn()
    render(h(PagesReview, { capture: scanned([1, 2, 3], { read: false }), ...spies(), onMove, onSort: vi.fn(), onUnsort: vi.fn(), onPlace: vi.fn() }))
    layout()
    const row = screen.getByRole("list", { name: "Pages in order" }).querySelector('[data-page="p1"]') as HTMLElement
    fireEvent.pointerDown(row, { pointerId: 1, pointerType: "mouse", button: 0, clientX: 150, clientY: 40 })
    fireEvent.pointerMove(row, { pointerId: 1, pointerType: "mouse", clientX: 150, clientY: 200 })
    fireEvent.pointerUp(row, { pointerId: 1, pointerType: "mouse", clientX: 150, clientY: 200 })
    expect(onMove).not.toHaveBeenCalled()
  })

  it("a finger holds a row first: a quick swipe is a scroll, a hold is a drag", async () => {
    const onMove = vi.fn()
    render(h(PagesReview, { capture: scanned([1, 2, 3], { read: false }), ...spies(), onMove, onSort: vi.fn(), onUnsort: vi.fn(), onPlace: vi.fn() }))
    layout()
    const row = screen.getByRole("list", { name: "Pages in order" }).querySelector('[data-page="p1"]') as HTMLElement
    // A swipe that starts moving before the hold is done: nothing is dragged.
    fireEvent.pointerDown(row, { pointerId: 2, pointerType: "touch", button: 0, clientX: 150, clientY: 40 })
    fireEvent.pointerMove(row, { pointerId: 2, pointerType: "touch", clientX: 150, clientY: 90 })
    await act(async () => { vi.advanceTimersByTime(HOLD_MS + 50) })
    fireEvent.pointerMove(row, { pointerId: 2, pointerType: "touch", clientX: 150, clientY: 200 })
    fireEvent.pointerUp(row, { pointerId: 2, pointerType: "touch", clientX: 150, clientY: 200 })
    expect(onMove).not.toHaveBeenCalled()
    // A hold, then a move: the page goes to the row it ends on.
    fireEvent.pointerDown(row, { pointerId: 3, pointerType: "touch", button: 0, clientX: 150, clientY: 40 })
    await act(async () => { vi.advanceTimersByTime(HOLD_MS + 50) })
    fireEvent.pointerMove(row, { pointerId: 3, pointerType: "touch", clientX: 150, clientY: 170 })
    fireEvent.pointerUp(row, { pointerId: 3, pointerType: "touch", clientX: 150, clientY: 170 })
    expect(onMove).toHaveBeenCalledWith("p1", 2)
  })

  it("a finger cannot scroll the page while a page is held, and scrolls it freely otherwise", async () => {
    const add = vi.spyOn(window, "addEventListener")
    render(h(PagesReview, { capture: scanned([1, 2, 3], { read: false }), ...spies(), onMove: vi.fn(), onSort: vi.fn(), onUnsort: vi.fn(), onPlace: vi.fn() }))
    layout()
    // Registered at mount, before any finger lands: a handler added later is not waited for.
    expect(add.mock.calls.some(([type, , options]) => type === "touchmove" && typeof options === "object" && options?.passive === false)).toBe(true)
    add.mockRestore()
    const row = screen.getByRole("list", { name: "Pages in order" }).querySelector('[data-page="p1"]') as HTMLElement
    const swipe = () => {
      const e = new Event("touchmove", { bubbles: true, cancelable: true })
      row.dispatchEvent(e)
      return e.defaultPrevented
    }
    // The handler is already there when the finger lands, so a browser waits for it; it only blocks during a drag.
    expect(swipe()).toBe(false)
    fireEvent.pointerDown(row, { pointerId: 5, pointerType: "touch", button: 0, clientX: 150, clientY: 40 })
    expect(swipe()).toBe(false)
    await act(async () => { vi.advanceTimersByTime(HOLD_MS + 50) })
    expect(swipe()).toBe(true)
    fireEvent.pointerUp(row, { pointerId: 5, pointerType: "touch", clientX: 150, clientY: 40 })
    expect(swipe()).toBe(false)
  })

  it("Escape lets go without moving, and a drag dropped where it started moves nothing", async () => {
    const onMove = vi.fn()
    render(h(PagesReview, { capture: scanned([1, 2, 3], { read: false }), ...spies(), onMove, onSort: vi.fn(), onUnsort: vi.fn(), onPlace: vi.fn() }))
    layout()
    const row = screen.getByRole("list", { name: "Pages in order" }).querySelector('[data-page="p2"]') as HTMLElement
    const grip = row.querySelector("[data-grip]") as HTMLElement
    fireEvent.pointerDown(grip, { pointerId: 1, pointerType: "mouse", button: 0, clientX: 10, clientY: 120 })
    fireEvent.pointerMove(row, { pointerId: 1, pointerType: "mouse", clientX: 10, clientY: 40 })
    await act(async () => { fireEvent.keyDown(window, { key: "Escape" }) })
    fireEvent.pointerUp(row, { pointerId: 1, pointerType: "mouse", clientX: 10, clientY: 40 })
    expect(onMove).not.toHaveBeenCalled()
    fireEvent.pointerDown(grip, { pointerId: 4, pointerType: "mouse", button: 0, clientX: 10, clientY: 120 })
    fireEvent.pointerMove(row, { pointerId: 4, pointerType: "mouse", clientX: 10, clientY: 125 })
    fireEvent.pointerMove(row, { pointerId: 4, pointerType: "mouse", clientX: 10, clientY: 130 })
    fireEvent.pointerUp(row, { pointerId: 4, pointerType: "mouse", clientX: 10, clientY: 130 })
    expect(onMove).not.toHaveBeenCalled()
  })
})

describe("Check the order: reading the printed numbers", () => {
  function Auto({ active = true }: { active?: boolean }) {
    const [capture, dispatch] = useReducer(captureReducer, scanned([3, 1, 2], { read: false }))
    useAutoOrder(capture, dispatch, active)
    return h("div", null, h("ol", { "aria-label": "order" }, capture.pages.map((p) => h("li", { key: p.id }, p.id))), h("p", null, capture.sorted ? "sorted" : "not sorted"))
  }
  const ids = (): string[] => within(screen.getByRole("list", { name: "order" })).getAllByRole("listitem").map((li) => li.textContent ?? "")

  it("with no reader installed, nothing is read or sorted", async () => {
    expect(pageNumberReaderInstalled()).toBe(false)
    render(h(Auto))
    await act(async () => { await Promise.resolve() })
    expect(ids()).toEqual(["p3", "p1", "p2"])
  })

  it("reads the pages once and puts them in printed order", async () => {
    const reader = vi.fn(async (pages: readonly { id: string }[]) => Object.fromEntries(pages.map((p) => [p.id, Number(p.id.slice(1))])))
    installPageNumberReader(reader)
    render(h(Auto))
    expect(await screen.findByText("sorted")).toBeTruthy()
    expect(ids()).toEqual(["p1", "p2", "p3"])
    expect(reader).toHaveBeenCalledTimes(1)
  })

  it("does not read while the order step is not showing", async () => {
    const reader = vi.fn(async () => ({}))
    installPageNumberReader(reader)
    render(h(Auto, { active: false }))
    await act(async () => { await Promise.resolve() })
    expect(reader).not.toHaveBeenCalled()
  })

  it("a reader that fails leaves the pages in the order scanned", async () => {
    installPageNumberReader(async () => { throw new Error("no") })
    render(h(Auto))
    await act(async () => { await Promise.resolve() })
    expect(ids()).toEqual(["p3", "p1", "p2"])
    expect(screen.getByText("not sorted")).toBeTruthy()
  })
})
