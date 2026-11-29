import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { GradeChip } from "@/portals/teacher/papers/components/GradeChip"

describe("grade chip in right-to-left pages", () => {
  it("isolates the letter so A* never renders as *A", () => {
    expect(renderToStaticMarkup(createElement(GradeChip, { grade: "A*" }))).toContain('dir="ltr"')
  })
})
