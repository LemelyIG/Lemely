import { describe, expect, it } from "vitest"
import { captureReducer, initialCapture, pagesChanged, pagesKey, type CapturedPage, type CaptureState } from "@/lib/scan/captureModel"
import { newPlaces, numbersRead, orderCounts, orderFacts, orderSub, sortSentence, statusLine } from "@/lib/scan/pageOrder"

const page = (id: string, over: Partial<CapturedPage> = {}): CapturedPage => ({
  id, url: `blob:${id}`, originalUrl: `blob:o${id}`, sourceWidth: 100, sourceHeight: 140, quad: null, issue: null, edge: null, crop: null, ...over,
})
const add = (s: CaptureState, p: CapturedPage): CaptureState => captureReducer(s, { type: "captured", page: p })

/** Pages scanned in this order, each named by the number printed on it ("?" cannot be read), read and sorted. */
function read(order: (number | "?")[], opts: { sort?: boolean } = {}): CaptureState {
  let s = initialCapture
  order.forEach((n, i) => { s = add(s, page(n === "?" ? `q${i}` : `p${n}`)) })
  s = captureReducer(s, { type: "numbers", read: Object.fromEntries(order.map((n, i) => [n === "?" ? `q${i}` : `p${n}`, n === "?" ? null : n])) })
  return opts.sort === false ? s : captureReducer(s, { type: "sort" })
}
const ids = (s: CaptureState): string[] => s.pages.map((p) => p.id)

describe("the order step: sorting by printed number", () => {
  it("puts the pages in printed order, and a page with no readable number last", () => {
    expect(ids(read([3, 1, "?", 2]))).toEqual(["p1", "p2", "p3", "q2"])
  })

  it("keeps pages with the same number in the order they were scanned", () => {
    let s = add(add(add(initialCapture, page("a")), page("b")), page("c"))
    s = captureReducer(s, { type: "numbers", read: { a: 2, b: 1, c: 2 } })
    expect(ids(captureReducer(s, { type: "sort" }))).toEqual(["b", "a", "c"])
  })

  it("Undo goes back to the order scanned, and Sort again sorts once more", () => {
    const sorted = read([1, 2, 3, 4, 6, 7, 5])
    expect(sorted.sorted).toBe(true)
    const undone = captureReducer(sorted, { type: "unsort" })
    expect(ids(undone)).toEqual(["p1", "p2", "p3", "p4", "p6", "p7", "p5"])
    expect(undone.sorted).toBe(false)
    expect(ids(captureReducer(undone, { type: "sort" }))).toEqual(["p1", "p2", "p3", "p4", "p5", "p6", "p7"])
  })

  it("a number already read is kept when more are read", () => {
    const s = captureReducer(read([1, 2], { sort: false }), { type: "numbers", read: { p1: 9 } })
    expect(s.pages[0].printed).toBe(1)
  })

  it("a page added after a sort is not yet in place: the state says so", () => {
    const s = add(read([1, 2, 3]), page("late"))
    expect(s.sorted).toBe(false)
    expect(ids(s)).toEqual(["p1", "p2", "p3", "late"])
  })

  it("a retake keeps the page's place in the scan order", () => {
    let s = add(add(initialCapture, page("a")), page("b"))
    s = captureReducer(s, { type: "retake", id: "a" })
    s = add(s, page("z"))
    expect(s.scanned).toEqual(["z", "b"])
  })
})

describe("what each page says about itself", () => {
  it("names only the page that had to move, not the ones it pushed along", () => {
    const facts = orderFacts(read([1, 2, 3, 4, 6, 7, 5, 8, 9]))
    expect(facts.filter((f) => f.from > 0).map((f) => [f.place, f.from])).toEqual([[5, 7]])
    expect(statusLine(facts[4])).toBe("Moved up from 7")
    expect(statusLine(facts[0])).toBe("In order")
    // Until a page number has been read nothing is known about the order: an untouched page says nothing.
    expect(statusLine(facts[0], false)).toBe("")
    expect(statusLine({ ...facts[0], byYou: true }, false)).toBe("Moved by you")
    expect(statusLine({ ...facts[0], isNew: true }, false)).toBe("New")
  })

  it("says down when a page moved later", () => {
    const facts = orderFacts(read([2, 1, 3]))
    const moved = facts.find((f) => f.from > 0)
    expect(moved && statusLine(moved)).toMatch(/^Moved (up|down) from \d$/)
    expect(orderFacts(read([3, 1, 2])).find((f) => f.from > 0)).toMatchObject({ place: 3, from: 1 })
    expect(statusLine(orderFacts(read([3, 1, 2])).find((f) => f.from > 0)!)).toBe("Moved down from 1")
  })

  it("an unreadable number is unclear and wins over moved", () => {
    const facts = orderFacts(read([1, "?", 2]))
    expect(facts[2]).toMatchObject({ unclear: true, from: 0 })
    expect(statusLine(facts[2])).toBe("Number unclear")
    expect(orderCounts(facts)).toEqual({ moved: 1, unclear: 1, isNew: 0 })
  })

  it("a page the student moved says so, and Sort again clears it", () => {
    let s = read([1, 2, 3])
    s = captureReducer(s, { type: "move", id: "p3", to: 0 })
    expect(ids(s)).toEqual(["p3", "p1", "p2"])
    expect(statusLine(orderFacts(s)[0])).toBe("Moved by you")
    expect(orderFacts(captureReducer(s, { type: "sort" })).some((f) => f.byYou)).toBe(false)
  })

  it("moving a page to where it is, or past the ends, does what it can", () => {
    const s = read([1, 2, 3])
    expect(captureReducer(s, { type: "move", id: "p2", to: 1 })).toBe(s)
    expect(ids(captureReducer(s, { type: "move", id: "p1", to: 99 }))).toEqual(["p2", "p3", "p1"])
    expect(ids(captureReducer(s, { type: "move", id: "p3", to: -4 }))).toEqual(["p3", "p1", "p2"])
  })

  it("placing an unreadable page gives it the number and the place the student says", () => {
    const s = captureReducer(read([1, 2, 4, "?"]), { type: "place", id: "q3", page: 3 })
    expect(ids(s)).toEqual(["p1", "p2", "q3", "p4"])
    expect(s.pages[2].printed).toBe(3)
    expect(orderFacts(s).some((f) => f.unclear)).toBe(false)
    expect(statusLine(orderFacts(s)[2])).toBe("Moved by you")
    // A later sort keeps it there: it now has a number.
    expect(ids(captureReducer(s, { type: "sort" }))).toEqual(["p1", "p2", "q3", "p4"])
  })

  it("is quiet before any number is read", () => {
    const s = read([1, 2], { sort: false })
    expect(numbersRead(s)).toBe(true)
    let plain = add(add(initialCapture, page("a")), page("b"))
    expect(numbersRead(plain)).toBe(false)
    expect(orderFacts(plain).every((f) => !f.unclear && f.from === 0)).toBe(true)
    plain = captureReducer(plain, { type: "move", id: "b", to: 0 })
    expect(ids(plain)).toEqual(["b", "a"])
  })
})

describe("the one sentence under Sorted by page number", () => {
  it("says what moved, then what could not be read", () => {
    expect(sortSentence(orderFacts(read([1, 2, 3])))).toBe("Every page was already in order.")
    expect(sortSentence(orderFacts(read([1, 2, 3, 4, 6, 7, 5])))).toBe("Page 5 moved up.")
    expect(sortSentence(orderFacts(read([2, 1, "?"])))).toBe("Page 1 moved up. One number couldn’t be read, so that page stays last.")
    expect(sortSentence(orderFacts(read([3, 4, 1, 2])))).toBe("2 pages moved.")
    expect(sortSentence(orderFacts(read(["?", "?", 1])))).toContain("2 numbers couldn’t be read")
  })
})

describe("new pages, and what counts as changed", () => {
  it("marks the pages added since the paper was first checked, until a first check exists", () => {
    let s = add(add(initialCapture, page("a")), page("b"))
    expect(newPlaces(s)).toEqual([])
    s = captureReducer(s, { type: "sent" })
    s = add(add(s, page("c")), page("d"))
    expect(newPlaces(s)).toEqual([3, 4])
    // A second send does not forget which pages were first checked.
    s = captureReducer(s, { type: "sent" })
    expect(newPlaces(s)).toEqual([3, 4])
  })

  it("a page that moved among the new ones keeps its New mark by id, not place", () => {
    let s = captureReducer(add(add(initialCapture, page("a")), page("b")), { type: "sent" })
    s = add(s, page("c"))
    s = captureReducer(s, { type: "move", id: "c", to: 0 })
    expect(newPlaces(s)).toEqual([1])
  })

  it("the pages changed since they went up: added, moved, re-cropped or removed", () => {
    let s = captureReducer(add(add(initialCapture, page("a")), page("b")), { type: "sent" })
    expect(pagesChanged(s)).toBe(false)
    expect(pagesChanged(captureReducer(s, { type: "move", id: "b", to: 0 }))).toBe(true)
    expect(pagesChanged(add(s, page("c")))).toBe(true)
    expect(pagesChanged(captureReducer(s, { type: "remove", id: "a" }))).toBe(true)
    const crop = { page: 1, corners: [[0, 0], [1, 0], [1, 1], [0, 1]] as [number, number][], rotation: 0 as const }
    expect(pagesChanged(captureReducer(s, { type: "crop_saved", id: "a", crop, url: "blob:new" }))).toBe(true)
    // Nothing was ever sent: nothing to compare with.
    expect(pagesChanged(add(initialCapture, page("a")))).toBe(false)
    s = captureReducer(s, { type: "sent" })
    expect(s.sentKey).toBe(pagesKey(s.pages))
  })
})

describe("the bar's count", () => {
  it("is 3 of 10 pages while the paper still lacks some", () => {
    expect(orderSub(3, 10)).toBe("3 of 10 pages")
    expect(orderSub(10, 10)).toBe("10 pages")
    expect(orderSub(1, null)).toBe("1 page")
    expect(orderSub(12, 10)).toBe("12 pages")
  })
})
