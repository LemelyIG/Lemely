import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { ClassesEmptyState } from "@/portals/settings/ClassesEmptyState"

describe("ClassesEmptyState", () => {
  it("invites teachers to create their first class", () => {
    const html = renderToStaticMarkup(createElement(ClassesEmptyState, { onCreate: () => {} }))
    expect(html).toContain("Your first class starts here")
    expect(html).toContain("Create a class to invite students")
    expect(html).toContain("Create a class</button>")
  })
})
