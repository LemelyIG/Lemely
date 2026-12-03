import { describe, expect, it } from "vitest"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { MemoryRouter } from "react-router-dom"
import { ShellSidebar } from "@/components/shell/ShellSidebar"
import { scrollEdges, scrollFadeMask } from "@/components/shell/scrollFade"

describe("scrollEdges", () => {
  it("has no hidden edge when everything fits", () => {
    expect(scrollEdges(0, 400, 400)).toEqual({ top: false, bottom: false })
  })
  it("hides only the bottom at the top of a long list", () => {
    expect(scrollEdges(0, 400, 900)).toEqual({ top: false, bottom: true })
  })
  it("hides both mid-scroll and only the top at the end", () => {
    expect(scrollEdges(200, 400, 900)).toEqual({ top: true, bottom: true })
    expect(scrollEdges(500, 400, 900)).toEqual({ top: true, bottom: false })
  })
})

describe("scrollFadeMask", () => {
  it("is null with nothing hidden", () => {
    expect(scrollFadeMask({ top: false, bottom: false })).toBeNull()
  })
  it("fades only the edges with hidden content", () => {
    expect(scrollFadeMask({ top: false, bottom: true })).toContain("transparent 100%")
    expect(scrollFadeMask({ top: false, bottom: true })).not.toContain("transparent 0")
    expect(scrollFadeMask({ top: true, bottom: false })).toContain("transparent 0")
  })
})

describe("ShellSidebar scroll region", () => {
  const html = renderToStaticMarkup(
    createElement(
      MemoryRouter,
      null,
      createElement(ShellSidebar, {
        variant: "rail",
        navLabel: "Main",
        homeTo: "/",
        homeLabel: "Lemely",
        items: [],
        footerAction: createElement("button", null, "Scan a paper"),
        user: createElement("div", null, "USERROW"),
      }),
    ),
  )
  it("keeps the footer action and user row outside the scroll region", () => {
    const open = html.lastIndexOf("<div", html.indexOf("data-shell-scroll"))
    let depth = 0
    let close = -1
    for (const m of html.slice(open).matchAll(/<div\b|<\/div>/g)) {
      depth += m[0] === "</div>" ? -1 : 1
      if (depth === 0) {
        close = open + m.index! + m[0].length
        break
      }
    }
    const region = html.slice(open, close)
    expect(close).toBeGreaterThan(-1)
    expect(region).not.toContain("Scan a paper")
    expect(region).not.toContain("USERROW")
    expect(html.slice(close)).toContain("Scan a paper")
    expect(html.slice(close)).toContain("USERROW")
  })
  it("does not scroll the whole rail", () => {
    const navTag = html.match(/<nav[^>]*>/)![0]
    expect(navTag).not.toContain("overflow-y-auto")
    expect(navTag).toContain("overflow-hidden")
  })
})
