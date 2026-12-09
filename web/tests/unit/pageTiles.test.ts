import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { PageTiles } from "@/components/scan/MarkingBoard"

/* The student's page tiles: how many columns each grid draws, for 1 to 24 pages, on a phone and from tablet up. */
function columns(pages: number): { phone: number; tablet: number } {
  const html = renderToStaticMarkup(createElement(PageTiles, { thumbs: Array.from({ length: pages }, () => null) }))
  const phone = /--tile-cols-phone:(\d+)/.exec(html)
  const tablet = /--tile-cols:(\d+)/.exec(html)
  if (!phone || !tablet) throw new Error("no column variables")
  return { phone: Number(phone[1]), tablet: Number(tablet[1]) }
}
const lone = (count: number, cols: number) => count > cols && count % cols === 1

describe("PageTiles columns", () => {
  const counts = Array.from({ length: 24 }, (_, i) => i + 1)

  it("keeps a tile the size of a four-column (phone) or seven-column (tablet) tile when there are few pages", () => {
    for (const n of [1, 2, 3, 4]) expect(columns(n).phone).toBe(4)
    for (const n of [1, 2, 3, 4, 5, 6, 7]) expect(columns(n).tablet).toBe(7)
  })

  it.each(counts)("never leaves a lone tile on a last row, with %i pages", (n) => {
    const c = columns(n)
    expect(lone(n, c.phone)).toBe(false)
    expect(lone(n, c.tablet)).toBe(false)
  })

  it.each(counts)("never draws a tile wider than a phone or tablet column allows, with %i pages", (n) => {
    const c = columns(n)
    expect(c.phone).toBeGreaterThanOrEqual(3)
    expect(c.phone).toBeLessThanOrEqual(5)
    expect(c.tablet).toBeGreaterThanOrEqual(4)
    expect(c.tablet).toBeLessThanOrEqual(7)
  })

  it("spreads the pages that used to leave one tile alone on a phone (13, 17, 21)", () => {
    expect(columns(13).phone).toBe(5)
    expect(columns(17).phone).toBe(3)
    expect(columns(21).phone).toBe(3)
  })

  it("balances a short last row (8 pages: 4 and 4)", () => {
    expect(columns(8).phone).toBe(4)
    expect(columns(8).tablet).toBe(4)
  })
})
