import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { PageTiles } from "@/components/scan/MarkingBoard"
import { PAGE_COLUMN, btnPrimary } from "@/components/scan/styles"
import { readFileSync } from "node:fs"

const tiles = (count: number, total?: number): string =>
  renderToStaticMarkup(createElement(PageTiles, { thumbs: Array.from({ length: count }, () => null), total }))

describe("PageTiles columns", () => {
  it("8 pages sit 4 + 4 on a phone and a desktop column, never 7 + 1", () => {
    const html = tiles(5, 8)
    expect(html).toContain("--tile-cols-phone:4")
    expect(html).toContain("--tile-cols:4")
  })
  it("16 pages spread over rows instead of leaving a lone tile", () => {
    const html = tiles(10, 16)
    expect(html).toContain("--tile-cols-phone:4")
    expect(html).toContain("--tile-cols:6")
  })
  it("5 pages stay together on a phone", () => {
    expect(tiles(5)).toContain("--tile-cols-phone:3")
  })
})

describe("scan column and teacher entry button", () => {
  it("the single column is a plain column on a tablet, not a pale panel", () => {
    expect(PAGE_COLUMN).toContain("tablet:bg-transparent")
  })
  it("the teacher Scan a paper button is a primary button with a camera icon", () => {
    const source = readFileSync("src/portals/teacher/screens/upload/MarkPapers.tsx", "utf8")
    expect(source).toContain("className={`${btnPrimary} w-full`}")
    expect(source).toContain("<Camera ")
    expect(btnPrimary).toContain("bg-primary")
  })
})
